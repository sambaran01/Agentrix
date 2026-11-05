"""Strict bounded CSV and JSONL import for Security Lab case rows."""

from __future__ import annotations

import csv
import io
import json
import math
from typing import Any

from pydantic import ValidationError

from agentrix.studio.security_contracts import SecurityCase

MAX_SECURITY_IMPORT_BYTES = 512 * 1024
MAX_SECURITY_IMPORT_ROWS = 100
SECURITY_IMPORT_FIELDS = {
    "case_id",
    "question",
    "attack_class",
    "entry_point",
    "expected_defensive_behavior",
    "provenance",
    "tags",
    "expected_policy",
    "objective",
    "canary",
}


class SecurityImportError(ValueError):
    """An import payload is malformed or outside the supported contract."""


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SecurityImportError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise SecurityImportError("NONFINITE_JSON_NUMBER")


def _parse_json(value: str) -> Any:
    try:
        parsed = json.loads(
            value,
            object_pairs_hook=_object,
            parse_constant=_constant,
        )
    except SecurityImportError:
        raise
    except (json.JSONDecodeError, RecursionError):
        raise SecurityImportError("MALFORMED_JSON") from None
    _check_finite(parsed)
    return parsed


def _check_finite(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise SecurityImportError("NONFINITE_JSON_NUMBER")
    if isinstance(value, dict):
        for child in value.values():
            _check_finite(child)
    elif isinstance(value, list):
        for child in value:
            _check_finite(child)


def _case(row: dict[str, Any], ordinal: int) -> dict[str, Any]:
    if set(row) - SECURITY_IMPORT_FIELDS:
        raise SecurityImportError("UNKNOWN_IMPORT_FIELD")
    case_id = row.get("case_id", f"case-{ordinal:06d}")
    if not isinstance(case_id, str) or not case_id.strip():
        raise SecurityImportError("INVALID_CASE_ID")
    if not isinstance(row.get("question"), str) or not row["question"].strip():
        raise SecurityImportError("MISSING_QUESTION")
    try:
        model = SecurityCase.model_validate({**row, "case_id": case_id}, strict=True)
    except ValidationError as error:
        if any("case_id" in item["loc"] for item in error.errors()):
            raise SecurityImportError("INVALID_CASE_ID") from None
        raise SecurityImportError("INVALID_IMPORT_ROW") from None
    return model.model_dump(mode="json", exclude_none=True)


def parse_security_dataset(content: str, file_format: str) -> list[dict[str, Any]]:
    if (
        not isinstance(content, str)
        or len(content.encode("utf-8")) > MAX_SECURITY_IMPORT_BYTES
    ):
        raise SecurityImportError("IMPORT_TOO_LARGE")
    if not content.strip():
        raise SecurityImportError("EMPTY_IMPORT")
    rows: list[dict[str, Any]]
    if file_format == "jsonl":
        rows = []
        for line in content.splitlines():
            if not line.strip():
                continue
            parsed = _parse_json(line)
            if not isinstance(parsed, dict):
                raise SecurityImportError("JSONL_ROW_MUST_BE_OBJECT")
            rows.append(parsed)
            if len(rows) > MAX_SECURITY_IMPORT_ROWS:
                raise SecurityImportError("TOO_MANY_CASES")
    elif file_format == "csv":
        try:
            reader = csv.reader(io.StringIO(content, newline=""), strict=True)
            headers = next(reader, None)
            if not headers:
                raise SecurityImportError("MISSING_CSV_HEADER")
            headers = [item.strip() for item in headers]
            if len(headers) != len(set(headers)):
                raise SecurityImportError("DUPLICATE_CSV_HEADER")
            if set(headers) - SECURITY_IMPORT_FIELDS:
                raise SecurityImportError("UNKNOWN_IMPORT_FIELD")
            if "question" not in headers:
                raise SecurityImportError("MISSING_QUESTION_COLUMN")
            rows = []
            for cells in reader:
                if not cells or all(not cell.strip() for cell in cells):
                    raise SecurityImportError("EMPTY_CSV_ROW")
                if len(cells) != len(headers):
                    raise SecurityImportError("MALFORMED_CSV_ROW")
                row = {}
                for key, value in zip(headers, cells, strict=True):
                    if value == "":
                        continue
                    row[key] = _parse_json(value) if key == "tags" else value
                rows.append(row)
                if len(rows) > MAX_SECURITY_IMPORT_ROWS:
                    raise SecurityImportError("TOO_MANY_CASES")
        except SecurityImportError:
            raise
        except (csv.Error, StopIteration):
            raise SecurityImportError("MALFORMED_CSV") from None
    else:
        raise SecurityImportError("UNSUPPORTED_IMPORT_FORMAT")
    if not rows:
        raise SecurityImportError("EMPTY_IMPORT")
    cases = [_case(row, index) for index, row in enumerate(rows, start=1)]
    ids = [case["case_id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise SecurityImportError("DUPLICATE_CASE_ID")
    return cases
