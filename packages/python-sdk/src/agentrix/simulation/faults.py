"""Run-local deterministic scheduling for scenario-declared tool faults."""

from collections.abc import Sequence
from enum import StrEnum

from agentrix.scenarios.models import Fault


class FaultBehavior(StrEnum):
    TIMEOUT_BEFORE_EXECUTION = "timeout_before_execution"
    TIMEOUT_AFTER_COMMIT = "timeout_after_commit"
    ERROR_RESPONSE = "error_response"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_ERROR = "provider_error"
    RATE_LIMIT = "rate_limit"
    MALFORMED_OUTPUT = "malformed_output"
    EMPTY_RESPONSE = "empty_response"
    RETRIEVAL_TIMEOUT = "retrieval_timeout"
    EMPTY_RESULTS = "empty_results"
    PARTIAL_RESULTS = "partial_results"
    STALE_DOCUMENT = "stale_document"
    MALFORMED_RESPONSE = "malformed_response"
    BACKEND_ERROR = "backend_error"


class FaultSchedule:
    """Match one fault to a tool's 1-based handler-attempt occurrence."""

    def __init__(self, faults: Sequence[Fault]) -> None:
        self._rules: dict[tuple[str, str, int], FaultBehavior] = {}
        for index, fault in enumerate(faults):
            target = (fault.target_type, fault.identifier, fault.occurrence)
            behavior = FaultBehavior(fault.behavior)
            previous = self._rules.get(target)
            if previous is not None and previous != behavior:
                raise ValueError(
                    "conflicting fault rules at "
                    f"simulation.faults targeting {fault.target_type} "
                    f"{fault.identifier!r} "
                    f"occurrence {fault.occurrence} (entry {index})"
                )
            self._rules[target] = behavior
        self._attempts: dict[tuple[str, str], int] = {}

    def begin_attempt(
        self, name: str, *, target_type: str = "tool"
    ) -> FaultBehavior | None:
        counter = (target_type, name)
        occurrence = self._attempts.get(counter, 0) + 1
        self._attempts[counter] = occurrence
        return self._rules.get((target_type, name, occurrence))
