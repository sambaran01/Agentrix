"""Atomic bounded persistence for versioned local run reports."""

from pathlib import Path

from agentrix.artifacts import (
    ArtifactPathError,
    atomic_write_json_artifact,
    is_canonical_artifact_id,
)
from agentrix.reports.models import RunReport

MAX_REPORT_BYTES = 2 * 1024 * 1024


def is_canonical_run_id(run_id: str) -> bool:
    return is_canonical_artifact_id(run_id)


class ReportWriteError(Exception):
    """A report could not be safely serialized or atomically persisted."""


class RunReportWriter:
    def __init__(
        self,
        report_dir: str | Path = Path(".agentrix/runs"),
        *,
        max_report_bytes: int = MAX_REPORT_BYTES,
    ) -> None:
        if type(max_report_bytes) is not int or max_report_bytes <= 0:
            raise ValueError("max_report_bytes must be a positive integer")
        self._report_dir = Path(report_dir)
        self._max_report_bytes = max_report_bytes

    def write(self, report: RunReport) -> Path:
        run_id = report.run_id
        if not is_canonical_run_id(run_id):
            raise ReportWriteError("Run report has an invalid run identifier.")
        try:
            payload = report.model_dump_json(indent=2).encode("utf-8")
            if len(payload) > self._max_report_bytes:
                raise ReportWriteError("Run report exceeds the configured size limit.")
            return atomic_write_json_artifact(
                self._report_dir,
                run_id,
                "report.json",
                payload,
                temporary_prefix=".report-",
                label="Run report",
                check_root_symlink=True,
            )
        except ReportWriteError:
            raise
        except ArtifactPathError as error:
            raise ReportWriteError(str(error)) from None
        except (OSError, TypeError, ValueError):
            raise ReportWriteError("Run report could not be persisted.") from None
