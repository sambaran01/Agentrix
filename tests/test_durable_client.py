import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError

from agentrix.durable.client import AsyncDurableClient
from agentrix.durable.errors import (
    AmbiguousWorkflowSubmissionCancelledError,
    AmbiguousWorkflowSubmissionError,
    CoordinatorApiError,
    CoordinatorProtocolError,
    WorkflowWaitTimeoutError,
)
from agentrix.durable.models import (
    DurablePolicyDecision,
    DurablePolicyRule,
    DurableRetryPolicy,
    DurableStepInput,
    DurableStepResult,
    DurableWorkflow,
    DurableWorkflowInput,
    DurableWorkflowPolicy,
    StepStatus,
    WorkflowStatus,
)

WORKFLOW_ID = "16adcd42-a2d8-4809-9121-3494dc62b539"
STEP_ID = "5c61eb1a-c34e-48fb-bb5b-f82954f614e6"
NOW = "2026-10-23T12:00:00Z"
SECOND_STEP_ID = "2c61eb1a-c34e-48fb-bb5b-f82954f614e6"


def workflow_payload(status: str = "PENDING") -> dict[str, Any]:
    return {
        "id": WORKFLOW_ID,
        "name": "integration",
        "status": status,
        "created_at": NOW,
        "updated_at": NOW,
        "completed_at": None,
        "version": 1,
        "future_additive_field": "ignored",
    }


def test_dependencies_preserve_presence_without_changing_legacy_defaults() -> None:
    step = DurableStepInput(name="identity", handler_id="json.identity")
    body = DurableWorkflowInput(name="legacy", steps=[step]).model_dump(mode="json")
    assert "depends_on" not in body["steps"][0]
    assert body["input"] == {}
    assert body["steps"][0]["input"] is None
    assert body["steps"][0]["id"] is None
    assert body["steps"][0]["retry_policy"]["max_attempts"] == 3
    assert "policy" not in body
    restored = DurableWorkflowInput.model_validate_json(json.dumps(body))
    assert "depends_on" not in restored.steps[0].model_fields_set


def test_policy_is_versioned_strict_and_serializes_exact_handler_rules() -> None:
    policy = DurableWorkflowPolicy(
        policy_id="local-ops",
        version=1,
        default_decision=DurablePolicyDecision.DENY,
        rules=[
            DurablePolicyRule(
                handler_id="payment.refund",
                decision=DurablePolicyDecision.REQUIRE_APPROVAL,
            )
        ],
    )
    request = DurableWorkflowInput(
        name="protected",
        steps=[DurableStepInput(name="refund", handler_id="payment.refund")],
        policy=policy,
    )
    body = request.model_dump(mode="json")

    assert body["policy"] == {
        "schema_version": 1,
        "policy_id": "local-ops",
        "version": 1,
        "default_decision": "DENY",
        "rules": [{"handler_id": "payment.refund", "decision": "REQUIRE_APPROVAL"}],
    }
    assert body["steps"][0]["handler_id"] == "payment.refund"
    assert StepStatus.WAITING_APPROVAL.value == "WAITING_APPROVAL"


