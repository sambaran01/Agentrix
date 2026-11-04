from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from agentrix.studio import StudioSettings, create_app, evaluation_routes, service


def test_json_arrays_create_dataset_and_rubric_over_authenticated_http(
    tmp_path: Path, monkeypatch: Any
) -> None:
    owner = uuid4()
    auth_calls: list[tuple[str | None, str | None, bool]] = []

    def authenticate(
        coordinator_url: str,
        cookie: str | None,
        *,
        csrf_header: str | None,
        mutating: bool,
    ):
        auth_calls.append((cookie, csrf_header, mutating))
        return owner

    monkeypatch.setattr(service, "authenticate_operator_session", authenticate)
    monkeypatch.setattr(service, "recover_eval_jobs", lambda _dsn, _owner: None)
    monkeypatch.setattr(
        service, "recover_interrupted_ingestions", lambda _dsn, _owner: None
    )
    monkeypatch.setattr(
        evaluation_routes,
        "create_dataset",
        lambda _dsn, _owner, name, description, cases: {
            "dataset_id": str(uuid4()),
            "name": name,
            "description": description,
            "version": 1,
            "cases": cases,
        },
    )
    monkeypatch.setattr(
        evaluation_routes,
        "create_rubric",
        lambda _dsn, _owner, name, definition: {
            "rubric_id": str(uuid4()),
            "version": 1,
            "name": name,
            "definition": definition,
        },
    )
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
        "Cookie": "agentrix_provider_session=" + ("a" * 64),
        "X-Agentrix-CSRF": "test-csrf-token",
    }
    dataset_payload = {
        "name": "JSON array import",
        "cases": [
            {"case_id": "first", "input": {"question": "First?"}},
            {"case_id": "second", "input": {"question": "Second?"}},
        ],
    }
    rubric_payload = {
        "name": "JSON array rubric",
        "criteria": [
            {
                "id": "accuracy",
                "name": "Accuracy",
                "weight": 1.0,
                "min_score": 0,
                "max_score": 100,
                "instructions": "Score factual accuracy.",
            }
        ],
        "pass_threshold": 70,
        "judge_instructions": "Use only the supplied evidence.",
    }

    async def request() -> tuple[httpx.Response, httpx.Response]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            dataset_response = await client.post(
                "/api/v1/evaluation-lab/datasets",
                json=dataset_payload,
                headers=headers,
            )
            rubric_response = await client.post(
                "/api/v1/evaluation-lab/rubrics",
                json=rubric_payload,
                headers=headers,
            )
            return dataset_response, rubric_response

    dataset_response, rubric_response = asyncio.run(request())
    assert dataset_response.status_code == 201, dataset_response.text
    assert [case["case_id"] for case in dataset_response.json()["cases"]] == [
        "first",
        "second",
    ]
    assert rubric_response.status_code == 201, rubric_response.text
    assert rubric_response.json()["definition"]["criteria"][0]["id"] == "accuracy"
    assert auth_calls == [
        (headers["Cookie"], headers["X-Agentrix-CSRF"], True),
        (headers["Cookie"], headers["X-Agentrix-CSRF"], True),
    ]


def test_rag_judge_endpoint_rejects_malformed_run_uuid_with_422(
    tmp_path: Path, monkeypatch: Any
) -> None:
    owner = uuid4()
    monkeypatch.setattr(
        service,
        "authenticate_operator_session",
        lambda *_args, **_kwargs: owner,
    )
    monkeypatch.setattr(service, "recover_eval_jobs", lambda _dsn, _owner: None)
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
    headers = {
        "Origin": "http://127.0.0.1:5173",
        "Cookie": "agentrix_provider_session=" + ("a" * 64),
        "X-Agentrix-CSRF": "test-csrf-token",
    }

    async def request() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1",
        ) as client:
            return await client.post(
                "/api/v1/evaluation-lab/judges/rag",
                json={
                    "run_id": "not-a-uuid",
                    "rubric_id": str(uuid4()),
                    "rubric_version": 1,
                    "provider_id": "fixture",
                    "model_id": "fixture-v1",
                    "acknowledge_provider_data_sharing": True,
                },
                headers=headers,
            )

    response = asyncio.run(request())
    assert response.status_code == 422, response.text
