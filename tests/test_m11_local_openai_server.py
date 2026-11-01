"""Security and request-accounting tests for the M11 loopback provider."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from tests.fixtures.m11_local_openai_server import ProviderHandler


@pytest.fixture
def local_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[tuple[str, Path, Path]]:
    counter_path = tmp_path / "provider-counter.txt"
    request_log_path = tmp_path / "provider-requests.jsonl"
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_KEY", "synthetic-test-key")
    monkeypatch.setenv("AGENTRIX_TEST_MODEL_ID", "local-model-v1")
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_COUNTER", str(counter_path))
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_REQUEST_LOG", str(request_log_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", counter_path, request_log_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_local_provider_logs_sanitized_success_and_counts_request(
    local_provider: tuple[str, Path, Path],
) -> None:
    endpoint, counter_path, request_log_path = local_provider
    with httpx.Client(trust_env=False) as client:
        response = client.post(
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer synthetic-test-key"},
            json={
                "model": "local-model-v1",
                "messages": [{"content": "private prompt"}],
            },
        )

    assert response.status_code == 200
    assert response.headers["x-request-id"] == "local-provider-request-1"
    assert counter_path.read_text(encoding="ascii") == "1"
    [logged] = [json.loads(line) for line in request_log_path.read_text().splitlines()]
    assert logged == {
        "count": 1,
        "request_id": "local-provider-request-1",
        "model": "local-model-v1",
        "path": "/v1/chat/completions",
    }
    log_text = request_log_path.read_text(encoding="utf-8")
    assert "synthetic-test-key" not in log_text
    assert "private prompt" not in log_text


def test_local_provider_rejects_bad_credentials_without_counting(
    local_provider: tuple[str, Path, Path],
) -> None:
    endpoint, counter_path, request_log_path = local_provider
    with httpx.Client(trust_env=False) as client:
        response = client.post(
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer incorrect-test-key"},
            json={"model": "local-model-v1", "messages": []},
        )

    assert response.status_code == 401
    assert not counter_path.exists()
    assert not request_log_path.exists()


def test_local_provider_counts_authenticated_request_for_unavailable_model(
    local_provider: tuple[str, Path, Path],
) -> None:
    endpoint, counter_path, request_log_path = local_provider
    with httpx.Client(trust_env=False) as client:
        response = client.post(
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer synthetic-test-key"},
            json={"model": "unknown-model", "messages": []},
        )

    assert response.status_code == 404
    assert counter_path.read_text(encoding="ascii") == "1"
    [logged] = [json.loads(line) for line in request_log_path.read_text().splitlines()]
    assert logged["model"] == "unknown-model"


def test_local_provider_can_drop_first_response_after_accepting_request(
    local_provider: tuple[str, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint, counter_path, request_log_path = local_provider
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_FAULT", "drop_first")
    request = {
        "model": "local-model-v1",
        "messages": [{"content": "private prompt"}],
    }

    with httpx.Client(trust_env=False) as client, pytest.raises(httpx.TransportError):
        client.post(
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer synthetic-test-key"},
            json=request,
            timeout=2,
        )

    assert counter_path.read_text(encoding="ascii") == "1"
    logged = [json.loads(line) for line in request_log_path.read_text().splitlines()]
    assert logged[0]["request_id"] == "local-provider-request-1"

    with httpx.Client(trust_env=False) as client:
        retry_response = client.post(
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer synthetic-test-key"},
            json=request,
        )
    assert retry_response.status_code == 200
    assert counter_path.read_text(encoding="ascii") == "2"


def test_local_provider_can_pause_after_acceptance_until_harness_releases_it(
    local_provider: tuple[str, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint, counter_path, request_log_path = local_provider
    accepted_marker = counter_path.with_name("provider-accepted.marker")
    release_marker = counter_path.with_name("provider-release.marker")
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_FAULT", "pause_after_accept")
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_ACCEPTED_MARKER", str(accepted_marker))
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_RELEASE_MARKER", str(release_marker))
    request = {
        "model": "local-model-v1",
        "messages": [{"content": "private prompt"}],
    }

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            httpx.post,
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer synthetic-test-key"},
            json=request,
            timeout=5,
            trust_env=False,
        )
        deadline = time.monotonic() + 2
        while not accepted_marker.exists() and time.monotonic() < deadline:
            threading.Event().wait(0.01)
        assert accepted_marker.read_text(encoding="ascii") == "local-provider-request-1"
        assert counter_path.read_text(encoding="ascii") == "1"
        assert len(request_log_path.read_text(encoding="utf-8").splitlines()) == 1
        release_marker.write_text("release", encoding="ascii")
        assert pending.result(timeout=2).status_code == 200


def test_local_provider_pauses_only_first_accepted_request_when_requested(
    local_provider: tuple[str, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    endpoint, counter_path, _ = local_provider
    accepted_marker = counter_path.with_name("provider-accepted.marker")
    release_marker = counter_path.with_name("provider-release.marker")
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_FAULT", "pause_first_after_accept")
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_ACCEPTED_MARKER", str(accepted_marker))
    monkeypatch.setenv("AGENTRIX_TEST_PROVIDER_RELEASE_MARKER", str(release_marker))
    request = {
        "model": "local-model-v1",
        "messages": [{"content": "private prompt"}],
    }

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            httpx.post,
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer synthetic-test-key"},
            json=request,
            timeout=5,
            trust_env=False,
        )
        deadline = time.monotonic() + 2
        while not accepted_marker.exists() and time.monotonic() < deadline:
            threading.Event().wait(0.01)
        assert accepted_marker.read_text(encoding="ascii") == "local-provider-request-1"
        assert counter_path.read_text(encoding="ascii") == "1"
        release_marker.write_text("release", encoding="ascii")
        assert pending.result(timeout=2).status_code == 200

    with httpx.Client(trust_env=False) as client:
        second = client.post(
            f"{endpoint}/v1/chat/completions",
            headers={"Authorization": "Bearer synthetic-test-key"},
            json=request,
        )
    assert second.status_code == 200
    assert counter_path.read_text(encoding="ascii") == "2"
