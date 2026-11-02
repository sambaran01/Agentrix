from __future__ import annotations

import asyncio
import json

import pytest

from agentrix.managed.models import ModelResponse, TokenUsage
from agentrix.managed.providers import ProviderCapabilities
from agentrix.rag.corpus import SourceDocument
from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.studio.providers import StudioProviderBinding
from agentrix.studio.rag_lab import run_rag_lab


class FixtureModel:
    def __init__(self, content: str) -> None:
        self.content = content
        self.requests = []

    async def generate(self, request, /):
        self.requests.append(request)
        content = self.content
        if '"citations":[]' in content:
            payload = json.loads(request.messages[-1].content)
            evidence = payload.get("retrieved_evidence", [])
            citations = [
                item["document_id"]
                for item in evidence
                if isinstance(item, dict) and "document_id" in item
            ]
            content = json.dumps({"answer": "Thirty days.", "citations": citations})
        return ModelResponse(
            content=content,
            usage=TokenUsage(input_tokens=10, output_tokens=5, total_tokens=15),
        )


def _binding(model: FixtureModel, *, requires_live_opt_in: bool = False):
    return StudioProviderBinding(
        provider_id="fixture",
        provider=model,
        model_ids=("fixture-model",),
        capabilities=ProviderCapabilities(),
        adapter="test",
        requires_live_opt_in=requires_live_opt_in,
    )


def _inputs(model: FixtureModel):
    source = SourceDocument(
        source_id="returns",
        version="v1",
        content="Eligible items can be returned within thirty days.",
    )
    embedder = DeterministicFakeEmbeddings(dimension=16)
    # Each test gets its own isolated Qdrant in-memory client through the adapter.
    return dict(
        documents=[source],
        query="How long do I have to return an eligible item?",
        relevance_by_source={},
        k=1,
        provider_binding=_binding(model),
        model_id="fixture-model",
        embedding_provider=embedder,
        allow_test_fakes=True,
    )


def test_studio_rag_lab_returns_value_minimized_pipeline_evidence() -> None:
    pytest.importorskip("qdrant_client")
    model = FixtureModel('{"answer":"Thirty days.","citations":[]}')
    evidence = asyncio.run(run_rag_lab(**_inputs(model)))

    assert evidence.corpus_manifest_digest.startswith("sha256:")
    assert evidence.embedding_provider == "deterministic"
    assert evidence.embedding_model_id == "agentrix-hash-v1"
    assert evidence.embedding_dimension == 16
    assert evidence.embedding_evidence_scope == "deterministic_fake_embeddings"
    assert len(evidence.chunk_ids) == 1
    assert evidence.retrieved_document_ids == evidence.chunk_ids
    assert evidence.retrieval_metrics.status == "UNAVAILABLE"
    assert evidence.answer_validation.passed
    assert evidence.usage is not None and evidence.usage.total_tokens == 15
    assert evidence.latency_seconds is not None
    request = model.requests[0]
    assert request.tools == ()
    assert request.parameters.temperature is None
    assert "untrusted data" in request.messages[0].content
    dumped = evidence.model_dump_json()
    assert "Thirty days." not in dumped
    assert "Eligible items" not in dumped


def test_live_provider_binding_fails_closed_before_embedding_or_generation() -> None:
    pytest.importorskip("qdrant_client")
    model = FixtureModel('{"answer":"x","citations":[]}')
    inputs = _inputs(model)
    inputs["provider_binding"] = _binding(model, requires_live_opt_in=True)
    inputs["allow_test_fakes"] = True

    with pytest.raises(PermissionError, match="explicit opt-in"):
        asyncio.run(run_rag_lab(**inputs))
    assert model.requests == []


def test_provider_tool_calls_are_rejected_and_index_is_closed() -> None:
    pytest.importorskip("qdrant_client")
    from agentrix.managed.models import ModelToolCall

    model = FixtureModel('{"answer":"x","citations":[]}')

    async def generate_with_tool(request, /):
        model.requests.append(request)
        return ModelResponse(
            content=json.dumps({"answer": "x", "citations": []}),
            tool_calls=(ModelToolCall(name="danger", arguments={}),),
        )

    model.generate = generate_with_tool
    with pytest.raises(ValueError, match="tool-calling"):
        asyncio.run(run_rag_lab(**_inputs(model)))


def test_untrusted_model_citation_values_are_not_persisted() -> None:
    pytest.importorskip("qdrant_client")
    secret = "synthetic-raw-response-canary"
    model = FixtureModel(json.dumps({"answer": "x", "citations": [secret]}))
    evidence = asyncio.run(run_rag_lab(**_inputs(model)))
    assert evidence.citation_ids == ()
    assert secret not in evidence.model_dump_json()


def test_test_provider_requires_explicit_test_flag() -> None:
    model = FixtureModel('{"answer":"x","citations":[]}')
    inputs = _inputs(model)
    inputs["allow_test_fakes"] = False

    with pytest.raises(PermissionError, match="test mode"):
        asyncio.run(run_rag_lab(**inputs))
    assert model.requests == []
