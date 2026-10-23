"""Bounded, non-executing reads of persisted run reports."""

import json
from pathlib import Path

from pydantic import ValidationError

from agentrix.reports.models import RunReport
from agentrix.reports.writer import MAX_REPORT_BYTES, is_canonical_run_id


class ReportReadError(ValueError):
    """A report is absent, unsafe, malformed, or not supported."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


def read_run_report(
    run_id: str,
    report_dir: str | Path = Path(".agentrix/runs"),
    *,
    max_report_bytes: int = MAX_REPORT_BYTES,
) -> RunReport:
    """Read and validate a bounded schema-v1 report without loading code."""
    if not is_canonical_run_id(run_id):
        raise ReportReadError("Invalid run ID; expected a canonical UUID.")
    if type(max_report_bytes) is not int or max_report_bytes <= 0:
        raise ValueError("max_report_bytes must be a positive integer")
    run_directory = Path(report_dir) / run_id
    path = run_directory / "report.json"
    if run_directory.is_symlink() or path.is_symlink():
        raise ReportReadError("Run report path must not be a symbolic link.")
    try:
        with path.open("rb") as report_file:
            payload = report_file.read(max_report_bytes + 1)
    except FileNotFoundError:
        raise ReportReadError(f"Run report {run_id!r} was not found.") from None
    except OSError:
        raise ReportReadError("Run report could not be read.") from None
    if len(payload) > max_report_bytes:
        raise ReportReadError("Run report exceeds the maximum size limit.")

    try:
        document = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise ReportReadError("Run report is malformed JSON.") from None
    if not isinstance(document, dict):
        raise ReportReadError("Run report must contain a JSON object.")
    version = document.get("report_schema_version")
    if type(version) is not int or version != 1:
        raise ReportReadError(
            "Unsupported report schema version; this CLI reads version 1."
        )
    try:
        report = RunReport.model_validate_json(payload)
    except (RecursionError, ValidationError):
        raise ReportReadError("Run report does not match schema version 1.") from None
    if report.run_id != run_id:
        raise ReportReadError("Run report ID does not match its requested path.")
    return report
