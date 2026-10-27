from __future__ import annotations

import pytest
from pydantic import ValidationError

from agentrix.scenarios.models import Fault, Scenario
from agentrix.simulation.faults import FaultBehavior, FaultSchedule


def _scenario(
    *, faults: list[dict[str, object]], limits: dict[str, object]
) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "managed-call-test",
            "agent": "agent",
            "input": {},
            "simulation": {"initial_state": {}, "faults": faults},
            "assertions": [{"type": "final_state", "path": ["ok"], "equals": True}],
            "limits": limits,
        }
    )


def test_legacy_tool_fault_and_tool_limit_contract_remain_valid() -> None:
    scenario = _scenario(
        faults=[
            {
                "tool": "refund_order",
                "occurrence": 1,
                "behavior": "timeout_after_commit",
            }
        ],
        limits={"max_tool_calls": 3},
    )

    assert scenario.simulation.faults[0].target_type == "tool"
    assert scenario.simulation.faults[0].identifier == "refund_order"
    assert scenario.limits.max_model_calls is None


def test_model_and_retrieval_fault_targets_validate_their_own_behaviors() -> None:
    scenario = _scenario(
        faults=[
            {
                "target_type": "model",
                "target": "offline",
                "occurrence": 1,
                "behavior": "provider_timeout",
            },
            {
                "target_type": "retriever",
                "target": "policies",
                "occurrence": 2,
                "behavior": "empty_results",
            },
        ],
        limits={"max_model_calls": 2, "max_retrieval_calls": 4},
    )

    assert scenario.simulation.faults[0].identifier == "offline"
    assert scenario.limits.max_model_calls == 2
    assert scenario.limits.max_retrieval_calls == 4


@pytest.mark.parametrize(
    ("target_type", "target", "behavior"),
    [
        ("model", "offline", "provider_unavailable"),
        ("model", "offline", "partial_provider_response"),
        ("model", "offline", "retry_exhaustion"),
        ("model", "offline", "context_overflow"),
        ("tool", "send_message", "invalid_tool_call"),
        ("tool", "send_message", "invalid_tool_arguments"),
    ],
)
def test_new_fault_behaviors_validate_only_for_their_boundary(
    target_type: str, target: str, behavior: str
) -> None:
    fault = Fault(
        target_type=target_type,
        target=target,
        occurrence=1,
        behavior=behavior,
    )

    assert fault.behavior == behavior
    assert FaultSchedule([fault]).begin_attempt(target, target_type=target_type) is (
        FaultBehavior(behavior)
    )


@pytest.mark.parametrize(
    ("target_type", "target", "behavior"),
    [
        ("retriever", "policies", "provider_unavailable"),
        ("model", "offline", "invalid_tool_arguments"),
        ("tool", "send_message", "context_overflow"),
    ],
)
def test_new_fault_behaviors_reject_wrong_boundary(
    target_type: str, target: str, behavior: str
) -> None:
    with pytest.raises(ValidationError):
        Fault(
            target_type=target_type,
            target=target,
            occurrence=1,
            behavior=behavior,
        )


def test_fault_rejects_behavior_for_wrong_boundary_kind() -> None:
    with pytest.raises(ValidationError):
        Fault(
            target_type="model",
            target="offline",
            occurrence=1,
            behavior="timeout_after_commit",
        )


def test_model_fault_conflicts_are_rejected_by_scenario_contract() -> None:
    with pytest.raises(ValidationError, match="conflicting fault rules"):
        _scenario(
            faults=[
                {
                    "target_type": "model",
                    "target": "offline",
                    "occurrence": 1,
                    "behavior": "provider_timeout",
                },
                {
                    "target_type": "model",
                    "target": "offline",
                    "occurrence": 1,
                    "behavior": "rate_limit",
                },
            ],
            limits={},
        )


def test_fault_schedule_counts_each_boundary_independently() -> None:
    schedule = FaultSchedule(
        [
            Fault(
                target_type="model",
                target="shared-name",
                occurrence=1,
                behavior="provider_timeout",
            ),
            Fault(
                target_type="retriever",
                target="shared-name",
                occurrence=1,
                behavior="retrieval_timeout",
            ),
        ]
    )

    assert (
        schedule.begin_attempt("shared-name", target_type="model")
        is FaultBehavior.PROVIDER_TIMEOUT
    )
    assert (
        schedule.begin_attempt("shared-name", target_type="retriever")
        is FaultBehavior.RETRIEVAL_TIMEOUT
    )
    assert schedule.begin_attempt("shared-name", target_type="model") is None


def test_call_limits_must_be_positive_integers() -> None:
    with pytest.raises(ValidationError):
        _scenario(faults=[], limits={"max_model_calls": 0})
    with pytest.raises(ValidationError):
        _scenario(faults=[], limits={"max_retrieval_calls": -1})