@pytest.mark.parametrize(
    "payload",
    [
        {
            "schema_version": 2,
            "policy_id": "p",
            "version": 1,
            "default_decision": "DENY",
        },
        {"policy_id": "Uppercase", "version": 1, "default_decision": "DENY"},
        {"policy_id": "p", "version": 0, "default_decision": "DENY"},
        {
            "policy_id": "p",
            "version": 1,
            "default_decision": "ALLOW",
            "actor": "operator",
        },
        {
            "policy_id": "p",
            "version": 1,
            "default_decision": "DENY",
            "rules": [
                {"handler_id": "payment.refund", "decision": "ALLOW"},
                {"handler_id": "payment.refund", "decision": "DENY"},
            ],
        },
        {
            "policy_id": "p",
            "version": 1,
            "default_decision": "DENY",
            "rules": [{"handler_id": "payment.Refund", "decision": "ALLOW"}],
        },
    ],
)
def test_policy_rejects_malformed_or_ambiguous_data(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DurableWorkflowPolicy.model_validate(payload)


def test_workflow_policy_input_rejects_client_actor_identity() -> None:
    with pytest.raises(ValidationError):
        DurableWorkflowInput.model_validate(
            {
                "name": "spoofed",
                "steps": [{"name": "identity", "handler_id": "json.identity"}],
                "actor": "local_operator",
            }
        )


def test_graph_accepts_multiple_explicit_roots_and_join() -> None:
    graph = DurableWorkflowInput.model_validate_json(
        json.dumps(
            {
                "name": "multiple-roots",
                "steps": [
                    {"name": "identity", "handler_id": "json.identity", **step}
                    for step in [
                        {"id": STEP_ID, "depends_on": []},
                        {"id": SECOND_STEP_ID, "depends_on": []},
                        {"id": WORKFLOW_ID, "depends_on": [STEP_ID, SECOND_STEP_ID]},
                    ]
                ],
            }
        )
    )
    assert [step.depends_on for step in graph.steps] == [
        [],
        [],
        [UUID(STEP_ID), UUID(SECOND_STEP_ID)],
    ]


def test_dependency_lists_do_not_coerce_python_values() -> None:
    for value in (None, (), [STEP_ID]):
        with pytest.raises(ValidationError):
            DurableStepInput.model_validate(
                {
                    "id": UUID(STEP_ID),
                    "name": "identity",
                    "handler_id": "json.identity",
                    "depends_on": value,
                }
            )


def test_client_submits_explicit_graph_roots_and_edges_and_reads_them() -> None:
    seen: list[httpx.Request] = []
    graph_payload = {
        "workflow_id": WORKFLOW_ID,
        "nodes": [
            {"step_id": STEP_ID, "name": "root", "ordinal": 0, "depends_on": []},
            {
                "step_id": SECOND_STEP_ID,
                "name": "child",
                "ordinal": 1,
                "depends_on": [STEP_ID],
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST":
            return httpx.Response(201, json=workflow_payload())
        return httpx.Response(200, json=graph_payload)

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            await client.create_workflow(
                name="graph",
                input=None,
                steps=[
                    DurableStepInput(
                        id=UUID(STEP_ID),
                        name="root",
                        handler_id="json.identity",
                        depends_on=[],
                        input=None,
                    ),
                    DurableStepInput(
                        id=UUID(SECOND_STEP_ID),
                        name="child",
                        handler_id="json.identity",
                        depends_on=[UUID(STEP_ID)],
                    ),
                ],
            )
            graph = await client.get_workflow_graph(UUID(WORKFLOW_ID))
            assert graph.workflow_id == UUID(WORKFLOW_ID)
            assert graph.nodes[1].depends_on == [UUID(STEP_ID)]
            assert graph.model_dump(mode="json") == graph_payload

    asyncio.run(run())
    body = json.loads(seen[0].content)
    assert body["input"] is None
    assert body["steps"][0]["input"] is None
    assert [step["depends_on"] for step in body["steps"]] == [[], [STEP_ID]]
    assert seen[1].method == "GET"
    assert seen[1].url.path == f"/v1/workflows/{WORKFLOW_ID}/graph"


def test_configured_operator_credential_is_used_for_all_workflow_submissions() -> None:
    operator_credential = "agx_op_v1_" + "a" * 64
    worker_auth_token = "worker-token-" + "w" * 48
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST":
            return httpx.Response(201, json=workflow_payload())
        return httpx.Response(200, json={"items": [], "limit": 50, "offset": 0})

    policy = DurableWorkflowPolicy(
        policy_id="local-ops",
        version=1,
        default_decision=DurablePolicyDecision.DENY,
        rules=[
            DurablePolicyRule(
                handler_id="payment.refund",
                decision=DurablePolicyDecision.REQUIRE_APPROVAL,
            )
        ],
    )

    async def run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(handler),
            operator_credential=operator_credential,
            worker_auth_token=worker_auth_token,
        ) as client:
            assert operator_credential not in repr(client)
            await client.create_workflow(
                name="legacy",
                steps=[DurableStepInput(name="identity", handler_id="json.identity")],
            )
            await client.create_workflow(
                name="protected",
                steps=[DurableStepInput(name="refund", handler_id="payment.refund")],
                policy=policy,
            )
            await client.list_workers()

    asyncio.run(run())
    assert seen[0].headers["authorization"] == f"Bearer {operator_credential}"
    assert "policy" not in json.loads(seen[0].content)
    assert seen[1].headers["authorization"] == f"Bearer {operator_credential}"
    protected_payload = json.loads(seen[1].content)
    assert protected_payload["policy"]["policy_id"] == "local-ops"
    assert "actor" not in protected_payload
    assert seen[2].headers["authorization"] == f"Bearer {worker_auth_token}"


def test_policy_submission_requires_operator_credential_not_worker_credential() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=workflow_payload())

    policy = DurableWorkflowPolicy(
        policy_id="local-ops",
        version=1,
        default_decision=DurablePolicyDecision.DENY,
    )

    async def run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(handler),
            worker_auth_token="worker-token-" + "w" * 48,
        ) as client:
            with pytest.raises(ValueError, match="operator_credential is required"):
                await client.create_workflow(
                    name="protected",
                    steps=[
                        DurableStepInput(name="refund", handler_id="payment.refund")
                    ],
                    policy=policy,
                )

    asyncio.run(run())
    assert requests == []


@pytest.mark.parametrize(
    "credential",
    [
        "",
        "agx_op_v1_" + "A" * 64,
        "agx_op_v1_" + "a" * 63,
        "Bearer agx_op_v1_" + "a" * 64,
    ],
)
def test_operator_credential_format_is_strict(credential: str) -> None:
    with pytest.raises(ValueError, match="versioned local operator token"):
        AsyncDurableClient(operator_credential=credential)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://coordinator.example:8080",
        "https://203.0.113.10",
        "http://[2001:db8::1]:8080",
    ],
)
def test_operator_credential_rejects_non_loopback_origins(base_url: str) -> None:
    with pytest.raises(ValueError, match="loopback coordinator"):
        AsyncDurableClient(base_url, operator_credential="agx_op_v1_" + "a" * 64)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://localhost:8080",
        "https://127.0.0.1:9443",
        "http://[::1]:8080",
    ],
)
def test_operator_credential_allows_loopback_origins(base_url: str) -> None:
    client = AsyncDurableClient(base_url, operator_credential="agx_op_v1_" + "a" * 64)
    asyncio.run(client.aclose())


