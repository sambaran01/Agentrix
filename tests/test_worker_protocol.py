from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from agentrix.worker.protocol import (
    MAX_REMOTE_RESULT_BYTES,
    PythonRuntime,
    TaskAssignment,
    TaskClaimRequest,
    TaskClaimResponse,
    TaskResultSubmission,
    WorkerCapabilities,
    WorkerFeature,
    WorkerHeartbeatRequest,
    WorkerRegisterRequest,
    WorkerRegistrationResponse,
)


def _registration_response() -> dict[str, object]:
    return {
        "protocol_version": "worker-protocol/v1",
        "worker_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a4",
        "instance_id": "c54b65be-66db-49c5-8a09-6112b046b2e0",
        "registration_generation": 2,
        "heartbeat_interval_ms": 5_000,
        "lease_duration_ms": 30_000,
        "server_time": "2026-10-24T10:00:00Z",
        "lease_expires_at": "2026-10-24T10:00:30Z",
        "status": "REGISTERED",
    }


def test_python_registration_matches_worker_protocol_v1_json() -> None:
    request = WorkerRegisterRequest(
        worker_id=UUID("c0e5f34f-444f-4e85-b2b9-d31a433a19a4"),
        instance_id=UUID("c54b65be-66db-49c5-8a09-6112b046b2e0"),
        runtime_version="0.1.0",
        capabilities=WorkerCapabilities(
            runtime=PythonRuntime.PYTHON,
            handler_ids=["python.agent.echo"],
            protocol_features=[
                WorkerFeature.REGISTRATION_V1,
                WorkerFeature.HEARTBEATS_V1,
                WorkerFeature.GRACEFUL_STOP_V1,
                WorkerFeature.TASK_EXECUTION_V1,
                WorkerFeature.PYTHON_EXECUTION_V1,
            ],
            max_concurrency=2,
        ),
        metadata={"environment": "test"},
    )

    assert request.model_dump(mode="json", exclude_none=True) == {
        "protocol_version": "worker-protocol/v1",
        "worker_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a4",
        "instance_id": "c54b65be-66db-49c5-8a09-6112b046b2e0",
        "runtime_version": "0.1.0",
        "capabilities": {
            "runtime": "python",
            "handler_ids": ["python.agent.echo"],
            "protocol_features": [
                "registration_v1",
                "heartbeats_v1",
                "graceful_stop_v1",
                "task_execution_v1",
                "python_execution_v1",
            ],
            "max_concurrency": 2,
        },
        "metadata": {"environment": "test"},
    }


def test_worker_response_types_validate_uuid_and_timezone() -> None:
    response = WorkerRegistrationResponse.model_validate(_registration_response())
    assert response.registration_generation == 2
    assert response.server_time == datetime(2026, 10, 24, 10, tzinfo=UTC)

    with pytest.raises(ValidationError):
        WorkerRegistrationResponse.model_validate(
            {**_registration_response(), "worker_id": "not-a-uuid"}
        )
    with pytest.raises(ValidationError):
        WorkerRegistrationResponse.model_validate(
            {**_registration_response(), "server_time": "2026-10-24T10:00:00"}
        )


def test_task_assignment_preserves_missing_input_versus_json_null() -> None:
    base = {
        "protocol_version": "worker-protocol/v1",
        "worker_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a4",
        "registration_generation": 2,
        "workflow_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a5",
        "step_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a6",
        "attempt_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a7",
        "attempt_number": 1,
        "handler_id": "python.agent.echo",
        "operation_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a8",
        "fencing_token": 1,
        "lease_expires_at": "2026-10-24T10:00:30Z",
        "lease_heartbeat_interval_ms": 1000,
        "execution_deadline_at": "2026-10-24T10:01:00Z",
        "execution_timeout_ms": 30_000,
        "retry_policy": {
            "max_attempts": 3,
            "initial_delay_ms": 1000,
            "max_delay_ms": 60_000,
            "backoff_multiplier_milli": 2000,
            "jitter_percent": 0,
            "retryable_error_categories": [],
            "handler_safety": "PURE",
        },
    }
    missing = TaskAssignment.model_validate(base)
    legacy_assignment = TaskAssignment.model_validate(
        {
            key: value
            for key, value in base.items()
            if key != "lease_heartbeat_interval_ms"
        }
    )
    explicit_null = TaskAssignment.model_validate({**base, "input": None})
    traced = TaskAssignment.model_validate(
        {
            **base,
            "trace_id": "c0e5f34f444f4e85b2b9d31a433a19a5",
            "traceparent": "00-c0e5f34f444f4e85b2b9d31a433a19a5-c0e5f34f444f4e85-01",
        }
    )

    assert not missing.has_input
    assert legacy_assignment.lease_heartbeat_interval_ms == 1000
    assert explicit_null.has_input
    assert explicit_null.input is None
    assert traced.effective_trace_id == "c0e5f34f444f4e85b2b9d31a433a19a5"
    assert traced.effective_attempt_span_id == "c0e5f34f444f4e85"
    with pytest.raises(ValidationError):
        TaskAssignment.model_validate(
            {
                **base,
                "trace_id": "c0e5f34f444f4e85b2b9d31a433a19a5",
                "traceparent": (
                    "00-00000000000000000000000000000000-c0e5f34f444f4e85-01"
                ),
            }
        )


def test_protocol_models_reject_invalid_versions_features_and_bounds() -> None:
    with pytest.raises(ValidationError):
        TaskClaimRequest.model_validate(
            {
                "protocol_version": "worker-protocol/v2",
                "registration_generation": 1,
                "max_tasks": 1,
            }
        )
    with pytest.raises(ValidationError):
        WorkerCapabilities.model_validate(
            {
                "runtime": "python",
                "handler_ids": ["python.agent.echo"],
                "protocol_features": ["future_admin"],
                "max_concurrency": 1,
            }
        )
    with pytest.raises(ValidationError):
        WorkerHeartbeatRequest.model_validate(
            {
                "protocol_version": "worker-protocol/v1",
                "instance_id": "c54b65be-66db-49c5-8a09-6112b046b2e0",
                "registration_generation": True,
                "sequence": 1,
                "status": "ACTIVE",
            }
        )
    with pytest.raises(ValidationError):
        TaskResultSubmission.model_validate(
            {
                "protocol_version": "worker-protocol/v1",
                "registration_generation": 1,
                "attempt_id": "c0e5f34f-444f-4e85-b2b9-d31a433a19a7",
                "fencing_token": 1,
                "outcome": {"outcome": "succeeded"},
            }
        )
    assert MAX_REMOTE_RESULT_BYTES == 1_048_576


def test_claim_response_is_a_discriminated_union() -> None:
    response = TaskClaimResponse.model_validate(
        {"status": "no_work_available", "retry_after_ms": 250}
    )
    assert response.status == "no_work_available"
    with pytest.raises(ValidationError):
        TaskClaimResponse.model_validate(
            {"status": "assigned", "task": {"handler_id": "python.agent.echo"}}
        )
