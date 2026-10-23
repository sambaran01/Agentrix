"""Evidence-aware regression orchestration over strict replay."""

from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from agentrix.adapters.context import AgentOutput
from agentrix.adapters.registry import AgentRegistry
from agentrix.artifacts import is_canonical_artifact_id
from agentrix.recording.canonical import CanonicalSizeLimitError
from agentrix.recording.errors import RecordingReadError
from agentrix.recording.models import Recording
from agentrix.recording.reader import read_recording
from agentrix.regression.comparison import (
    ComparisonLimitError,
    compare_json_values,
    contains_redacted_marker,
)
from agentrix.regression.errors import RegressionError
from agentrix.regression.models import (
    ComparisonStatus,
    EvidenceCategory,
    EvidenceComparison,
    EvidenceStatus,
    RegressionDiagnostic,
    RegressionDifference,
    RegressionResult,
)
from agentrix.replay.engine import ReplayRunner
from agentrix.replay.errors import ReplayUnavailableError
from agentrix.replay.models import ReplayOutcome, ReplayResult
from agentrix.reports import ReportReadError, read_run_report
from agentrix.scenarios.models import JsonObject

_DEFAULT_REQUIRED = frozenset(
    {EvidenceCategory.MANAGED_INTERACTIONS, EvidenceCategory.AGENT_OUTPUT}
)
_CATEGORY_ORDER = (
    EvidenceCategory.MANAGED_INTERACTIONS,
    EvidenceCategory.AGENT_OUTPUT,
    EvidenceCategory.ASSERTIONS,
    EvidenceCategory.FINAL_STATE,
)