def test_operator_request_rechecks_loopback_origin_before_sending_credential() -> None:
    requests: list[httpx.Request] = []
    policy = DurableWorkflowPolicy(
        policy_id="local-ops",
        version=1,
        default_decision=DurablePolicyDecision.DENY,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json=workflow_payload())

    async def run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(handler),
            operator_credential="agx_op_v1_" + "a" * 64,
        ) as client:
            client._client.base_url = httpx.URL("https://coordinator.example")
            with pytest.raises(ValueError, match="loopback coordinator"):
                await client.create_workflow(
                    name="protected",
                    steps=[
                        DurableStepInput(name="refund", handler_id="payment.refund")
                    ],
                    policy=policy,
                )

    asyncio.run(run())
    assert requests == []


def test_remote_unprotected_client_and_worker_auth_remain_supported() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST":
            return httpx.Response(201, json=workflow_payload())
        return httpx.Response(200, json={"items": [], "limit": 50, "offset": 0})

    async def run() -> None:
        async with AsyncDurableClient(
            "https://coordinator.example",
            worker_auth_token="worker-token-" + "w" * 48,
            transport=httpx.MockTransport(handler),
        ) as client:
            await client.create_workflow(
                name="legacy",
                steps=[DurableStepInput(name="identity", handler_id="json.identity")],
            )
            await client.list_workers()

    asyncio.run(run())
    assert seen[0].headers.get("authorization") is None
    assert seen[1].headers["authorization"] == "Bearer worker-token-" + "w" * 48


