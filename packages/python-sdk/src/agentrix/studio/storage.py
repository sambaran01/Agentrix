"""Bounded, versioned local storage for deterministic RAG evaluations."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field, ValidationError, field_validator, model_validator

from agentrix.artifacts import (
    ArtifactPathError,
    atomic_write_json_artifact,
    contains_symlink_component,
    is_canonical_artifact_id,
)
from agentrix.rag.evaluation import RagDatasetEvaluation, RagJudgeResult
from agentrix.recording.canonical import canonicalize_json_value, parse_canonical_json
from agentrix.studio.contracts import (
    GroundednessEvaluationResult,
    RagEvaluationResult,
    StudioContract,
)

MAX_STUDIO_ARTIFACT_BYTES = 1024 * 1024


class _RagEvaluationArtifact(StudioContract):
    artifact_schema_version: Literal[1] = 1
    artifact_id: str = Field(min_length=36, max_length=36)
    result_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    result: RagDatasetEvaluation

    @field_validator("artifact_id")
    @classmethod
    def artifact_id_is_canonical(cls, value: str) -> str:
        if not is_canonical_artifact_id(value):
            raise ValueError("artifact ID must be a canonical UUID")
        return value

    @model_validator(mode="after")
    def result_matches_digest(self) -> _RagEvaluationArtifact:
        if self.result_sha256 != _evaluation_digest(self.result):
            raise ValueError("RAG evaluation integrity check failed")
        return self


class _RagJudgeArtifact(StudioContract):
    artifact_schema_version: Literal[1] = 1
    artifact_id: str = Field(min_length=36, max_length=36)
    result_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    result: RagJudgeResult

    @field_validator("artifact_id")
    @classmethod
    def artifact_id_is_canonical(cls, value: str) -> str:
        if not is_canonical_artifact_id(value):
            raise ValueError("artifact ID must be a canonical UUID")
        return value

    @model_validator(mode="after")
    def result_matches_digest(self) -> _RagJudgeArtifact:
        if self.result_sha256 != _judge_digest(self.result):
            raise ValueError("RAG judge integrity check failed")
        if self.result.raw_response is not None:
            raise ValueError("Raw judge responses are not stored by Studio")
        return self


class StudioArtifactReadError(ValueError):
    """An evaluation artifact is absent, malformed, unsafe, or tampered."""


class StudioArtifactWriteError(Exception):
    """An evaluation artifact could not be persisted safely."""


def write_rag_evaluation_artifact(
    result: RagDatasetEvaluation, directory: str | Path
) -> RagEvaluationResult:
    """Atomically write a canonical, bounded schema-v1 evaluation result."""
    artifact_id = str(uuid4())
    try:
        envelope = _RagEvaluationArtifact(
            artifact_schema_version=1,
            artifact_id=artifact_id,
            result_sha256=_evaluation_digest(result),
            result=result,
        )
        payload = canonicalize_json_value(
            envelope.model_dump(mode="json"),
            max_bytes=MAX_STUDIO_ARTIFACT_BYTES,
        ).encode("utf-8")
        atomic_write_json_artifact(
            Path(directory),
            artifact_id,
            "evaluation.json",
            payload,
            temporary_prefix=".evaluation-",
            label="Studio evaluation artifact",
            check_root_symlink=True,
        )
        return RagEvaluationResult(
            artifact_id=artifact_id,
            artifact_schema_version=1,
            result=result,
        )
    except StudioArtifactWriteError:
        raise
    except (ArtifactPathError, OSError, TypeError, ValueError, RecursionError):
        raise StudioArtifactWriteError(
            "Evaluation artifact could not be persisted safely."
        ) from None


def read_rag_evaluation_artifact(
    artifact_id: str, directory: str | Path
) -> RagEvaluationResult:
    """Read one validated UUID-scoped result without accepting a caller path."""
    if not is_canonical_artifact_id(artifact_id):
        raise StudioArtifactReadError("Invalid artifact identifier.")
    path = Path(directory) / artifact_id / "evaluation.json"
    if contains_symlink_component(path):
        raise StudioArtifactReadError("Evaluation artifact path is unsafe.")
    try:
        with path.open("rb") as artifact_file:
            payload = artifact_file.read(MAX_STUDIO_ARTIFACT_BYTES + 1)
    except FileNotFoundError:
        raise StudioArtifactReadError("Evaluation artifact was not found.") from None
    except OSError:
        raise StudioArtifactReadError(
            "Evaluation artifact could not be read."
        ) from None
    if len(payload) > MAX_STUDIO_ARTIFACT_BYTES:
        raise StudioArtifactReadError("Evaluation artifact exceeds its size limit.")
    try:
        document = json.loads(payload.decode("utf-8"))
        if (
            not isinstance(document, dict)
            or document.get("artifact_schema_version") != 1
        ):
            raise ValueError
        parse_canonical_json(payload.decode("utf-8"))
        artifact = _RagEvaluationArtifact.model_validate_json(payload, strict=True)
        if artifact.artifact_id != artifact_id:
            raise ValueError
        return RagEvaluationResult(
            artifact_id=artifact.artifact_id,
            artifact_schema_version=1,
            result=artifact.result,
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        TypeError,
        ValueError,
        ValidationError,
    ):
        raise StudioArtifactReadError(
            "Evaluation artifact is malformed or fails integrity validation."
        ) from None


def write_groundedness_artifact(
    result: RagJudgeResult, directory: str | Path
) -> GroundednessEvaluationResult:
    """Persist judge provenance and scores without prompts or raw responses."""
    artifact_id = str(uuid4())
    try:
        envelope = _RagJudgeArtifact(
            artifact_schema_version=1,
            artifact_id=artifact_id,
            result_sha256=_judge_digest(result),
            result=result,
        )
        payload = canonicalize_json_value(
            envelope.model_dump(mode="json"),
            max_bytes=MAX_STUDIO_ARTIFACT_BYTES,
        ).encode("utf-8")
        atomic_write_json_artifact(
            Path(directory),
            artifact_id,
            "groundedness.json",
            payload,
            temporary_prefix=".groundedness-",
            label="Studio groundedness artifact",
            check_root_symlink=True,
        )
        return GroundednessEvaluationResult(
            artifact_id=artifact_id,
            artifact_schema_version=1,
            result=result,
        )
    except StudioArtifactWriteError:
        raise
    except (ArtifactPathError, OSError, TypeError, ValueError, RecursionError):
        raise StudioArtifactWriteError(
            "Groundedness artifact could not be persisted safely."
        ) from None


def read_groundedness_artifact(
    artifact_id: str, directory: str | Path
) -> GroundednessEvaluationResult:
    """Read one canonical groundedness artifact, rejecting raw response data."""
    if not is_canonical_artifact_id(artifact_id):
        raise StudioArtifactReadError("Invalid artifact identifier.")
    path = Path(directory) / artifact_id / "groundedness.json"
    if contains_symlink_component(path):
        raise StudioArtifactReadError("Groundedness artifact path is unsafe.")
    try:
        with path.open("rb") as artifact_file:
            payload = artifact_file.read(MAX_STUDIO_ARTIFACT_BYTES + 1)
    except FileNotFoundError:
        raise StudioArtifactReadError("Groundedness artifact was not found.") from None
    except OSError:
        raise StudioArtifactReadError(
            "Groundedness artifact could not be read."
        ) from None
    if len(payload) > MAX_STUDIO_ARTIFACT_BYTES:
        raise StudioArtifactReadError("Groundedness artifact exceeds its size limit.")
    try:
        document = json.loads(payload.decode("utf-8"))
        if (
            not isinstance(document, dict)
            or document.get("artifact_schema_version") != 1
        ):
            raise ValueError
        parse_canonical_json(payload.decode("utf-8"))
        artifact = _RagJudgeArtifact.model_validate_json(payload, strict=True)
        if artifact.artifact_id != artifact_id:
            raise ValueError
        return GroundednessEvaluationResult(
            artifact_id=artifact.artifact_id,
            artifact_schema_version=1,
            result=artifact.result,
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        TypeError,
        ValueError,
        ValidationError,
    ):
        raise StudioArtifactReadError(
            "Groundedness artifact is malformed or fails integrity validation."
        ) from None


def _evaluation_digest(result: RagDatasetEvaluation) -> str:
    if not isinstance(result, RagDatasetEvaluation):
        raise StudioArtifactWriteError("Evaluation result has an invalid shape.")
    canonical = canonicalize_json_value(
        result.model_dump(mode="json"), max_bytes=MAX_STUDIO_ARTIFACT_BYTES
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _judge_digest(result: RagJudgeResult) -> str:
    if not isinstance(result, RagJudgeResult) or result.raw_response is not None:
        raise StudioArtifactWriteError(
            "Groundedness result contains invalid or raw response data."
        )
    canonical = canonicalize_json_value(
        result.model_dump(mode="json"), max_bytes=MAX_STUDIO_ARTIFACT_BYTES
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
