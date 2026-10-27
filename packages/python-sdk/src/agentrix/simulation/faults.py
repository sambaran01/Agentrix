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
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PARTIAL_PROVIDER_RESPONSE = "partial_provider_response"
    RETRY_EXHAUSTION = "retry_exhaustion"
    CONTEXT_OVERFLOW = "context_overflow"
    RATE_LIMIT = "rate_limit"
    MALFORMED_OUTPUT = "malformed_output"
    EMPTY_RESPONSE = "empty_response"
    INVALID_TOOL_CALL = "invalid_tool_call"
    INVALID_TOOL_ARGUMENTS = "invalid_tool_arguments"
    RETRIEVAL_TIMEOUT = "retrieval_timeout"
    EMPTY_RESULTS = "empty_results"
    PARTIAL_RESULTS = "partial_results"
    STALE_DOCUMENT = "stale_document"
    MALFORMED_RESPONSE = "malformed_response"
    BACKEND_ERROR = "backend_error"
    CONNECTION_FAILURE = "connection_failure"
    INCREASED_LATENCY = "increased_latency"
    DUPLICATE_DOCUMENTS = "duplicate_documents"
    IRRELEVANT_DOCUMENT_INJECTION = "irrelevant_document_injection"
    CONTRADICTORY_DOCUMENT_INJECTION = "contradictory_document_injection"
    SCORE_PERTURBATION = "score_perturbation"
    RESULT_REORDERING = "result_reordering"
    METADATA_OMISSION = "metadata_omission"
    MISSING_CITATION_IDENTIFIERS = "missing_citation_identifiers"
    TRUNCATED_DOCUMENT_CONTENT = "truncated_document_content"
    EMBEDDING_DIMENSION_MISMATCH = "embedding_dimension_mismatch"


class FaultSchedule:
    """Match one fault to a tool's 1-based handler-attempt occurrence."""

    def __init__(self, faults: Sequence[Fault]) -> None:
        self._rules: dict[tuple[str, str, int], Fault] = {}
        for index, fault in enumerate(faults):
            target = (fault.target_type, fault.identifier, fault.occurrence)
            previous = self._rules.get(target)
            if previous is not None and previous != fault:
                raise ValueError(
                    "conflicting fault rules at "
                    f"simulation.faults targeting {fault.target_type} "
                    f"{fault.identifier!r} "
                    f"occurrence {fault.occurrence} (entry {index})"
                )
            self._rules[target] = fault
        self._attempts: dict[tuple[str, str], int] = {}

    def begin_attempt(
        self, name: str, *, target_type: str = "tool"
    ) -> FaultBehavior | None:
        fault = self.begin_attempt_details(name, target_type=target_type)
        return None if fault is None else FaultBehavior(fault.behavior)

    def begin_attempt_details(
        self, name: str, *, target_type: str = "tool"
    ) -> Fault | None:
        """Return the configured fault and advance its run-local occurrence."""
        counter = (target_type, name)
        occurrence = self._attempts.get(counter, 0) + 1
        self._attempts[counter] = occurrence
        return self._rules.get((target_type, name, occurrence))