@pytest.mark.parametrize(
    "steps",
    [
        [{"id": STEP_ID, "depends_on": []}, {"id": SECOND_STEP_ID}],
        [{"depends_on": []}],
        [{"id": STEP_ID, "depends_on": None}],
        [{"id": STEP_ID, "depends_on": "invalid"}],
        [{"id": STEP_ID, "depends_on": ["not-a-uuid"]}],
        [{"id": STEP_ID, "depends_on": [STEP_ID]}],
        [{"id": STEP_ID, "depends_on": [SECOND_STEP_ID]}],
        [{"id": STEP_ID, "depends_on": []}, {"id": STEP_ID, "depends_on": []}],
        [
            {"id": STEP_ID, "depends_on": []},
            {"id": SECOND_STEP_ID, "depends_on": [STEP_ID, STEP_ID]},
        ],
        [
            {"id": STEP_ID, "depends_on": [SECOND_STEP_ID]},
            {"id": SECOND_STEP_ID, "depends_on": [STEP_ID]},
        ],
    ],
)
def test_workflow_input_rejects_invalid_graphs(steps: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        DurableWorkflowInput.model_validate_json(
            json.dumps(
                {
                    "name": "invalid",
                    "steps": [
                        {"name": "identity", "handler_id": "json.identity", **step}
                        for step in steps
                    ],
                }
            )
        )


def test_graph_reads_validate_uuid_paths_and_response_values() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "workflow_id": WORKFLOW_ID,
                "nodes": [
                    {
                        "step_id": STEP_ID,
                        "name": "secret",
                        "ordinal": "0",
                        "depends_on": [],
                    }
                ],
            },
        )

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ValueError, match="lowercase hyphenated UUIDs"):
                await client.get_workflow_graph(WORKFLOW_ID.upper())
            with pytest.raises(CoordinatorProtocolError) as captured:
                await client.get_workflow_graph(WORKFLOW_ID)
            assert "secret" not in str(captured.value)

    asyncio.run(run())
    assert len(seen) == 1


def test_response_models_are_strict_for_enums_but_allow_additive_fields() -> None:
    workflow = DurableWorkflow.model_validate_json(json.dumps(workflow_payload()))

    assert workflow.status is WorkflowStatus.PENDING
    assert workflow.id == UUID(WORKFLOW_ID)
    assert workflow.created_at == datetime(2026, 10, 23, 12, 0, tzinfo=UTC)
    assert not hasattr(workflow, "future_additive_field")

    invalid = workflow_payload(status="FUTURE_STATUS")
    with pytest.raises(ValidationError):
        DurableWorkflow.model_validate_json(json.dumps(invalid))


def test_retry_policy_and_step_input_match_rust_wire_contract() -> None:
    policy = DurableRetryPolicy.model_validate_json(
        json.dumps(
            {
                "max_attempts": 3,
                "initial_delay_ms": 1000,
                "max_delay_ms": 60000,
                "backoff_multiplier_milli": 2000,
                "jitter_percent": 0,
                "retryable_error_categories": [],
                "handler_safety": "PURE",
            }
        )
    )
    step = DurableStepInput(name="identity", handler_id="json.identity", input={"x": 1})

    assert policy.handler_safety.value == "PURE"
    assert step.model_dump(mode="json", exclude_none=True) == {
        "name": "identity",
        "handler_id": "json.identity",
        "input": {"x": 1},
        "retry_policy": {
            "max_attempts": 3,
            "initial_delay_ms": 1000,
            "max_delay_ms": 60000,
            "backoff_multiplier_milli": 2000,
            "jitter_percent": 0,
            "retryable_error_categories": [],
            "handler_safety": "NON_REPEATABLE",
        },
    }
    with pytest.raises(ValidationError):
        DurableRetryPolicy.model_validate(
            {
                "max_attempts": 11,
                "initial_delay_ms": 1000,
                "max_delay_ms": 60000,
                "backoff_multiplier_milli": 2000,
                "jitter_percent": 0,
                "retryable_error_categories": [],
            }
        )


def test_result_model_distinguishes_absent_output_from_json_null() -> None:
    absent = DurableStepResult.model_validate_json(
        json.dumps({"step_id": STEP_ID, "status": "PENDING", "has_output": False})
    )
    present_null = DurableStepResult.model_validate_json(
        json.dumps(
            {
                "step_id": STEP_ID,
                "status": "COMPLETED",
                "has_output": True,
                "output": None,
            }
        )
    )
    absent_null = DurableStepResult.model_validate_json(
        json.dumps(
            {
                "step_id": STEP_ID,
                "status": "CANCELLED",
                "has_output": False,
                "output": None,
            }
        )
    )

    assert absent.has_output is False
    assert present_null.has_output is True
    assert present_null.output is None
    assert absent_null.has_output is False
    assert absent_null.output is None

    with pytest.raises(ValidationError):
        DurableStepResult.model_validate_json(
            json.dumps({"step_id": STEP_ID, "status": "COMPLETED", "has_output": True})
        )
    with pytest.raises(ValidationError):
        DurableStepResult.model_validate_json(
            json.dumps(
                {
                    "step_id": STEP_ID,
                    "status": "CANCELLED",
                    "has_output": False,
                    "output": {"stale": True},
                }
            )
        )


