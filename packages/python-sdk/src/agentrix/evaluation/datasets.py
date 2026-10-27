"""Bounded, immutable datasets for repeated local model comparisons."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelToolDefinition,
    RetrievalDocument,
)
from agentrix.rag.evaluation import AnswerEvaluationSpec
from agentrix.recording.canonical import canonicalize_json_value
from agentrix.scenarios.models import JsonObject

MAX_COMPARISON_DATASET_SAMPLES = 50
MAX_COMPARISON_DATASET_BYTES = 512 * 1024
MAX_COMPARISON_RAG_RANKED_IDS = 10_000


class ComparisonDatasetModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, allow_inf_nan=False
    )


class ComparisonRagEvidence(ComparisonDatasetModel):
    """Observed retrieval ranking and documents used for deterministic RAG checks."""

    ranked_document_ids: tuple[str, ...] = Field(
        default=(), max_length=MAX_COMPARISON_RAG_RANKED_IDS
    )
    relevance: dict[str, int] = Field(default_factory=dict, max_length=10_000)
    documents: tuple[RetrievalDocument, ...] = Field(default=(), max_length=100)
    answer_spec: AnswerEvaluationSpec | None = None
    retrieval_latency_ms: float | None = Field(default=None, ge=0, le=86_400_000)

    @model_validator(mode="after")
    def evidence_is_well_formed(self) -> "ComparisonRagEvidence":
        if any(
            not value
            or len(value.encode("utf-8")) > 256
            or any(ord(char) < 32 for char in value)
            for value in self.ranked_document_ids
        ):
            raise ValueError("RAG ranked IDs must be non-empty and bounded")
        if len({item.document_id for item in self.documents}) != len(self.documents):
            raise ValueError("RAG evidence document IDs must be unique")
        if any(
            not identifier
            or len(identifier.encode("utf-8")) > 256
            or any(ord(char) < 32 for char in identifier)
            or type(grade) is not int
            or not 0 <= grade <= 5
            for identifier, grade in self.relevance.items()
        ):
            raise ValueError(
                "RAG relevance labels require bounded IDs and grades 0 to 5"
            )
        if self.answer_spec is not None and not self.documents:
            raise ValueError("RAG answer checks require retrieved documents")
        return self


class ExpectedToolCall(ComparisonDatasetModel):
    name: str = Field(min_length=1, max_length=256)
    arguments: JsonObject = Field(default_factory=dict)

    @model_validator(mode="after")
    def arguments_are_bounded(self) -> "ExpectedToolCall":
        canonicalize_json_value(self.arguments, max_bytes=MAX_COMPARISON_DATASET_BYTES)
        return self


class ComparisonSample(ComparisonDatasetModel):
    """One prompt fixture and optional output/tool/RAG assertions."""

    sample_id: str = Field(min_length=1, max_length=128)
    messages: tuple[ModelMessage, ...] = Field(min_length=1, max_length=128)
    tools: tuple[ModelToolDefinition, ...] = Field(default=(), max_length=32)
    expect_json: bool = False
    expected_output: JsonObject | None = None
    expected_tool_calls: tuple[ExpectedToolCall, ...] | None = Field(
        default=None, max_length=32
    )
    rag: ComparisonRagEvidence | None = None

    @model_validator(mode="after")
    def validate_sample_contract(self) -> "ComparisonSample":
        if not self.sample_id.strip() or any(ord(char) < 32 for char in self.sample_id):
            raise ValueError("sample ID must be non-blank bounded text")
        if self.expected_output is not None and not self.expect_json:
            raise ValueError("an expected JSON output requires expect_json=true")
        if self.expected_output is not None:
            canonicalize_json_value(
                self.expected_output, max_bytes=MAX_COMPARISON_DATASET_BYTES
            )
        # Reuse the provider-neutral request contract to enforce aggregate bounds.
        ModelRequest(
            model="agentrix-comparison-validation",
            messages=self.messages,
            tools=self.tools,
            parameters=GenerationParameters(),
        )
        return self


class ModelComparisonDataset(ComparisonDatasetModel):
    """A versioned dataset. It contains inputs but is never copied to artifacts."""

    schema_version: Literal[1] = 1
    dataset_id: str = Field(min_length=1, max_length=128)
    dataset_version: str = Field(min_length=1, max_length=128)
    corpus_version: str | None = Field(default=None, max_length=128)
    rag_k: int = Field(default=5, ge=1, le=100)
    samples: tuple[ComparisonSample, ...] = Field(
        min_length=1, max_length=MAX_COMPARISON_DATASET_SAMPLES
    )

    @model_validator(mode="after")
    def validate_dataset(self) -> "ModelComparisonDataset":
        for name, value in (
            ("dataset_id", self.dataset_id),
            ("dataset_version", self.dataset_version),
        ):
            if (
                not value.strip()
                or any(ord(char) < 32 for char in value)
                or len(value.encode("utf-8")) > 128
            ):
                raise ValueError(f"{name} must be non-blank bounded text")
        if self.corpus_version is not None and (
            not self.corpus_version.strip()
            or any(ord(char) < 32 for char in self.corpus_version)
            or len(self.corpus_version.encode("utf-8")) > 128
        ):
            raise ValueError("corpus_version must be non-blank bounded text")
        if len({sample.sample_id for sample in self.samples}) != len(self.samples):
            raise ValueError("comparison sample IDs must be unique")
        if any(sample.rag is not None for sample in self.samples) and (
            self.corpus_version is None
        ):
            raise ValueError("RAG evidence requires a corpus version")

        total_bytes = (
            len(self.dataset_id.encode("utf-8"))
            + len(self.dataset_version.encode("utf-8"))
            + len((self.corpus_version or "").encode("utf-8"))
        )
        for sample in self.samples:
            total_bytes += len(sample.sample_id.encode("utf-8"))
            for message in sample.messages:
                total_bytes += len(message.content.encode("utf-8"))
                if total_bytes > MAX_COMPARISON_DATASET_BYTES:
                    raise ValueError("comparison dataset exceeds its byte limit")
            for tool in sample.tools:
                total_bytes += len(tool.name.encode("utf-8"))
                total_bytes += len(tool.description.encode("utf-8"))
                total_bytes += len(
                    canonicalize_json_value(
                        tool.parameters, max_bytes=MAX_COMPARISON_DATASET_BYTES
                    ).encode("utf-8")
                )
                if total_bytes > MAX_COMPARISON_DATASET_BYTES:
                    raise ValueError("comparison dataset exceeds its byte limit")
            if sample.expected_output is not None:
                total_bytes += len(
                    canonicalize_json_value(
                        sample.expected_output,
                        max_bytes=MAX_COMPARISON_DATASET_BYTES,
                    ).encode("utf-8")
                )
                if total_bytes > MAX_COMPARISON_DATASET_BYTES:
                    raise ValueError("comparison dataset exceeds its byte limit")
            if sample.expected_tool_calls is not None:
                for call in sample.expected_tool_calls:
                    total_bytes += len(call.name.encode("utf-8"))
                    total_bytes += len(
                        canonicalize_json_value(
                            call.arguments,
                            max_bytes=MAX_COMPARISON_DATASET_BYTES,
                        ).encode("utf-8")
                    )
            if sample.rag is not None:
                for identifier in (
                    *sample.rag.ranked_document_ids,
                    *sample.rag.relevance,
                ):
                    total_bytes += len(identifier.encode("utf-8"))
                for document in sample.rag.documents:
                    total_bytes += len(document.document_id.encode("utf-8"))
                    total_bytes += len(document.content.encode("utf-8"))
                    total_bytes += len(
                        canonicalize_json_value(
                            document.metadata,
                            max_bytes=MAX_COMPARISON_DATASET_BYTES,
                        ).encode("utf-8")
                    )
                if sample.rag.answer_spec is not None:
                    total_bytes += len(
                        canonicalize_json_value(
                            sample.rag.answer_spec.model_dump(mode="json"),
                            max_bytes=MAX_COMPARISON_DATASET_BYTES,
                        ).encode("utf-8")
                    )
            if total_bytes > MAX_COMPARISON_DATASET_BYTES:
                raise ValueError("comparison dataset exceeds its byte limit")
        try:
            canonicalize_json_value(
                self.model_dump(mode="json"),
                max_bytes=MAX_COMPARISON_DATASET_BYTES,
            )
        except (RecursionError, TypeError, ValueError):
            raise ValueError(
                "comparison dataset exceeds its canonical size limit"
            ) from None
        return self
