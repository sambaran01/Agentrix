"""Bounded evidence comparison for retrieval and answer-quality regressions."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, NoReturn
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentrix.artifacts import (
    ArtifactPathError,
    atomic_write_json_artifact,
    contains_symlink_component,
    is_canonical_artifact_id,
)
from agentrix.rag.evaluation import AnswerEvaluationResult, RetrievalMetrics

MAX_RAG_REPORT_BYTES = 1 * 1024 * 1024
type RagComparisonStatus = Literal["MATCH", "REGRESSION", "UNAVAILABLE", "ERROR"]
type RagEvidenceStatus = Literal["MATCH", "DIFFERENT", "UNAVAILABLE", "NOT_REQUESTED"]
type RagEvidenceCategory = Literal[
    "retrieval_ranking",
    "retrieval_metrics",
    "answer_constraints",
    "fault_recovery",
]


class RagReportModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class RagEvidenceComparison(RagReportModel):
    category: RagEvidenceCategory
    status: RagEvidenceStatus
    provenance: str = Field(min_length=1, max_length=256)
    diagnostic: str = Field(min_length=1, max_length=512)
    baseline_summary: dict[str, float | int | bool] | None = None
    candidate_summary: dict[str, float | int | bool] | None = None


class RagRegressionReport(RagReportModel):
    report_schema_version: Literal[1] = 1
    comparison_policy_version: Literal["rag-comparison-v1"] = "rag-comparison-v1"
    report_id: str
    baseline_identity: str = Field(min_length=1, max_length=256)
    candidate_identity: str = Field(min_length=1, max_length=256)
    status: RagComparisonStatus
    required_categories: tuple[RagEvidenceCategory, ...]
    comparisons: tuple[RagEvidenceComparison, ...]
    started_at: datetime
    ended_at: datetime
    duration_seconds: float = Field(ge=0)


class RagComparisonError(ValueError):
    """Invalid RAG comparison policy or report input."""


class RagReportReadError(ValueError):
    """A RAG report is absent, unsafe, malformed, or unsupported."""


class RagReportWriteError(Exception):
    """A RAG report could not be atomically persisted."""


def compare_rag_evidence(
    *,
    baseline_identity: str,
    candidate_identity: str,
    baseline_metrics: RetrievalMetrics | None,
    candidate_metrics: RetrievalMetrics | None,
    baseline_answer: AnswerEvaluationResult | None,
    candidate_answer: AnswerEvaluationResult | None,
    maximum_recall_drop: float = 0.0,
    maximum_ndcg_drop: float = 0.0,
    baseline_fault_recovery: tuple[str, ...] | None = None,
    candidate_fault_recovery: tuple[str, ...] | None = None,
    required_categories: tuple[RagEvidenceCategory, ...] = (
        "retrieval_ranking",
        "retrieval_metrics",
        "answer_constraints",
    ),
) -> RagRegressionReport:
    """Compare independently evaluated summaries; absent inputs stay unavailable."""
    _validate_threshold(maximum_recall_drop, "maximum_recall_drop")
    _validate_threshold(maximum_ndcg_drop, "maximum_ndcg_drop")
    if not baseline_identity.strip() or not candidate_identity.strip():
        raise RagComparisonError("baseline and candidate identities are required")
    if not required_categories or len(set(required_categories)) != len(
        required_categories
    ):
        raise RagComparisonError(
            "required evidence categories must be unique and non-empty"
        )
    all_categories = {
        "retrieval_ranking",
        "retrieval_metrics",
        "answer_constraints",
        "fault_recovery",
    }
    if any(category not in all_categories for category in required_categories):
        raise RagComparisonError("required evidence category is unsupported")

    started_at = datetime.now(UTC)
    comparisons = [
        _compare_ranking(baseline_metrics, candidate_metrics),
        _compare_metrics(
            baseline_metrics,
            candidate_metrics,
            maximum_recall_drop=maximum_recall_drop,
            maximum_ndcg_drop=maximum_ndcg_drop,
        ),
        _compare_answers(baseline_answer, candidate_answer),
        _compare_fault_recovery(baseline_fault_recovery, candidate_fault_recovery),
    ]
    by_category = {comparison.category: comparison for comparison in comparisons}
    required = tuple(required_categories)
    required_results = tuple(by_category[category] for category in required)
    if any(item.status == "DIFFERENT" for item in required_results):
        status: RagComparisonStatus = "REGRESSION"
    elif any(
        item.status in {"UNAVAILABLE", "NOT_REQUESTED"} for item in required_results
    ):
        status = "UNAVAILABLE"
    else:
        status = "MATCH"
    ended_at = datetime.now(UTC)
    return RagRegressionReport(
        report_id=str(uuid4()),
        baseline_identity=baseline_identity,
        candidate_identity=candidate_identity,
        status=status,
        required_categories=required,
        comparisons=tuple(comparisons),
        started_at=started_at,
        ended_at=ended_at,
        duration_seconds=max(0.0, (ended_at - started_at).total_seconds()),
    )


def _validate_threshold(value: float, name: str) -> None:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise RagComparisonError(f"{name} must be between zero and one")


def _compare_ranking(
    baseline: RetrievalMetrics | None, candidate: RetrievalMetrics | None
) -> RagEvidenceComparison:
    if not _metrics_available(baseline) or not _metrics_available(candidate):
        return _unavailable(
            "retrieval_ranking",
            "ranked document IDs from the baseline and candidate evaluation inputs",
        )
    assert baseline is not None and candidate is not None
    equal = (
        baseline.k == candidate.k
        and baseline.ranked_unique_document_ids[: baseline.k]
        == candidate.ranked_unique_document_ids[: candidate.k]
    )
    return RagEvidenceComparison(
        category="retrieval_ranking",
        status="MATCH" if equal else "DIFFERENT",
        provenance="first-occurrence ranked IDs in the supplied RetrievalMetrics",
        diagnostic=(
            "The ordered top-k document identifiers are unchanged."
            if equal
            else "The ordered top-k document identifiers changed."
        ),
        baseline_summary={"unique_results": len(baseline.ranked_unique_document_ids)},
        candidate_summary={"unique_results": len(candidate.ranked_unique_document_ids)},
    )


def _compare_metrics(
    baseline: RetrievalMetrics | None,
    candidate: RetrievalMetrics | None,
    *,
    maximum_recall_drop: float,
    maximum_ndcg_drop: float,
) -> RagEvidenceComparison:
    if not _metrics_available(baseline) or not _metrics_available(candidate):
        return _unavailable(
            "retrieval_metrics",
            "available relevance labels and computed baseline/candidate metrics",
        )
    assert baseline is not None and candidate is not None
    if baseline.k != candidate.k:
        return _unavailable("retrieval_metrics", "metrics computed at the same k value")
    baseline_recall = _metric_value(baseline.recall_at_k)
    candidate_recall = _metric_value(candidate.recall_at_k)
    baseline_ndcg = _metric_value(baseline.ndcg_at_k)
    candidate_ndcg = _metric_value(candidate.ndcg_at_k)
    regressed = (
        baseline_recall - candidate_recall > maximum_recall_drop
        or baseline_ndcg - candidate_ndcg > maximum_ndcg_drop
    )
    return RagEvidenceComparison(
        category="retrieval_metrics",
        status="DIFFERENT" if regressed else "MATCH",
        provenance="computed RetrievalMetrics from explicit relevance judgments",
        diagnostic=(
            "Recall@k or nDCG@k degraded beyond a configured threshold."
            if regressed
            else "Recall@k and nDCG@k remain within configured thresholds."
        ),
        baseline_summary={
            "recall_at_k": baseline_recall,
            "ndcg_at_k": baseline_ndcg,
        },
        candidate_summary={
            "recall_at_k": candidate_recall,
            "ndcg_at_k": candidate_ndcg,
        },
    )


def _compare_answers(
    baseline: AnswerEvaluationResult | None,
    candidate: AnswerEvaluationResult | None,
) -> RagEvidenceComparison:
    if baseline is None or candidate is None:
        return _unavailable(
            "answer_constraints",
            "baseline and candidate deterministic AnswerEvaluationResult values",
        )
    baseline_checks = {check.name: check.status for check in baseline.checks}
    candidate_checks = {check.name: check.status for check in candidate.checks}
    if baseline_checks.keys() != candidate_checks.keys() or any(
        baseline_checks[name] == "UNAVAILABLE"
        or candidate_checks[name] == "UNAVAILABLE"
        or (baseline_checks[name] == "NOT_REQUESTED")
        != (candidate_checks[name] == "NOT_REQUESTED")
        for name in baseline_checks.keys() & candidate_checks.keys()
    ):
        return _unavailable(
            "answer_constraints",
            "identical baseline and candidate deterministic check definitions",
        )
    regressed = any(
        baseline_checks.get(name) == "PASS" and candidate_checks.get(name) == "FAIL"
        for name in baseline_checks.keys() | candidate_checks.keys()
    )
    return RagEvidenceComparison(
        category="answer_constraints",
        status="DIFFERENT" if regressed else "MATCH",
        provenance="deterministic fixture checks in supplied answer evaluations",
        diagnostic=(
            "A previously passing deterministic answer check now fails."
            if regressed
            else "No previously passing deterministic answer check regressed."
        ),
        baseline_summary={"passed": baseline.passed},
        candidate_summary={"passed": candidate.passed},
    )


def _compare_fault_recovery(
    baseline: tuple[str, ...] | None, candidate: tuple[str, ...] | None
) -> RagEvidenceComparison:
    if baseline is None or candidate is None:
        return RagEvidenceComparison(
            category="fault_recovery",
            status="NOT_REQUESTED",
            provenance="no fault-recovery outcome evidence supplied",
            diagnostic="Fault-recovery behavior was not compared.",
        )
    if any(
        not isinstance(value, str) or not value for value in (*baseline, *candidate)
    ):
        raise RagComparisonError(
            "fault-recovery evidence must contain non-empty labels"
        )
    equal = baseline == candidate
    return RagEvidenceComparison(
        category="fault_recovery",
        status="MATCH" if equal else "DIFFERENT",
        provenance="explicitly supplied fault-recovery outcome labels",
        diagnostic=(
            "Fault-recovery outcomes are unchanged."
            if equal
            else "Fault-recovery outcomes changed."
        ),
        baseline_summary={"outcome_count": len(baseline)},
        candidate_summary={"outcome_count": len(candidate)},
    )


def _metrics_available(value: RetrievalMetrics | None) -> bool:
    return (
        value is not None
        and value.status == "AVAILABLE"
        and value.recall_at_k is not None
        and value.ndcg_at_k is not None
    )


def _metric_value(value: float | None) -> float:
    if value is None:
        raise RagComparisonError("required retrieval metric is unavailable")
    return value


def _unavailable(
    category: RagEvidenceCategory, provenance: str
) -> RagEvidenceComparison:
    return RagEvidenceComparison(
        category=category,
        status="UNAVAILABLE",
        provenance=provenance,
        diagnostic="Required baseline or candidate evidence is unavailable.",
    )


def write_rag_report(
    report: RagRegressionReport,
    report_dir: str | Path = Path(".agentrix/rag-reports"),
    *,
    max_report_bytes: int = MAX_RAG_REPORT_BYTES,
) -> Path:
    if not is_canonical_artifact_id(report.report_id):
        raise RagReportWriteError("RAG report has an invalid report identifier.")
    if type(max_report_bytes) is not int or max_report_bytes <= 0:
        raise ValueError("max_report_bytes must be a positive integer")
    try:
        payload = report.model_dump_json(indent=2).encode("utf-8")
        if len(payload) > max_report_bytes:
            raise RagReportWriteError("RAG report exceeds the configured size limit.")
        return atomic_write_json_artifact(
            Path(report_dir),
            report.report_id,
            "report.json",
            payload,
            temporary_prefix=".rag-report-",
            label="RAG report",
            check_root_symlink=True,
        )
    except RagReportWriteError:
        raise
    except (ArtifactPathError, OSError, TypeError, ValueError):
        raise RagReportWriteError("RAG report could not be persisted safely.") from None


def read_rag_report(
    report_id: str,
    report_dir: str | Path = Path(".agentrix/rag-reports"),
    *,
    max_report_bytes: int = MAX_RAG_REPORT_BYTES,
) -> RagRegressionReport:
    if not is_canonical_artifact_id(report_id):
        raise RagReportReadError("Invalid RAG report ID; expected a canonical UUID.")
    if type(max_report_bytes) is not int or max_report_bytes <= 0:
        raise ValueError("max_report_bytes must be a positive integer")
    path = Path(report_dir) / report_id / "report.json"
    if contains_symlink_component(path):
        raise RagReportReadError("RAG report path must not be a symbolic link.")
    try:
        with path.open("rb") as report_file:
            payload = report_file.read(max_report_bytes + 1)
    except FileNotFoundError:
        raise RagReportReadError("RAG report was not found.") from None
    except OSError:
        raise RagReportReadError("RAG report could not be read safely.") from None
    if len(payload) > max_report_bytes:
        raise RagReportReadError("RAG report exceeds the maximum size limit.")
    try:
        raw = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if not isinstance(raw, dict) or raw.get("report_schema_version") != 1:
            raise RagReportReadError("RAG report schema version is unsupported.")
        report = RagRegressionReport.model_validate_json(payload, strict=True)
    except RagReportReadError:
        raise
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        ValueError,
        ValidationError,
    ):
        raise RagReportReadError("RAG report is malformed or invalid.") from None
    if report.report_id != report_id:
        raise RagReportReadError("RAG report ID does not match its requested path.")
    return report


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"non-finite JSON number {value} is not permitted")