def test_client_offset_limit_matches_coordinator() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[])

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            await client.list_steps(WORKFLOW_ID, offset=1_000_000)
            with pytest.raises(
                ValueError, match="offset must be between 0 and 1000000"
            ):
                await client.list_steps(WORKFLOW_ID, offset=1_000_001)
            with pytest.raises(
                ValueError, match="offset must be between 0 and 1000000"
            ):
                await client.list_results(WORKFLOW_ID, offset=1_000_001)

    asyncio.run(run())
    assert len(requests) == 1


def test_observability_inspection_uses_strict_typed_responses() -> None:
    requests: list[httpx.Request] = []
    trace_id = UUID(WORKFLOW_ID).hex

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/timeline"):
            return httpx.Response(
                200,
                json={
                    "workflow_id": WORKFLOW_ID,
                    "trace_id": trace_id,
                    "entries": [],
                    "limit": 25,
                    "offset": 0,
                    "diagnostic_status": "unavailable",
                    "diagnostic_reason_codes": ["no_diagnostic_spans_available"],
                    "diagnostic_known_limitations": [
                        "otel_exporter_health_not_persisted"
                    ],
                },
            )
        if request.url.path.endswith("/trace"):
            return httpx.Response(
                200,
                json={
                    "workflow_id": WORKFLOW_ID,
                    "trace_id": trace_id,
                    "spans": [],
                    "limit": 25,
                    "offset": 0,
                    "status": "unavailable",
                    "reason_codes": ["no_diagnostic_spans_available"],
                    "known_limitations": ["distributed_recording_not_linked"],
                },
            )
        if request.url.path.endswith("/metrics"):
            return httpx.Response(
                200,
                json={
                    "workflow_id": WORKFLOW_ID,
                    "aggregation_scope": "one_workflow",
                    "definitions": "Per-workflow observed evidence only.",
                    "metrics": {
                        "workflow_status": "COMPLETED",
                        "attempt_count": 1,
                        "scheduled_retry_count": 0,
                        "mean_attempt_duration_ms": 4.0,
                        "tool_count": 0,
                        "model_count": 0,
                        "retrieval_count": 0,
                        "mean_tool_duration_ms": None,
                        "mean_model_duration_ms": None,
                        "mean_retrieval_duration_ms": None,
                        "retrieval_failure_count": 0,
                        "evaluation_failure_count": 0,
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "workflow_id": WORKFLOW_ID,
                "status": "COMPLETED",
                "reason_code": "workflow_completed",
                "message": "The persisted workflow completed.",
                "evidence_status": "sufficient",
                "evidence_ids": [],
            },
        )

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            timeline = await client.get_workflow_timeline(WORKFLOW_ID, limit=25)
            trace = await client.get_workflow_trace(WORKFLOW_ID, limit=25)
            metrics = await client.get_workflow_metrics(WORKFLOW_ID)
            explanation = await client.explain_workflow(WORKFLOW_ID)
            assert timeline.trace_id == trace_id
            assert timeline.diagnostic_status == "unavailable"
            assert timeline.diagnostic_reason_codes == ["no_diagnostic_spans_available"]
            assert trace.status == "unavailable"
            assert trace.known_limitations == ["distributed_recording_not_linked"]
            assert metrics.metrics.attempt_count == 1
            assert explanation.evidence_status == "sufficient"

    asyncio.run(run())
    assert [request.url.path.rsplit("/", maxsplit=1)[-1] for request in requests] == [
        "timeline",
        "trace",
        "metrics",
        "explain",
    ]


def test_client_import_is_optional_and_reports_install_hint_without_httpx() -> None:
    script = """
import sys
from importlib.abc import MetaPathFinder

class BlockHttpx(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'httpx' or fullname.startswith('httpx.'):
            raise ModuleNotFoundError('httpx intentionally unavailable')

sys.meta_path.insert(0, BlockHttpx())
import agentrix
from agentrix.durable.models import DurableWorkflow
try:
    from agentrix.durable import AsyncDurableClient
except Exception as error:
    from agentrix.durable.errors import DurableDependencyError
    assert isinstance(error, DurableDependencyError)
    assert 'agentrix[durable]' in str(error)
else:
    raise AssertionError('client import unexpectedly succeeded without httpx')
"""
    source_root = Path(__file__).parents[1] / "packages" / "python-sdk" / "src"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(source_root)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )

    assert completed.returncode == 0, completed.stderr


