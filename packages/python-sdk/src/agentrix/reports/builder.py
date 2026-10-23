"""Build privacy-conscious report snapshots from typed execution results."""

from agentrix.evaluation.models import AssertionResult
from agentrix.reports.models import ReportExecutionLimits, RunReport
from agentrix.reports.redaction import (
    REDACTED,
    is_sensitive_name,
    redact_object,
    redact_value,
)
from agentrix.runner.models import ExecutionResult
from agentrix.scenarios.models import Scenario


def build_run_report(result: ExecutionResult, scenario: Scenario) -> RunReport:
    assertions = tuple(_redact_assertion(assertion) for assertion in result.assertions)
    uses_managed_evidence = (
        scenario.limits.max_model_calls is not None
        or scenario.limits.max_retrieval_calls is not None
        or any(result.managed_call_counts.values())
        or bool(result.retrieved_document_ids)
        or any(
            assertion.assertion_type in ("final_output", "citations_supported")
            for assertion in result.assertions
        )
    )
    events = tuple(
        event.model_copy(
            update={
                "metadata": redact_object(event.metadata),
                "idempotency_key": (
                    REDACTED if event.idempotency_key is not None else None
                ),
            }
        )
        for event in result.events
    )
    effects = tuple(
        effect.model_copy(
            update={
                "metadata": redact_object(effect.metadata),
                "idempotency_key": (
                    REDACTED if effect.idempotency_key is not None else None
                ),
            }
        )
        for effect in result.effects
    )
    return RunReport(
        report_schema_version=2 if uses_managed_evidence else 1,
        run_id=result.run_id,
        scenario_id=result.scenario_id,
        scenario_schema_version=scenario.schema_version,
        agent_name=result.agent_name,
        status=result.status,
        invocation_outcome=result.invocation_outcome,
        started_at=result.started_at,
        ended_at=result.ended_at,
        duration_seconds=result.elapsed_seconds,
        agent_output=(None if result.output is None else redact_object(result.output)),
        final_state=redact_object(result.simulation_state),
        events=events,
        effects=effects,
        assertions=assertions,
        managed_call_counts=(
            result.managed_call_counts if uses_managed_evidence else None
        ),
        retrieved_document_ids=(
            result.retrieved_document_ids if uses_managed_evidence else None
        ),
        execution_limits=ReportExecutionLimits(
            max_tool_calls=scenario.limits.max_tool_calls,
            max_model_calls=(
                scenario.limits.max_model_calls if uses_managed_evidence else None
            ),
            max_retrieval_calls=(
                scenario.limits.max_retrieval_calls if uses_managed_evidence else None
            ),
            timeout_seconds=scenario.limits.timeout_seconds,
        ),
        error=result.error,
    )


def _redact_assertion(assertion: AssertionResult) -> AssertionResult:
    path = assertion.path
    sensitive_path = path is not None and any(
        is_sensitive_name(segment) for segment in path
    )
    sensitive_message = is_sensitive_name(assertion.message)
    updates: dict[str, object] = {
        "expected": redact_value(assertion.expected, sensitive=sensitive_path),
        "observed": redact_value(assertion.observed, sensitive=sensitive_path),
        "message": "Assertion details redacted."
        if sensitive_message or sensitive_path
        else assertion.message,
    }
    if path is not None and sensitive_path:
        updates["path"] = tuple(
            "[REDACTED]" if is_sensitive_name(segment) else segment for segment in path
        )
        updates["evidence_document_ids"] = None
    return assertion.model_copy(update=updates)
