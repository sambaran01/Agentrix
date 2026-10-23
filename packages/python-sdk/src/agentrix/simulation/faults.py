"""Run-local deterministic scheduling for scenario-declared tool faults."""

from collections.abc import Sequence
from enum import StrEnum

from agentrix.scenarios.models import Fault


class FaultBehavior(StrEnum):
    TIMEOUT_BEFORE_EXECUTION = "timeout_before_execution"
    TIMEOUT_AFTER_COMMIT = "timeout_after_commit"
    ERROR_RESPONSE = "error_response"


class FaultSchedule:
    """Match one fault to a tool's 1-based handler-attempt occurrence."""

    def __init__(self, faults: Sequence[Fault]) -> None:
        self._rules: dict[tuple[str, int], FaultBehavior] = {}
        for index, fault in enumerate(faults):
            target = (fault.tool, fault.occurrence)
            behavior = FaultBehavior(fault.behavior)
            previous = self._rules.get(target)
            if previous is not None and previous != behavior:
                raise ValueError(
                    "conflicting fault rules at "
                    f"simulation.faults targeting {fault.tool!r} "
                    f"occurrence {fault.occurrence} (entry {index})"
                )
            self._rules[target] = behavior
        self._attempts: dict[str, int] = {}

    def begin_attempt(self, tool_name: str) -> FaultBehavior | None:
        occurrence = self._attempts.get(tool_name, 0) + 1
        self._attempts[tool_name] = occurrence
        return self._rules.get((tool_name, occurrence))