def test_invalid_uuid_and_pagination_inputs_are_rejected_locally() -> None:
    async def run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=workflow_payload())
            )
        ) as client:
            with pytest.raises(ValueError, match="lowercase hyphenated UUIDs"):
                await client.get_workflow(WORKFLOW_ID.upper())
            with pytest.raises(ValueError, match="limit must be between"):
                await client.list_steps(WORKFLOW_ID, limit=101)

    asyncio.run(run())


def test_client_rejects_credentials_and_non_origin_urls() -> None:
    for url in (
        "http://user:password@example.test",
        "http://127.0.0.1:8080/prefix",
        "file:///tmp/coordinator",
    ):
        with pytest.raises(ValueError, match=r"HTTP\(S\) origin"):
            AsyncDurableClient(url)

    with pytest.raises(ValueError, match="request timeouts must be positive"):
        AsyncDurableClient(total_timeout=float("inf"))


def test_client_posts_typed_workflow_without_automatic_mutation_retry() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json=workflow_payload())

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            result = await client.create_workflow(
                name="integration",
                steps=[
                    DurableStepInput(
                        name="identity", handler_id="json.identity", input={"x": 1}
                    )
                ],
            )

        assert result.id == UUID(WORKFLOW_ID)
        assert len(seen) == 1
        assert seen[0].method == "POST"
        assert seen[0].url.path == "/v1/workflows"
        body = json.loads(seen[0].content)
        assert body["name"] == "integration"
        assert body["steps"][0]["handler_id"] == "json.identity"
        assert "depends_on" not in body["steps"][0]

    asyncio.run(run())


def test_workflow_input_preserves_all_json_types_including_null() -> None:
    submitted: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        submitted.append(json.loads(request.content)["input"])
        return httpx.Response(201, json=workflow_payload())

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            await client.create_workflow(
                name="scalar-input",
                input=42,
                steps=[DurableStepInput(name="identity", handler_id="json.identity")],
            )
            await client.create_workflow(
                name="null-input",
                input=None,
                steps=[DurableStepInput(name="identity", handler_id="json.identity")],
            )

    asyncio.run(run())
    assert submitted == [42, None]


def test_ambiguous_create_timeout_is_explicit_and_never_retried() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("body must not leak")

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(AmbiguousWorkflowSubmissionError) as captured:
                await client.create_workflow(
                    name="integration",
                    steps=[
                        DurableStepInput(name="identity", handler_id="json.identity")
                    ],
                )
        assert "body must not leak" not in str(captured.value)

    asyncio.run(run())
    assert calls == 1


def test_cancelled_create_reports_ambiguity_and_remains_cancelled() -> None:
    class AcceptedThenBlockedTransport(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self.accepted = asyncio.Event()

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            assert request.method == "POST"
            self.accepted.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    async def run() -> None:
        transport = AcceptedThenBlockedTransport()
        async with AsyncDurableClient(transport=transport) as client:
            task = asyncio.create_task(
                client.create_workflow(
                    name="cancelled-submission",
                    steps=[
                        DurableStepInput(name="identity", handler_id="json.identity")
                    ],
                )
            )
            await asyncio.wait_for(transport.accepted.wait(), timeout=1)
            task.cancel()
            with pytest.raises(AmbiguousWorkflowSubmissionCancelledError) as captured:
                await task
            assert captured.value.submission_may_have_committed is True

    asyncio.run(run())


def test_pre_send_create_connection_error_is_not_reported_as_ambiguous() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret host detail")

    async def run() -> None:
        from agentrix.durable.errors import CoordinatorUnavailableError

        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(CoordinatorUnavailableError) as captured:
                await client.create_workflow(
                    name="unreachable",
                    steps=[
                        DurableStepInput(name="identity", handler_id="json.identity")
                    ],
                )
        assert "secret host detail" not in str(captured.value)

    asyncio.run(run())


def test_api_errors_are_structured_and_do_not_echo_response_messages() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409,
            json={
                "error": {
                    "code": "version_conflict",
                    "message": "secret-bearing detail",
                }
            },
        )

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(CoordinatorApiError) as captured:
                await client.get_workflow(WORKFLOW_ID)
        assert captured.value.status_code == 409
        assert captured.value.code == "version_conflict"
        assert "secret-bearing detail" not in str(captured.value)

    asyncio.run(run())


