from __future__ import annotations

import asyncio
import selectors
import time
from pathlib import Path
from typing import cast

import httpx
import pytest

from agentrix.studio import StudioSettings, create_app
from agentrix.studio import service as studio_service


class _SandboxedSelector(selectors.SelectSelector):
    def select(self, timeout: float | None = None):  # type: ignore[no-untyped-def]
        if not self.get_map():
            if timeout is not None and timeout > 0:
                time.sleep(timeout)
            return []
        return super().select(timeout)


class _SandboxedLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        super().__init__(selector=_SandboxedSelector())

    def _make_self_pipe(self) -> None:
        self._ssock = None
        self._csock = None
        self._internal_fds = 0

    def _write_to_self(self) -> None:
        pass

    def _close_self_pipe(self) -> None:
        pass


def _run(coroutine):  # type: ignore[no-untyped-def]
    with asyncio.Runner(loop_factory=_SandboxedLoop) as runner:
        return runner.run(coroutine)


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
        timeout=5.0,
    ) as client:
        return await client.request(
            method,
            path,
            json=payload,
            headers={"Origin": "http://127.0.0.1:5173"},
        )


def _app(tmp_path: Path):
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    return create_app(
        StudioSettings(
            scenario_directory=scenarios,
            artifacts_directory=tmp_path / "artifacts",
        )
    )


def _create_rag_evaluation(app: object, dataset_id: str) -> str:
    response = _run(
        _request(
            app,
            "POST",
            "/api/v1/evaluations/rag",
            payload={
                "dataset_id": dataset_id,
                "dataset_version": "v1",
                "corpus_version": "corpus-v1",
                "k": 1,
                "samples": [
                    {
                        "query_id": "query-1",
                        "ranked_document_ids": ["doc-1"],
                        "relevance": {"doc-1": 1},
                        "retrieval_latency_ms": 1.5,
                    }
                ],
            },
        )
    )
    assert response.status_code == 201, response.text
    return response.json()["artifact_id"]


def test_history_paginates_and_filters_fixed_artifact_kinds(tmp_path: Path) -> None:
    app = _app(tmp_path)
    artifact_ids = tuple(
        _create_rag_evaluation(app, f"dataset-{index}") for index in range(3)
    )

    first = _run(
        _request(
            app,
            "GET",
            "/api/v1/evaluations/history?kind=rag_evaluation&limit=2&offset=0",
        )
    )
    second = _run(
        _request(
            app,
            "GET",
            "/api/v1/evaluations/history?kind=rag_evaluation&limit=2&offset=2",
        )
    )
    empty_kind = _run(
        _request(
            app,
            "GET",
            "/api/v1/evaluations/history?kind=groundedness",
        )
    )

    assert first.status_code == second.status_code == empty_kind.status_code == 200
    assert len(first.json()["items"]) == 2
    assert first.json()["has_more"] is True
    assert first.json()["next_offset"] == 2
    assert len(second.json()["items"]) == 1
    assert second.json()["has_more"] is False
    paged_ids = {
        item["artifact_id"] for item in first.json()["items"] + second.json()["items"]
    }
    assert paged_ids == set(artifact_ids)
    assert empty_kind.json()["items"] == []


@pytest.mark.parametrize(
    "kind",
    (
        "rag_evaluation",
        "groundedness",
        "rag_lab",
        "prompt_injection",
        "model_comparison",
    ),
)
def test_history_accepts_each_supported_kind(tmp_path: Path, kind: str) -> None:
    response = _run(
        _request(_app(tmp_path), "GET", f"/api/v1/evaluations/history?kind={kind}")
    )

    assert response.status_code == 200
    assert response.json()["items"] == []


@pytest.mark.parametrize(
    "query",
    (
        "?kind=unknown",
        "?limit=0",
        "?limit=101",
        "?offset=-1",
        "?offset=1000001",
    ),
)
def test_history_rejects_unknown_kinds_and_unbounded_pages(
    tmp_path: Path, query: str
) -> None:
    response = _run(
        _request(_app(tmp_path), "GET", f"/api/v1/evaluations/history{query}")
    )
    assert response.status_code == 422


def test_history_skips_corrupt_and_noncanonical_artifacts(tmp_path: Path) -> None:
    app = _app(tmp_path)
    valid_id = _create_rag_evaluation(app, "safe-dataset")
    rag_root = tmp_path / "artifacts" / "evaluations"
    corrupt_id = "4f28782e-cb4c-43d5-977d-23cc620a3554"
    corrupt_path = rag_root / corrupt_id
    corrupt_path.mkdir(parents=True)
    (corrupt_path / "evaluation.json").write_text("{broken", encoding="utf-8")
    malformed = rag_root / "not-a-uuid"
    malformed.mkdir()
    (malformed / "evaluation.json").write_text("{}", encoding="utf-8")

    response = _run(
        _request(
            app,
            "GET",
            "/api/v1/evaluations/history?kind=rag_evaluation&limit=100",
        )
    )

    assert response.status_code == 200
    body = response.json()
    assert body["invalid_count"] == 1
    assert [item["artifact_id"] for item in body["items"]] == [valid_id]
    assert body["has_more"] is False


def test_history_does_not_follow_symlink_artifact_directories(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    rag_root = tmp_path / "artifacts" / "evaluations"
    outside = tmp_path / "outside"
    outside.mkdir()
    corrupt_id = "4f28782e-cb4c-43d5-977d-23cc620a3554"
    try:
        (rag_root / corrupt_id).symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symlink creation is unavailable: {error}")

    response = _run(
        _request(
            app,
            "GET",
            "/api/v1/evaluations/history?kind=rag_evaluation",
        )
    )

    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["invalid_count"] == 1


def test_history_returns_only_validated_safe_metadata(tmp_path: Path) -> None:
    app = _app(tmp_path)
    _create_rag_evaluation(app, "safe-dataset")

    response = _run(_request(app, "GET", "/api/v1/evaluations/history"))

    assert response.status_code == 200
    body = response.json()
    item = body["items"][0]
    assert set(item) == {
        "kind",
        "artifact_id",
        "schema_version",
        "status",
        "observed_file_mtime",
    }
    assert item["kind"] == "rag_evaluation"
    assert item["schema_version"] == 1
    assert item["status"] == "RECORDED"
    assert "query" not in response.text
    assert "document" not in response.text
    assert "answer" not in response.text
    assert "api_key" not in response.text


def test_history_caps_filesystem_scan_and_reports_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path)
    for index in range(3):
        _create_rag_evaluation(app, f"bounded-dataset-{index}")
    monkeypatch.setattr(studio_service, "_MAX_EVALUATION_ARTIFACT_SCAN", 2)

    first = _run(
        _request(
            app,
            "GET",
            "/api/v1/evaluations/history?kind=rag_evaluation&limit=1&offset=0",
        )
    )
    second = _run(
        _request(
            app,
            "GET",
            "/api/v1/evaluations/history?kind=rag_evaluation&limit=1&offset=1",
        )
    )

    assert first.status_code == second.status_code == 200
    assert first.json()["has_more"] is True
    assert first.json()["scan_truncated"] is True
    assert second.json()["has_more"] is False
    assert second.json()["scan_truncated"] is True
