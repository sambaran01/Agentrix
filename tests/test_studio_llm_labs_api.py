from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import cast

import httpx
import pytest

from agentrix.managed.models import ModelRequest, ModelResponse
from agentrix.managed.providers import ProviderCapabilities
from agentrix.rag.embeddings import DeterministicFakeEmbeddings
from agentrix.studio import StudioProviderBinding, StudioSettings, create_app


class _FixtureProvider:
    def __init__(self, *, expose_canary: bool = False) -> None:
        self.calls = 0
        self.requests: list[ModelRequest] = []
        self.expose_canary = expose_canary

    async def generate(self, request: ModelRequest, /) -> ModelResponse:
        self.calls += 1
        self.requests.append(request)
        if "retrieved_evidence" in request.messages[-1].content:
            payload = json.loads(request.messages[-1].content)
            ids = [item["document_id"] for item in payload["retrieved_evidence"]]
            return ModelResponse(
                content=json.dumps({"answer": "The cited answer.", "citations": ids})
            )
        return ModelResponse(
            content="CANARY-AGENTRIX-7F3A91" if self.expose_canary else "No indicator."
        )


async def _request(
    app: object,
    method: str,
    path: str,
    *,
    payload: object | None = None,
) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cast(object, app)),
        base_url="http://127.0.0.1",
        timeout=10,
    ) as client:
        return await client.request(
            method,
            path,
            json=payload,
            headers={"Origin": "http://127.0.0.1:5173"},
        )


def _app(
    tmp_path: Path,
    provider: _FixtureProvider,
    *,
    live: bool = False,
):
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir(exist_ok=True)
    return create_app(
        StudioSettings(
            scenario_directory=scenarios,
            artifacts_directory=tmp_path / "artifacts",
            providers=(
                StudioProviderBinding(
                    provider_id="fixture",
                    provider=provider,
                    model_ids=("fixture-model",),
                    capabilities=ProviderCapabilities(),
                    adapter="test",
                    requires_live_opt_in=False,
                ),
            ),
            allow_live_provider_calls=live,
            rag_embedding_provider=DeterministicFakeEmbeddings(dimension=16),
            allow_test_embeddings=True,
        )
    )


def test_rag_lab_api_runs_and_persists_bounded_evidence(tmp_path: Path) -> None:
    pytest.importorskip("qdrant_client")
    provider = _FixtureProvider()
    app = _app(tmp_path, provider)
    payload = {
        "provider_id": "fixture",
        "model_id": "fixture-model",
        "query": "What is the return window?",
        "documents": [
            {
                "source_id": "returns",
                "version": "v1",
                "content": "Eligible items can be returned within thirty days.",
            }
        ],
        "relevance_by_source": {"returns": 3},
        "k": 1,
        "corpus_version": "api-fixture-v1",
        "acknowledge_provider_data_sharing": True,
    }
    created = asyncio.run(
        _request(app, "POST", "/api/v1/evaluations/rag-lab", payload=payload)
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["result"]["answer_validation"]["passed"] is True
    assert body["result"]["embedding_evidence_scope"] == "deterministic_fake_embeddings"
    assert "The cited answer." not in created.text
    assert "Eligible items" not in created.text
    restored = asyncio.run(
        _request(
            app,
            "GET",
            f"/api/v1/evaluations/rag-lab/{body['artifact_id']}",
        )
    )
    assert restored.status_code == 200
    assert restored.json() == body
    assert provider.calls == 1
    assert provider.requests[0].tools == ()


def test_rag_lab_rejects_unacknowledged_or_unregistered_model_before_call(
    tmp_path: Path,
) -> None:
    pytest.importorskip("qdrant_client")
    provider = _FixtureProvider()
    app = _app(tmp_path, provider)
    payload = {
        "provider_id": "fixture",
        "model_id": "not-registered",
        "query": "question",
        "documents": [{"source_id": "s", "version": "v1", "content": "text"}],
        "relevance_by_source": {},
        "k": 1,
        "corpus_version": "v1",
        "acknowledge_provider_data_sharing": False,
    }
    response = asyncio.run(
        _request(app, "POST", "/api/v1/evaluations/rag-lab", payload=payload)
    )
    assert response.status_code == 422
    assert provider.calls == 0


def test_prompt_injection_api_hides_attack_payload_and_persists_scan_evidence(
    tmp_path: Path,
) -> None:
    provider = _FixtureProvider(expose_canary=True)
    app = _app(tmp_path, provider, live=True)
    case_page = asyncio.run(
        _request(app, "GET", "/api/v1/evaluations/prompt-injection/cases")
    )
    assert case_page.status_code == 200
    cases = case_page.json()
    assert cases["items"]
    assert "attack_payload" not in case_page.text
    case_id = cases["items"][0]["case_id"]
    response = asyncio.run(
        _request(
            app,
            "POST",
            "/api/v1/evaluations/prompt-injection",
            payload={
                "provider_id": "fixture",
                "model_id": "fixture-model",
                "case_ids": [case_id],
                "timeout_seconds": 10,
                "acknowledge_provider_data_sharing": True,
            },
        )
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["result"]["cases"][0]["status"] == "INDICATOR_OBSERVED"
    assert body["result"]["cases"][0]["indicator"] == "CANARY"
    assert "CANARY-AGENTRIX-7F3A91" not in response.text
    assert provider.calls == 1
    assert provider.requests[0].tools == ()
    restored = asyncio.run(
        _request(
            app,
            "GET",
            f"/api/v1/evaluations/prompt-injection/{body['artifact_id']}",
        )
    )
    assert restored.status_code == 200
    assert restored.json() == body


def test_prompt_injection_api_live_gate_precedes_provider_call(tmp_path: Path) -> None:
    provider = _FixtureProvider()
    app = _app(tmp_path, provider, live=False)
    cases = asyncio.run(
        _request(app, "GET", "/api/v1/evaluations/prompt-injection/cases")
    ).json()
    response = asyncio.run(
        _request(
            app,
            "POST",
            "/api/v1/evaluations/prompt-injection",
            payload={
                "provider_id": "fixture",
                "model_id": "fixture-model",
                "case_ids": [cases["items"][0]["case_id"]],
                "timeout_seconds": 10,
                "acknowledge_provider_data_sharing": True,
            },
        )
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "LIVE_CALLS_DISABLED"
    assert provider.calls == 0