class RegressionRunner:
    """Compare a source run with strict replay of its managed interactions."""

    def __init__(
        self,
        registry: AgentRegistry,
        recording_dir: str | Path = Path(".agentrix/recordings"),
        report_dir: str | Path = Path(".agentrix/runs"),
    ) -> None:
        self._recording_dir = Path(recording_dir)
        self._report_dir = Path(report_dir)
        self._replay_runner = ReplayRunner(registry, recording_dir)

    async def regress(
        self,
        recording_id: str,
        *,
        required_categories: Collection[EvidenceCategory] | None = None,
    ) -> RegressionResult:
        """Replay a recording and compare trustworthy, available evidence.

        Managed interactions are always required. Other categories default to
        requiring agent-output equivalence; assertions and state remain
        unavailable because replay cannot reevaluate them.
        """
        required = _required_categories(required_categories)
        started_at = datetime.now(UTC)
        regression_id = str(uuid4())
        if not is_canonical_artifact_id(recording_id):
            return self._read_error_result(
                recording_id=None,
                message="Invalid recording ID; expected a canonical UUID.",
                code="invalid_recording_id",
                required=required,
                regression_id=regression_id,
                started_at=started_at,
            )

        try:
            recording = read_recording(recording_id, self._recording_dir)
        except RecordingReadError as error:
            return self._read_error_result(
                recording_id=recording_id,
                message=str(error),
                code="recording_read_failed",
                required=required,
                regression_id=regression_id,
                started_at=started_at,
            )

        diagnostics: list[RegressionDiagnostic] = []
        differences: list[RegressionDifference] = []
        replay_result: ReplayResult | None = None
        replay_output: AgentOutput | None = None
        replay_failed = False
        try:
            replay_result, replay_output = await self._replay_runner._replay_recording(
                recording
            )
        except ReplayUnavailableError as error:
            diagnostics.append(
                RegressionDiagnostic(
                    code="replay_unavailable",
                    message=_safe_replay_unavailable_message(error),
                )
            )
        except Exception:
            replay_failed = True
            diagnostics.append(
                RegressionDiagnostic(
                    code="replay_error",
                    message="Strict replay could not be completed safely.",
                )
            )

        interaction_status = _interaction_status(replay_result)
        if replay_result is not None and replay_result.mismatch is not None:
            differences.append(
                RegressionDifference(
                    category=EvidenceCategory.MANAGED_INTERACTIONS,
                    code=replay_result.mismatch.code,
                    path=None,
                    message=replay_result.mismatch.message,
                )
            )
        elif replay_result is not None and replay_result.error is not None:
            diagnostics.append(
                RegressionDiagnostic(
                    code=replay_result.error.code,
                    message=replay_result.error.message,
                )
            )

        source_output, source_output_problem = self._read_source_output(recording)
        output_status = EvidenceStatus.UNAVAILABLE
        if source_output_problem is not None:
            diagnostics.append(source_output_problem)
        if (
            replay_result is not None
            and replay_result.outcome is ReplayOutcome.REPLAYED
        ):
            if source_output is not None and replay_output is not None:
                try:
                    source_redacted = contains_redacted_marker(source_output)
                    replay_redacted = contains_redacted_marker(replay_output)
                    if source_redacted or replay_redacted:
                        diagnostics.append(
                            RegressionDiagnostic(
                                code="redacted_output",
                                message=(
                                    "Agent output contains a redaction marker; exact "
                                    "output comparison is unavailable."
                                ),
                            )
                        )
                    else:
                        output_differences = compare_json_values(
                            source_output,
                            replay_output,
                            category=EvidenceCategory.AGENT_OUTPUT,
                        )
                        output_status = (
                            EvidenceStatus.DIFFERENT
                            if output_differences
                            else EvidenceStatus.MATCH
                        )
                        differences.extend(output_differences)
                except CanonicalSizeLimitError:
                    diagnostics.append(
                        RegressionDiagnostic(
                            code="output_comparison_unavailable",
                            message=(
                                "Agent output exceeds the regression comparison "
                                "size limit."
                            ),
                        )
                    )
                except ComparisonLimitError:
                    diagnostics.append(
                        RegressionDiagnostic(
                            code="output_comparison_unavailable",
                            message=(
                                "Agent output exceeds the regression comparison "
                                "depth, node, or difference limit."
                            ),
                        )
                    )
                except (ValueError, RecursionError):
                    diagnostics.append(
                        RegressionDiagnostic(
                            code="output_comparison_unavailable",
                            message=(
                                "Agent output is not available for strict JSON "
                                "comparison."
                            ),
                        )
                    )
            elif source_output_problem is None:
                diagnostics.append(
                    RegressionDiagnostic(
                        code="output_unavailable",
                        message=(
                            "Source or replay agent output is unavailable for "
                            "comparison."
                        ),
                    )
                )
        elif (
            replay_result is not None
            and replay_result.outcome is ReplayOutcome.AGENT_ERROR
        ):
            diagnostics.append(
                RegressionDiagnostic(
                    code="replay_agent_error",
                    message="Replay agent did not produce a comparable output.",
                )
            )

        replay_identifier = (
            "unavailable" if replay_result is None else replay_result.replay_id
        )
        evidence = (
            EvidenceComparison(
                category=EvidenceCategory.MANAGED_INTERACTIONS,
                status=interaction_status,
                required=True,
                provenance=(
                    f"Replay {replay_identifier} consumed recording "
                    f"{recording.recording_id}'s ordered managed interactions."
                    if interaction_status is EvidenceStatus.MATCH
                    else f"Strict replay evaluated recording {recording.recording_id}."
                ),
            ),
            EvidenceComparison(
                category=EvidenceCategory.AGENT_OUTPUT,
                status=output_status,
                required=EvidenceCategory.AGENT_OUTPUT in required,
                provenance=(
                    f"Run report {recording.source_run_id} and validated replay "
                    f"output from replay {replay_identifier}."
                    if output_status in (EvidenceStatus.MATCH, EvidenceStatus.DIFFERENT)
                    else f"Linked run report {recording.source_run_id} and replay "
                    f"{replay_identifier} output availability."
                ),
            ),
            EvidenceComparison(
                category=EvidenceCategory.ASSERTIONS,
                status=EvidenceStatus.UNAVAILABLE,
                required=EvidenceCategory.ASSERTIONS in required,
                provenance=(
                    f"Source report {recording.source_run_id} is historical only; "
                    "strict replay does "
                    "not reevaluate assertions or create new effect evidence."
                ),
            ),
            EvidenceComparison(
                category=EvidenceCategory.FINAL_STATE,
                status=EvidenceStatus.UNAVAILABLE,
                required=EvidenceCategory.FINAL_STATE in required,
                provenance=(
                    f"Source report {recording.source_run_id} contains source state; "
                    "strict replay does not reconstruct current state."
                ),
            ),
        )
        status = _comparison_status(evidence, replay_result, replay_failed)
        return RegressionResult(
            regression_id=regression_id,
            source_recording_id=recording.recording_id,
            source_run_id=recording.source_run_id,
            replay_id=None if replay_result is None else replay_result.replay_id,
            agent_identifier=recording.agent_identifier,
            status=status,
            evidence=evidence,
            differences=tuple(differences),
            unavailable_evidence=tuple(
                item.category
                for item in evidence
                if item.status is EvidenceStatus.UNAVAILABLE
            ),
            started_at=started_at,
            ended_at=datetime.now(UTC),
            diagnostics=tuple(diagnostics),
        )

    def _read_source_output(
        self, recording: Recording
    ) -> tuple[JsonObject | None, RegressionDiagnostic | None]:
        try:
            report = read_run_report(recording.source_run_id, self._report_dir)
        except ReportReadError:
            return None, RegressionDiagnostic(
                code="source_report_unavailable",
                message=(
                    "The linked source run report is missing or invalid; agent-output "
                    "comparison is unavailable."
                ),
            )
        if (
            report.run_id != recording.source_run_id
            or report.scenario_id != recording.scenario_identifier
            or report.scenario_schema_version != recording.scenario_schema_version
            or report.agent_name != recording.agent_identifier
            or report.agent_output is None
        ):
            return None, RegressionDiagnostic(
                code="source_output_unavailable",
                message=(
                    "The linked source report does not provide a successful, matching "
                    "agent-output snapshot."
                ),
            )
        if report.invocation_outcome.value != "succeeded":
            return None, RegressionDiagnostic(
                code="source_output_unavailable",
                message="The source agent invocation did not complete successfully.",
            )
        return report.agent_output, None

    @staticmethod
    def _read_error_result(
        *,
        recording_id: str | None,
        message: str,
        code: str,
        required: frozenset[EvidenceCategory],
        regression_id: str,
        started_at: datetime,
    ) -> RegressionResult:
        evidence = tuple(
            EvidenceComparison(
                category=category,
                status=EvidenceStatus.UNAVAILABLE,
                required=category in required,
                provenance="The source recording could not be loaded and validated.",
            )
            for category in _CATEGORY_ORDER
        )
        return RegressionResult(
            regression_id=regression_id,
            source_recording_id=recording_id,
            source_run_id=None,
            replay_id=None,
            agent_identifier=None,
            status=ComparisonStatus.ERROR,
            evidence=evidence,
            unavailable_evidence=_CATEGORY_ORDER,
            started_at=started_at,
            ended_at=datetime.now(UTC),
            diagnostics=(RegressionDiagnostic(code=code, message=message),),
        )


