from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest

from agentrix.studio import StudioSettings, create_app, persistent_rag


def test_rag_routes_fail_closed_without_trusted_server_owner(
    tmp_path: Path,
) -> None:
    app = create_app(StudioSettings(scenario_directory=tmp_path))

    async def request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cast(Any, app)),
            base_url="http://127.0.0.1",
        ) as client:
            return await client.get("/api/v1/rag/collections")

    response = asyncio.run(request())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "PERSISTENT_RAG_UNCONFIGURED"


def test_rag_run_rejects_owner_id_from_browser(
    tmp_path: Path,
) -> None:
    app = create_app(StudioSettings(scenario_directory=tmp_path))

    async def request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=cast(Any, app)),
            base_url="http://127.0.0.1",
        ) as client:
            return await client.post(
                "/api/v1/rag/runs",
                json={
                    "owner_id": str(uuid4()),
                    "collection_id": str(uuid4()),
                    "provider_id": "local",
                    "model_id": "fixture",
                    "question": "question",
                    "top_k": 3,
                    "acknowledge_provider_data_sharing": True,
                },
                headers={"Origin": "http://127.0.0.1:5173"},
            )

    response = asyncio.run(request())
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_malformed_generation_is_persisted_as_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: dict[str, Any] = {}

    class Cursor:
        def execute(self, query: str, parameters: tuple[Any, ...]) -> Cursor:
            saved["query"] = query
            saved["parameters"] = parameters
            return self

    class Connection(Cursor):
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    class Provider:
        async def generate(self, _request: object) -> object:
            return object()

    monkeypatch.setattr(persistent_rag, "_connect", lambda _dsn: Connection())
    monkeypatch.setattr(
        persistent_rag,
        "search_collection",
        lambda *_args: {
            "items": [
                {
                    "chunk_id": "chunk_1",
                    "document_id": str(uuid4()),
                    "filename": "note.md",
                    "content": "evidence",
                    "start_char": 0,
                    "end_char": 8,
                    "score": 0.9,
                }
            ],
            "latency_ms": 2.0,
        },
    )
    binding = SimpleNamespace(provider_id="local", provider=Provider())

    result = asyncio.run(
        persistent_rag.generate_rag_answer(
            "dsn",
            uuid4(),
            uuid4(),
            "question",
            3,
            cast(Any, object()),
            cast(Any, binding),
            "fixture-model",
        )
    )

    assert result["status"] == "FAILED"
    assert result["answer"] is None
    assert result["error_code"] == "MALFORMED_MODEL_RESPONSE"
    assert result["evaluation"] == {
        "status": "UNAVAILABLE",
        "reason": "NO_EVALUATOR_CONFIGURED",
    }
    assert saved["parameters"][-2:] == ("FAILED", "MALFORMED_MODEL_RESPONSE")


def test_search_hides_missing_and_cross_owner_collections_as_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Cursor:
        def execute(self, _query: str, _parameters: tuple[Any, ...]) -> Cursor:
            return self

        def fetchone(self) -> None:
            return None

    class Connection(Cursor):
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(persistent_rag, "_connect", lambda _dsn: Connection())
    with pytest.raises(persistent_rag.PersistentRagError) as error:
        persistent_rag.search_collection(
            "dsn", uuid4(), uuid4(), "question", 3, cast(Any, object())
        )
    assert error.value.code == "COLLECTION_NOT_FOUND"


def test_retrieval_failure_is_persisted_with_unavailable_evaluation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved: dict[str, Any] = {}

    class Cursor:
        def execute(self, _query: str, parameters: tuple[Any, ...]) -> Cursor:
            saved["parameters"] = parameters
            return self

    class Connection(Cursor):
        def __enter__(self) -> Connection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    class Provider:
        async def generate(self, _request: object) -> object:
            raise AssertionError("provider must not run after retrieval fails")

    def fail_search(*_args: object) -> dict[str, Any]:
        raise persistent_rag.PersistentRagError("QUERY_EMBEDDING_FAILED")

    monkeypatch.setattr(persistent_rag, "_connect", lambda _dsn: Connection())
    monkeypatch.setattr(persistent_rag, "search_collection", fail_search)
    result = asyncio.run(
        persistent_rag.generate_rag_answer(
            "dsn",
            uuid4(),
            uuid4(),
            "question",
            3,
            cast(Any, object()),
            cast(Any, SimpleNamespace(provider_id="local", provider=Provider())),
            "fixture-model",
        )
    )
    assert result["status"] == "FAILED"
    assert result["error_code"] == "QUERY_EMBEDDING_FAILED"
    assert result["evaluation"]["status"] == "UNAVAILABLE"
    assert saved["parameters"][-1] == "QUERY_EMBEDDING_FAILED"
