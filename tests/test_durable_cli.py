import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from agentrix.cli import app
from agentrix.durable.models import DurableTimelinePage, DurableWorkflow

WORKFLOW_ID = "16adcd42-a2d8-4809-9121-3494dc62b539"


def _workflow() -> DurableWorkflow:
    return DurableWorkflow.model_validate_json(
        json.dumps(
            {
                "id": WORKFLOW_ID,
                "name": "from-cli",
                "status": "PENDING",
                "created_at": "2026-10-23T12:00:00Z",
                "updated_at": "2026-10-23T12:00:00Z",
                "completed_at": None,
                "version": 1,
            }
        )
    )


def test_durable_help_is_separate_from_local_test_command() -> None:
    runner = CliRunner()

    root = runner.invoke(app, ["--help"])
    durable = runner.invoke(app, ["durable", "--help"])

    assert root.exit_code == 0
    assert "durable" in root.output
    assert durable.exit_code == 0
    for command in (
        "submit",
        "status",
        "steps",
        "results",
        "events",
        "attempts",
        "timeline",
        "trace",
        "metrics",
        "explain",
        "cancel",
    ):
        assert command in durable.output
    assert "submit a durable" in durable.output.lower()


def test_submit_reads_json_and_uses_typed_client_without_serializing_callables(
    tmp_path: Path, monkeypatch: Any
) -> None:
    operator_credential = "agx_op_v1_" + "b" * 64
    monkeypatch.setenv("AGENTRIX_OPERATOR_CREDENTIAL", operator_credential)
    request_file = tmp_path / "workflow.json"
    request_file.write_text(
        json.dumps(
            {
                "name": "from-cli",
                "input": {"message": "hello"},
                "steps": [
                    {
                        "name": "identity",
                        "handler_id": "json.identity",
                        "input": {"value": 42},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    captured: dict[str, Any] = {}

    class FakeClient:
        def __init__(
            self,
            base_url: str,
            *,
            worker_auth_token: str | None = None,
            operator_credential: str | None = None,
        ) -> None:
            captured["base_url"] = base_url
            captured["worker_auth_token"] = worker_auth_token
            captured["operator_credential"] = operator_credential

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def create_workflow(self, **kwargs: Any) -> DurableWorkflow:
            captured["request"] = kwargs
            return _workflow()

    monkeypatch.setattr("agentrix.durable.client.AsyncDurableClient", FakeClient)
    result = CliRunner().invoke(
        app,
        [
            "durable",
            "--coordinator-url",
            "http://127.0.0.1:9090",
            "submit",
            str(request_file),
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["id"] == WORKFLOW_ID
    assert captured["base_url"] == "http://127.0.0.1:9090"
    assert captured["operator_credential"] == operator_credential
    submitted = captured["request"]
    assert submitted["name"] == "from-cli"
    assert submitted["steps"][0].handler_id == "json.identity"
    assert callable(submitted["steps"][0].handler_id) is False


def test_durable_submit_rejects_scenario_yaml_and_oversized_json(
    tmp_path: Path,
) -> None:
    invalid = tmp_path / "scenario.yaml"
    invalid.write_text("schema_version: 1", encoding="utf-8")
    result = CliRunner().invoke(app, ["durable", "submit", str(invalid)])

    assert result.exit_code == 2
    assert "workflow JSON" in result.output

    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b" " * (2 * 1024 * 1024 + 1))
    too_large = CliRunner().invoke(app, ["durable", "submit", str(oversized)])
    assert too_large.exit_code == 2
    assert "exceeds the 2 MiB" in too_large.output


def test_status_api_failure_is_sanitized_and_uses_error_exit_code(
    monkeypatch: Any,
) -> None:
    from agentrix.durable.errors import CoordinatorApiError

    class FakeClient:
        def __init__(self, _base_url: str) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get_workflow(self, _workflow_id: str) -> DurableWorkflow:
            raise CoordinatorApiError(404, "not_found")

    monkeypatch.setattr("agentrix.durable.client.AsyncDurableClient", FakeClient)
    result = CliRunner().invoke(app, ["durable", "status", WORKFLOW_ID])

    assert result.exit_code == 2
    assert "HTTP 404" in result.output


def test_timeline_command_emits_typed_json(monkeypatch: Any) -> None:
    page = DurableTimelinePage.model_validate_json(
        json.dumps(
            {
                "workflow_id": WORKFLOW_ID,
                "trace_id": "16adcd42a2d8480991213494dc62b539",
                "entries": [
                    {
                        "event_id": None,
                        "sort_id": "5c61eb1a-c34e-48fb-bb5b-f82954f614e6",
                        "occurred_at": None,
                        "recorded_at": "2026-10-24T10:00:00Z",
                        "event_type": "span.retrieval",
                        "step_id": "5c61eb1a-c34e-48fb-bb5b-f82954f614e6",
                        "attempt_id": "5c61eb1a-c34e-48fb-bb5b-f82954f614e6",
                        "operation_ref": "a" * 64,
                        "worker_id": "5c61eb1a-c34e-48fb-bb5b-f82954f614e6",
                        "sequence": None,
                        "status": "ok",
                        "source": "diagnostic_span",
                        "trace_id": "16adcd42a2d8480991213494dc62b539",
                        "span_id": "5c61eb1ac34e48fb",
                        "parent_span_id": None,
                        "duration_ms": 6,
                        "error_category": None,
                        "fault_injected": False,
                        "result_count": 3,
                        "top_k": 4,
                        "span_sequence": 2,
                    }
                ],
                "limit": 50,
                "offset": 0,
                "diagnostic_status": "partial",
                "diagnostic_reason_codes": ["diagnostic_evidence_missing_for_attempts"],
                "diagnostic_known_limitations": [
                    "unmanaged_operations_not_observed_by_contract"
                ],
            }
        )
    )

    class FakeClient:
        def __init__(self, _base_url: str) -> None:
            pass

        async def __aenter__(self) -> "FakeClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get_workflow_timeline(
            self, _workflow_id: str, *, limit: int, offset: int
        ) -> DurableTimelinePage:
            assert limit == 50
            assert offset == 0
            return page

    monkeypatch.setattr("agentrix.durable.client.AsyncDurableClient", FakeClient)
    result = CliRunner().invoke(app, ["durable", "timeline", WORKFLOW_ID, "--json"])

    assert result.exit_code == 0, result.output
    output = json.loads(result.output)
    assert output["entries"][0]["occurred_at"] is None
    assert output["entries"][0]["operation_ref"] == "a" * 64
    assert output["diagnostic_reason_codes"] == [
        "diagnostic_evidence_missing_for_attempts"
    ]
