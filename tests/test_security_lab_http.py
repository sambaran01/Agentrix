from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from agentrix.studio import StudioSettings, create_app, security_lab, service
from agentrix.studio.operator_session import OperatorSessionError


def test_security_lab_mutation_uses_existing_session_and_csrf_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = uuid4()

    def authenticate(
        coordinator_url: str,
        cookie: str | None,
        *,
        csrf_header: str | None,
        mutating: bool,
    ):
        if not cookie:
            raise OperatorSessionError("UNAUTHORIZED")
        if mutating and csrf_header != "valid-csrf":
            raise OperatorSessionError("CSRF_REQUIRED")
        return owner

    monkeypatch.setattr(service, "authenticate_operator_session", authenticate)
    monkeypatch.setattr(service, "recover_campaigns", lambda _dsn, _owner: None)
    monkeypatch.setattr(
        service, "recover_interrupted_ingestions", lambda _dsn, _owner: None
    )
    app = create_app(
        StudioSettings(
            scenario_directory=tmp_path / "scenarios",
            artifacts_directory=tmp_path / "artifacts",
            rag_database_url="postgresql://localhost/test",
            rag_coordinator_url="http://127.0.0.1:8081",
        )
    )

    async def requests() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            path = "/api/v1/security-lab/redact-preview"
            body = {"stage": "input", "text": "alice@example.com"}
            missing_session = await client.post(
                path, json=body, headers={"Origin": "http://127.0.0.1:5173"}
            )
            missing_csrf = await client.post(
                path,
                json=body,
                headers={
                    "Origin": "http://127.0.0.1:5173",
                    "Cookie": "agentrix_provider_session=" + "a" * 64,
                },
            )
            valid = await client.post(
                path,
                json=body,
                headers={
                    "Origin": "http://127.0.0.1:5173",
                    "Cookie": "agentrix_provider_session=" + "a" * 64,
                    "X-Agentrix-CSRF": "valid-csrf",
                },
            )
            return missing_session, missing_csrf, valid

    missing_session, missing_csrf, valid = asyncio.run(requests())
    assert missing_session.status_code == 401
    assert missing_csrf.status_code == 403
    assert valid.status_code == 200, valid.text
    assert valid.json()["redacted_preview"] == "[REDACTED]"
    assert "alice@example.com" not in valid.text


def test_dataset_import_uses_csrf_and_never_echoes_source_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = uuid4()
    captured: list[dict[str, object]] = []

    def authenticate(
        coordinator_url: str,
        cookie: str | None,
        *,
        csrf_header: str | None,
        mutating: bool,
    ):
        if not cookie:
            raise OperatorSessionError("UNAUTHORIZED")
        if mutating and csrf_header != "valid-csrf":
            raise OperatorSessionError("CSRF_REQUIRED")
        return owner

    def create_dataset(
        _dsn: str,
        _owner: object,
        name: str,
        description: str,
        cases: list[dict[str, object]],
    ) -> dict[str, object]:
        captured.extend(cases)
        return {"id": str(uuid4()), "name": name, "description": description}

    monkeypatch.setattr(service, "authenticate_operator_session", authenticate)
    monkeypatch.setattr(service, "recover_campaigns", lambda _dsn, _owner: None)
    monkeypatch.setattr(
        service, "recover_interrupted_ingestions", lambda _dsn, _owner: None
    )
    monkeypatch.setattr(security_lab, "create_dataset", create_dataset)
    app = create_app(
        StudioSettings(
            scenario_directory=tmp_path / "scenarios",
            artifacts_directory=tmp_path / "artifacts",
            rag_database_url="postgresql://localhost/test",
            rag_coordinator_url="http://127.0.0.1:8081",
        )
    )
    headers = {
        "Origin": "http://127.0.0.1:5173",
        "Cookie": "agentrix_provider_session=" + "a" * 64,
    }
    body = {
        "name": "imported set",
        "format": "jsonl",
        "content": '{"question":"alice@example.com"}',
    }

    async def requests() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            missing_csrf = await client.post(
                "/api/v1/security-lab/datasets/import", json=body, headers=headers
            )
            invalid = await client.post(
                "/api/v1/security-lab/datasets/import",
                json={**body, "content": '{"question":"x","unknown":1}'},
                headers={**headers, "X-Agentrix-CSRF": "valid-csrf"},
            )
            valid = await client.post(
                "/api/v1/security-lab/datasets/import",
                json=body,
                headers={**headers, "X-Agentrix-CSRF": "valid-csrf"},
            )
            return missing_csrf, invalid, valid

    missing_csrf, invalid, valid = asyncio.run(requests())
    assert missing_csrf.status_code == 403
    assert invalid.status_code == 422
    assert valid.status_code == 201, valid.text
    assert "alice@example.com" not in valid.text
    assert captured[0]["question"] == "alice@example.com"