def _required_categories(
    categories: Collection[EvidenceCategory] | None,
) -> frozenset[EvidenceCategory]:
    if categories is None:
        return _DEFAULT_REQUIRED
    if isinstance(categories, (str, bytes)):
        raise RegressionError("required_categories must contain evidence categories.")
    normalized: set[EvidenceCategory] = {EvidenceCategory.MANAGED_INTERACTIONS}
    for category in categories:
        if isinstance(category, EvidenceCategory):
            normalized.add(category)
        else:
            raise RegressionError(
                "required_categories must contain EvidenceCategory values."
            )
    return frozenset(normalized)


def _interaction_status(result: ReplayResult | None) -> EvidenceStatus:
    if result is None:
        return EvidenceStatus.UNAVAILABLE
    if result.outcome is ReplayOutcome.DIVERGED:
        return EvidenceStatus.DIFFERENT
    return EvidenceStatus.MATCH


def _comparison_status(
    evidence: tuple[EvidenceComparison, ...],
    replay_result: ReplayResult | None,
    replay_failed: bool,
) -> ComparisonStatus:
    if replay_failed or (
        replay_result is not None and replay_result.outcome is ReplayOutcome.AGENT_ERROR
    ):
        return ComparisonStatus.ERROR
    if any(
        item.category is EvidenceCategory.MANAGED_INTERACTIONS
        and item.status is EvidenceStatus.DIFFERENT
        for item in evidence
    ):
        return ComparisonStatus.DIVERGED
    if any(
        item.required and item.status is EvidenceStatus.UNAVAILABLE for item in evidence
    ):
        return ComparisonStatus.UNAVAILABLE
    if any(item.status is EvidenceStatus.DIFFERENT for item in evidence):
        return ComparisonStatus.REGRESSION
    return ComparisonStatus.MATCH


def _safe_replay_unavailable_message(error: ReplayUnavailableError) -> str:
    message = str(error)
    if "canonicalization" in message.lower():
        return "Recording uses an unsupported canonicalization version."
    return "Strict replay lacks a complete, available managed-interaction capture."
