"""Atomic bounded persistence for versioned local run reports."""

import os
import re
import tempfile
from pathlib import Path
from uuid import UUID

from agentrix.reports.models import RunReport

MAX_REPORT_BYTES = 2 * 1024 * 1024
_CANONICAL_UUID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)


def is_canonical_run_id(run_id: str) -> bool:
    if not isinstance(run_id, str) or not _CANONICAL_UUID.fullmatch(run_id):
        return False
    try:
        return str(UUID(run_id)) == run_id
    except ValueError:
        return False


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
            report_directory = self._report_dir / run_id
            report_directory.mkdir(parents=True, exist_ok=True)
            report_path = report_directory / "report.json"
            temporary_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix=".report-",
                    suffix=".tmp",
                    dir=report_directory,
                    delete=False,
                ) as temporary_file:
                    temporary_path = Path(temporary_file.name)
                    temporary_file.write(payload)
                    temporary_file.flush()
                    os.fsync(temporary_file.fileno())
                os.replace(temporary_path, report_path)
                temporary_path = None
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)
            return report_path
        except ReportWriteError:
            raise
        except (OSError, TypeError, ValueError):
            raise ReportWriteError("Run report could not be persisted.") from None