def test_malformed_error_body_stays_a_sanitized_api_error() -> None:
    async def run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(500, content=b"\xffsecret")
            )
        ) as client:
            with pytest.raises(CoordinatorApiError) as captured:
                await client.get_workflow(WORKFLOW_ID)
        assert captured.value.status_code == 500
        assert captured.value.code == "http_error"
        assert "secret" not in str(captured.value)

    asyncio.run(run())


def test_malformed_success_response_raises_protocol_error_without_body_echo() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"credential":"do-not-print"}')

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(CoordinatorProtocolError) as captured:
                await client.get_workflow(WORKFLOW_ID)
        assert "do-not-print" not in str(captured.value)

    asyncio.run(run())


def test_oversized_success_response_is_rejected_before_model_parsing() -> None:
    async def run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, content=b" " * 1025)
            ),
            max_response_bytes=1024,
        ) as client:
            with pytest.raises(CoordinatorProtocolError):
                await client.get_workflow(WORKFLOW_ID)

    asyncio.run(run())


def test_coordinator_connection_error_is_structured() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("secret host detail")

    async def run() -> None:
        from agentrix.durable.errors import CoordinatorUnavailableError

        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(CoordinatorUnavailableError) as captured:
                await client.get_workflow(WORKFLOW_ID)
        assert "secret host detail" not in str(captured.value)

    asyncio.run(run())


def test_wait_helper_returns_attention_and_raises_typed_client_timeout() -> None:
    payloads = [workflow_payload(), workflow_payload(status="NEEDS_ATTENTION")]
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        payload = payloads[min(calls, len(payloads) - 1)]
        calls += 1
        return httpx.Response(200, json=payload)

    async def run() -> None:
        async with AsyncDurableClient(transport=httpx.MockTransport(handler)) as client:
            workflow = await client.wait_for_workflow(
                WORKFLOW_ID,
                timeout=1,
                poll_interval=0.05,
            )
        assert workflow.status is WorkflowStatus.NEEDS_ATTENTION

    asyncio.run(run())

    def pending_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=workflow_payload())

    async def timeout_run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(pending_handler)
        ) as client:
            with pytest.raises(WorkflowWaitTimeoutError) as captured:
                await client.wait_for_workflow(
                    WORKFLOW_ID,
                    timeout=0.01,
                    poll_interval=0.05,
                )
        assert captured.value.last_workflow.status is WorkflowStatus.PENDING

    asyncio.run(timeout_run())

    async def invalid_timeout_run() -> None:
        async with AsyncDurableClient(
            transport=httpx.MockTransport(pending_handler)
        ) as client:
            with pytest.raises(ValueError, match="timeout must be positive"):
                await client.wait_for_workflow(WORKFLOW_ID, timeout=float("nan"))
            with pytest.raises(ValueError, match="poll_interval must be between"):
                await client.wait_for_workflow(
                    WORKFLOW_ID, timeout=1, poll_interval=float("inf")
                )

    asyncio.run(invalid_timeout_run())


def test_wait_helper_bounds_initial_request_by_overall_deadline() -> None:
    class DelayedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, _request: httpx.Request) -> httpx.Response:
            await asyncio.Event().wait()
            return httpx.Response(200, json=workflow_payload(status="COMPLETED"))

        async def aclose(self) -> None:
            return None

    async def run() -> None:
        async with AsyncDurableClient(
            total_timeout=1,
            transport=DelayedTransport(),
        ) as client:
            with pytest.raises(WorkflowWaitTimeoutError) as captured:
                await client.wait_for_workflow(WORKFLOW_ID, timeout=0.005)
        assert captured.value.last_workflow is None

    asyncio.run(run())
