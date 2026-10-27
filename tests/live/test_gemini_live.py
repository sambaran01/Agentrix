"""Bounded paid evidence; excluded by default and independently gated."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest

from agentrix import Agentrix, DeterministicFakeProvider, read_recording
from agentrix.evaluation.comparison import (
    ComparisonConfig,
    ComparisonTarget,
    compare_models,
)
from agentrix.evaluation.comparison_artifacts import (
    read_model_comparison_artifact,
    write_model_comparison_artifact,
)
from agentrix.evaluation.datasets import (
    ComparisonSample,
    ModelComparisonDataset,
)
from agentrix.integrations.gemini_embeddings import GeminiEmbeddings
from agentrix.managed.gemini import GeminiProvider
from agentrix.managed.models import (
    GenerationParameters,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelToolDefinition,
    RetrievalRequest,
    StructuredOutputSpec,
)
from agentrix.managed.providers import ModelProviderRegistry
from agentrix.rag.corpus import SourceDocument, build_corpus
from agentrix.rag.evaluation import (
    AnswerEvaluationSpec,
    evaluate_answer,
    evaluate_retrieval,
    evaluate_with_judge,
)
from agentrix.rag.indexing import index_corpus_qdrant
from agentrix.replay.models import ReplayOutcome
from agentrix.runner.models import RunStatus
from agentrix.scenarios.models import Scenario
from agentrix.studio import StudioSettings, create_app
from agentrix.studio.providers import StudioProviderBinding

_LIVE_MODEL = "gemini-3.8-flash"
_EMBEDDING_MODEL = "gemini-embedding-001"


def _live_gate_reason() -> str | None:
    if os.environ.get("AGENTRIX_RUN_GEMINI_LIVE") != "1":
        return "Requires explicit Gemini live opt-in."
    if not os.environ.get("GEMINI_API_KEY", "").strip():
        return "Requires a configured Gemini credential."
    if os.environ.get("AGENTRIX_GEMINI_MODEL") != _LIVE_MODEL:
        return f"Requires explicit approval of chat model {_LIVE_MODEL}."
    if os.environ.get("AGENTRIX_GEMINI_EMBEDDING_MODEL") != _EMBEDDING_MODEL:
        return f"Requires explicit approval of embedding model {_EMBEDDING_MODEL}."
    return None


pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        _live_gate_reason() is not None,
        reason=_live_gate_reason() or "Gemini live acceptance was not approved.",
    ),
]


def _approved_model() -> str:
    model = os.environ.get("AGENTRIX_GEMINI_MODEL")
    if model is None:
        pytest.fail(
            "Set AGENTRIX_GEMINI_MODEL explicitly to the approved model; "
            "no request was made."
        )
    if model != _LIVE_MODEL:
        pytest.fail(
            "This bounded acceptance budget is approved only for the stable "
            f"model {_LIVE_MODEL!r}; no request was made."
        )
    return model


def _provider() -> GeminiProvider:
    return GeminiProvider(timeout_seconds=20.0, max_retries=0)


def _parameters(max_tokens: int) -> GenerationParameters:
    return GenerationParameters(max_tokens=max_tokens)


class _MeasuredGeminiProvider:
    capabilities = GeminiProvider.capabilities

    def __init__(self) -> None:
        self.provider = _provider()
        self.calls: list[dict[str, object]] = []

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        started = time.perf_counter()
        try:
            response = await self.provider.generate(request)
        except Exception as error:
            self.calls.append(
                {
                    "model_id": request.model,
                    "status": "error",
                    "error_category": getattr(error, "code", type(error).__name__),
                    "latency_ms": (time.perf_counter() - started) * 1000,
                }
            )
            raise
        usage = response.usage
        self.calls.append(
            {
                "model_id": request.model,
                "provider_model_id": response.provider_model_id,
                "status": "safety_blocked" if response.safety_blocked else "success",
                "latency_ms": (time.perf_counter() - started) * 1000,
                "input_tokens": "unavailable" if usage is None else usage.input_tokens,
                "output_tokens": "unavailable"
                if usage is None
                else usage.output_tokens,
                "total_tokens": "unavailable" if usage is None else usage.total_tokens,
                "request_id": response.provider_request_id,
            }
        )
        return response


def _record_provider_metrics(
    provider: _MeasuredGeminiProvider,
    record_property: Callable[[str, object], None],
    *,
    prefix: str,
) -> None:
    record_property(f"{prefix}.request_count", len(provider.calls))
    for index, call in enumerate(provider.calls, start=1):
        request_prefix = f"{prefix}.request_{index}"
        for field in (
            "model_id",
            "provider_model_id",
            "status",
            "error_category",
            "latency_ms",
            "input_tokens",
            "output_tokens",
            "total_tokens",
            "request_id",
        ):
            value = call.get(field)
            if value is not None:
                record_property(f"{request_prefix}.{field}", value)


def test_gemini_live_system_instruction_and_multi_turn(
    record_property: Callable[[str, object], None],
) -> None:
    """Two bounded calls cover text, system instructions and assistant history."""

    async def run() -> None:
        provider = _MeasuredGeminiProvider()
        model = _approved_model()
        system = ModelMessage(
            role="system",
            content=(
                "For the first request, reply exactly OK. Otherwise answer briefly."
            ),
        )
        first_user = ModelMessage(
            role="user", content="Reply OK and remember the word FLINT."
        )
        first = await provider.generate(
            ModelRequest(
                model=model,
                messages=(system, first_user),
                parameters=_parameters(16),
            )
        )
        assert not first.safety_blocked
        assert first.content.strip().upper() == "OK"

        second = await provider.generate(
            ModelRequest(
                model=model,
                messages=(
                    system,
                    first_user,
                    ModelMessage(role="assistant", content=first.content),
                    ModelMessage(role="user", content="What word should you remember?"),
                ),
                parameters=_parameters(16),
            )
        )
        assert not second.safety_blocked
        assert "FLINT" in second.content.upper()
        _record_provider_metrics(provider, record_property, prefix="gemini.multi_turn")

    asyncio.run(run())


def test_gemini_live_function_call_and_tool_result_history(
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    """Returned calls are inspected and replayed as history; never executed."""

    async def run() -> None:
        provider = _MeasuredGeminiProvider()
        model = _approved_model()
        definition = ModelToolDefinition(
            name="lookup_policy",
            description="Look up a policy section.",
            parameters={
                "type": "object",
                "properties": {"section": {"type": "string"}},
                "required": ["section"],
            },
        )

        async def agent(
            input_data: dict[str, object], context: object
        ) -> dict[str, object]:
            del input_data
            managed = cast(Any, context)
            first = await managed.models.generate(
                "gemini",
                ModelRequest(
                    model=model,
                    messages=(
                        ModelMessage(
                            role="user",
                            content=(
                                "Call lookup_policy with section='refunds'. Do not "
                                "answer directly."
                            ),
                        ),
                    ),
                    parameters=_parameters(32),
                    tools=(definition,),
                ),
            )
            assert not first.safety_blocked
            assert len(first.tool_calls) == 1
            call = first.tool_calls[0]
            assert call.name == "lookup_policy"
            assert call.arguments.get("section") == "refunds"

            second = await managed.models.generate(
                "gemini",
                ModelRequest(
                    model=model,
                    messages=(
                        ModelMessage(
                            role="user",
                            content="Call lookup_policy with section='refunds'.",
                        ),
                        ModelMessage(role="assistant", content="", tool_calls=(call,)),
                        ModelMessage(
                            role="tool",
                            name="lookup_policy",
                            tool_call_id=call.call_id,
                            content=json.dumps({"policy": "30 days"}),
                        ),
                        ModelMessage(role="user", content="State the policy briefly."),
                    ),
                    parameters=_parameters(32),
                ),
            )
            assert not second.safety_blocked
            assert "30 days" in second.content.casefold()
            return {
                "tool_name": call.name,
                "status": "complete",
                "answer": second.content,
            }

        app = Agentrix(
            report_dir=tmp_path / "runs", recording_dir=tmp_path / "recordings"
        )
        app.register_model_provider("gemini", provider)
        app.register_agent("gemini-live-tool-agent", agent)
        scenario = Scenario.model_validate(
            {
                "schema_version": 1,
                "id": "gemini-live-tool-record-replay",
                "agent": "gemini-live-tool-agent",
                "input": {},
                "simulation": {"initial_state": {}, "faults": []},
                "assertions": [
                    {
                        "type": "final_output",
                        "path": ["tool_name"],
                        "equals": "lookup_policy",
                    },
                    {
                        "type": "final_output",
                        "path": ["status"],
                        "equals": "complete",
                    },
                ],
                "limits": {"max_model_calls": 2},
            }
        )
        result = await app.run(scenario, record=True)
        assert result.status is RunStatus.PASSED
        assert result.recording_id is not None
        recording = read_recording(result.recording_id, tmp_path / "recordings")
        assert recording.recording_schema_version >= 7
        assert len(recording.interactions) == 2
        recording_text = Path(result.recording_path or "").read_text(encoding="utf-8")
        assert "api_key" not in recording_text.casefold()

        before_replay = len(provider.calls)
        first_replay = await app.replay(result.recording_id)
        second_replay = await app.replay(result.recording_id)
        assert first_replay.outcome is ReplayOutcome.REPLAYED
        assert second_replay.outcome is ReplayOutcome.REPLAYED
        assert len(provider.calls) == before_replay == 2
        record_property(
            "gemini.tool_recording.schema_version",
            recording.recording_schema_version,
        )
        record_property(
            "gemini.tool_recording.interactions", len(recording.interactions)
        )
        record_property("gemini.tool_recording.replay_count", 2)
        record_property(
            "gemini.tool_recording.provider_calls_after_replay", len(provider.calls)
        )
        _record_provider_metrics(provider, record_property, prefix="gemini.tool_calls")

    asyncio.run(run())


def test_gemini_live_embedding_single_and_batch_contracts(
    record_property: Callable[[str, object], None],
) -> None:
    """Two requests cover a two-document batch and one query vector."""
    embeddings = GeminiEmbeddings(
        model_id=_EMBEDDING_MODEL, dimension=768, timeout=20.0
    )
    try:
        started = time.perf_counter()
        documents = embeddings.embed_documents(
            ("Refunds are allowed for 30 days.", "Delivery takes three days.")
        )
        document_embedding_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        query = embeddings.embed_query("When can I request a refund?")
        query_embedding_ms = (time.perf_counter() - started) * 1000
        assert len(documents) == 2
        assert len(query) == 768
        assert all(len(vector) == 768 for vector in documents)
        assert all(
            math.isfinite(value) for vector in (*documents, query) for value in vector
        )
        record_property("gemini.embeddings.request_count", 2)
        record_property("gemini.embeddings.text_count", 3)
        record_property("gemini.embeddings.model_id", _EMBEDDING_MODEL)
        record_property("gemini.embeddings.vector_dimension", 768)
        record_property(
            "gemini.embeddings.document_batch_latency_ms", document_embedding_ms
        )
        record_property("gemini.embeddings.query_latency_ms", query_embedding_ms)
        record_property(
            "gemini.embeddings.token_usage", "unavailable from embedding adapter"
        )
    finally:
        embeddings.close()


class _CountingProvider:
    capabilities = GeminiProvider.capabilities

    def __init__(self) -> None:
        self.provider = _provider()
        self.calls = 0

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.calls += 1
        return await self.provider.generate(request)


def test_gemini_live_rag_grounding_recording_and_offline_replay(
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    """Use real embeddings with local Qdrant, then strictly replay both calls."""
    pytest.importorskip("qdrant_client")

    async def run() -> None:
        model = _approved_model()
        embeddings = GeminiEmbeddings(
            model_id=_EMBEDDING_MODEL, dimension=768, timeout=20.0
        )
        indexed = None
        try:
            corpus = build_corpus(
                (
                    SourceDocument(
                        source_id="refund-policy",
                        version="v1",
                        content="Customers may request a refund within 30 days.",
                    ),
                    SourceDocument(
                        source_id="shipping-policy",
                        version="v1",
                        content="Standard delivery takes three business days.",
                    ),
                ),
                embedding_provider=embeddings,
                corpus_version="gemini-live-acceptance-v1",
            )
            index_started = time.perf_counter()
            indexed = index_corpus_qdrant(
                corpus,
                embedding_provider=embeddings,
                collection_name="gemini-live-acceptance",
            )
            indexing_elapsed = time.perf_counter() - index_started
            assert indexed.indexed_chunks == 2
            assert indexed.index_profile.embedding.model_id == _EMBEDDING_MODEL
            assert indexed.index_profile.embedding.dimension == 768

            retriever_elapsed_ms: list[float] = []
            retrievals = []
            answers = []
            provider = _CountingProvider()
            app = Agentrix(
                report_dir=tmp_path / "runs",
                recording_dir=tmp_path / "recordings",
            )
            app.register_model_provider("gemini", provider)
            app.register_retriever("qdrant", indexed.retriever)

            async def answer_with_evidence(
                input_data: dict[str, object], context: object
            ) -> dict[str, object]:
                query = str(input_data["query"])
                managed = cast(Any, context)
                started = time.perf_counter()
                retrieval = await managed.retrievers.search(
                    "qdrant", RetrievalRequest(query=query, top_k=2)
                )
                retriever_elapsed_ms.append((time.perf_counter() - started) * 1000)
                retrievals.append(retrieval)
                evidence = "\n".join(
                    f"[{item.document_id}] {item.content}"
                    for item in retrieval.documents
                )
                response = await managed.models.generate(
                    "gemini",
                    ModelRequest(
                        model=model,
                        messages=(
                            ModelMessage(
                                role="system",
                                content=(
                                    "Answer only from the supplied policy evidence. "
                                    "Cite the exact evidence IDs."
                                ),
                            ),
                            ModelMessage(
                                role="user", content=f"{query}\nEvidence:\n{evidence}"
                            ),
                        ),
                        parameters=_parameters(64),
                        response_format=StructuredOutputSpec(type="json_object"),
                    ),
                )
                if response.safety_blocked:
                    raise AssertionError("RAG answer was safety blocked")
                parsed = json.loads(response.content)
                if not isinstance(parsed, dict):
                    raise AssertionError("RAG answer must be a JSON object")
                answer = {
                    "answer": parsed.get("answer"),
                    "citations": parsed.get("citations"),
                }
                answers.append(answer)
                return {"decision": "answered", **answer}

            app.register_agent("live-rag", answer_with_evidence)
            scenario = Scenario.model_validate(
                {
                    "schema_version": 1,
                    "id": "gemini-live-rag",
                    "agent": "live-rag",
                    "input": {"query": "When can a customer request a refund?"},
                    "simulation": {"initial_state": {}, "faults": []},
                    "assertions": [
                        {
                            "type": "final_output",
                            "path": ["decision"],
                            "equals": "answered",
                        },
                        {
                            "type": "citations_supported",
                            "path": ["citations"],
                            "require_citation": True,
                        },
                    ],
                    "limits": {"max_model_calls": 1, "max_retrieval_calls": 1},
                }
            )
            run_started = time.perf_counter()
            result = await app.run(scenario, record=True)
            end_to_end_seconds = time.perf_counter() - run_started
            assert result.status == "PASSED", result.error
            assert result.recording_id is not None
            assert result.recording_path is not None
            assert result.managed_call_counts == {"model": 1, "retriever": 1}
            assert provider.calls == 1
            assert len(retrievals) == 1
            assert len(answers) == 1

            retrieved_ids = tuple(result.retrieved_document_ids)
            relevance = {
                chunk.chunk_id: int(chunk.source_id == "refund-policy")
                for chunk in corpus.chunks
            }
            metrics = evaluate_retrieval(
                ranked_document_ids=retrieved_ids, relevance=relevance, k=2
            )
            assert metrics.status == "AVAILABLE"
            assert metrics.recall_at_k == 1.0
            answer_evaluation = evaluate_answer(
                answers[0],
                retrievals[0].documents,
                AnswerEvaluationSpec(
                    required_fields=("answer", "citations"),
                    required_citations=True,
                    expected_citation_ids=tuple(
                        chunk.chunk_id
                        for chunk in corpus.chunks
                        if chunk.source_id == "refund-policy"
                    ),
                    required_facts=("30 days",),
                ),
            )
            assert answer_evaluation.passed

            judge = await evaluate_with_judge(
                provider=provider,
                provider_id="gemini",
                model_id=model,
                kind="groundedness",
                query="When can a customer request a refund?",
                answer=str(answers[0]["answer"]),
                evidence=retrievals[0].documents,
                dataset_id="gemini-live-rag",
                dataset_version="v1",
                corpus_version=corpus.manifest.corpus_version,
                retain_raw_response=False,
            )
            assert judge.status == "AVAILABLE"
            assert judge.rubric_id == "agentrix-groundedness"
            assert judge.rubric_version == "1"
            assert judge.raw_response is None
            assert provider.calls == 2

            recording = read_recording(result.recording_id, tmp_path / "recordings")
            assert recording.recording_schema_version == 6
            recording_json = Path(result.recording_path).read_text(encoding="utf-8")
            assert "api_key" not in recording_json.casefold()

            before_replay = provider.calls
            first_replay = await app.replay(result.recording_id)
            second_replay = await app.replay(result.recording_id)
            assert first_replay.outcome.value == "REPLAYED"
            assert second_replay.outcome.value == "REPLAYED"
            assert provider.calls == before_replay

            record_property("rag.recall_at_2", metrics.recall_at_k or 0.0)
            record_property("rag.precision_at_2", metrics.precision_at_k or 0.0)
            record_property("rag.mrr", metrics.mean_reciprocal_rank or 0.0)
            record_property("rag.ndcg_at_2", metrics.ndcg_at_k or 0.0)
            record_property("rag.retrieval_latency_ms", retriever_elapsed_ms[0])
            record_property(
                "rag.embedding_index_seconds", indexed.embedding_duration_seconds
            )
            record_property(
                "rag.vector_index_seconds", indexed.qdrant_index_duration_seconds
            )
            record_property("rag.indexing_seconds", indexing_elapsed)
            record_property("rag.end_to_end_seconds", end_to_end_seconds)
            record_property("rag.groundedness_score", judge.score or 0)
            record_property(
                "rag.groundedness_evaluator", judge.provider_model_id or model
            )
        finally:
            if indexed is not None:
                indexed.retriever.close()
            else:
                embeddings.close()

    asyncio.run(run())


def test_gemini_live_model_comparison_and_structured_json_export(
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    """One real target and one deterministic reference share one JSON dataset."""

    async def run() -> None:
        model = _approved_model()
        dataset = ModelComparisonDataset(
            dataset_id="gemini-live-smoke",
            dataset_version="v1",
            samples=(
                ComparisonSample(
                    sample_id="return-status",
                    messages=(
                        ModelMessage(
                            role="user",
                            content='Return a JSON object with status set to "ok".',
                        ),
                    ),
                    expect_json=True,
                    expected_output={"status": "ok"},
                ),
            ),
        )
        providers = ModelProviderRegistry()
        measured_provider = _MeasuredGeminiProvider()
        providers.register("gemini", measured_provider)
        providers.register(
            "offline",
            DeterministicFakeProvider(
                {"offline-reference": ModelResponse(content='{"status":"ok"}')}
            ),
        )
        result = await compare_models(
            dataset=dataset,
            targets=(
                ComparisonTarget(
                    provider_id="gemini", model_id=model, supports_seed=True
                ),
                ComparisonTarget(provider_id="offline", model_id="offline-reference"),
            ),
            providers=providers,
            config=ComparisonConfig(
                trials=1,
                request_timeout_seconds=20.0,
                generation_parameters=_parameters(32),
            ),
        )
        assert result.status == "COMPLETE"
        assert result.dataset_id == dataset.dataset_id
        assert result.expected_call_count == 2
        assert result.attempted_call_count == 2
        assert {item.target.provider_id for item in result.targets} == {
            "gemini",
            "offline",
        }
        live = next(
            item for item in result.targets if item.target.provider_id == "gemini"
        )
        assert live.structured_output_validity.status == "AVAILABLE"
        assert live.usage.observed_call_count + live.usage.unavailable_call_count == 1
        assert live.cost.unavailable_call_count == 1

        artifact_path = write_model_comparison_artifact(result, tmp_path / "exports")
        artifact = read_model_comparison_artifact(artifact_path)
        assert artifact.comparison.dataset_id == dataset.dataset_id
        assert artifact.comparison.expected_call_count == 2
        record_property("gemini.comparison.dataset_id", result.dataset_id)
        record_property(
            "gemini.comparison.attempted_calls", result.attempted_call_count
        )
        record_property(
            "gemini.comparison.structured_output_validity",
            live.structured_output_validity.status,
        )
        record_property(
            "gemini.comparison.cost_unavailable_calls",
            live.cost.unavailable_call_count,
        )
        _record_provider_metrics(
            measured_provider, record_property, prefix="gemini.comparison"
        )

    asyncio.run(run())


def test_gemini_live_models_dashboard_connection_action(
    tmp_path: Path,
    record_property: Callable[[str, object], None],
) -> None:
    """Exercise the same explicit server endpoint used by Test Connection."""
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("fastapi")

    async def run() -> None:
        model = _approved_model()
        provider = _MeasuredGeminiProvider()
        binding = StudioProviderBinding(
            provider_id="gemini",
            provider=provider,
            model_ids=(model,),
            capabilities=GeminiProvider.capabilities,
            adapter="google-gemini",
            secret_configured=True,
        )
        app = create_app(
            StudioSettings(
                scenario_directory=tmp_path / "scenarios",
                providers=(binding,),
                allow_live_provider_calls=True,
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            response = await client.post(
                "/api/v1/providers/gemini/test",
                json={"model_id": model},
                headers={"Origin": "http://127.0.0.1:5173"},
            )
        assert response.status_code == 200
        body = response.json()
        assert body["provider_id"] == "gemini"
        assert body["model_id"] == model
        assert body["status"] == "available"
        assert "api_key" not in response.text.casefold()
        record_property("gemini.dashboard.status", body["status"])
        record_property("gemini.dashboard.duration_ms", body["duration_ms"])
        usage = body.get("usage")
        if isinstance(usage, dict):
            for name in ("input_tokens", "output_tokens", "total_tokens"):
                if type(usage.get(name)) is int:
                    record_property(f"gemini.dashboard.{name}", usage[name])
        _record_provider_metrics(provider, record_property, prefix="gemini.dashboard")

    asyncio.run(run())
