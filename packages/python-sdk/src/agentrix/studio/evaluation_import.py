"""Bounded CSV and JSONL import for Evaluation Lab datasets.

Rows without ``case_id`` receive ``case-000001`` style IDs based on their
one-based data-row position. Re-importing identical ordered content is stable.
"""

from __future__ import annotations

import csv
import io
import json
import math
from typing import Any

from pydantic import ValidationError

from agentrix.studio.evaluation_contracts import EvaluationCase

MAX_IMPORT_BYTES = 512 * 1024
MAX_IMPORT_CASES = 500
_FIELDS = {
    "case_id",
    "input",
    "prompt",
    "reference_context",
    "expected_behavior",
    "expected_output",
    "tags",
    "rag_references",
}


class EvaluationImportError(ValueError):
    """An import payload is malformed or outside supported bounds."""


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise EvaluationImportError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise EvaluationImportError("NONFINITE_JSON_NUMBER")


def _json(value: str) -> Any:
    try:
        parsed = json.loads(value, object_pairs_hook=_pairs, parse_constant=_constant)
    except EvaluationImportError:
        raise
    except (json.JSONDecodeError, RecursionError):
        raise EvaluationImportError("MALFORMED_JSON") from None
    _check_finite(parsed)
    return parsed


def _check_finite(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise EvaluationImportError("NONFINITE_JSON_NUMBER")
    if isinstance(value, dict):
        for child in value.values():
            _check_finite(child)
    elif isinstance(value, list):
        for child in value:
            _check_finite(child)


def _case(row: dict[str, Any], ordinal: int) -> dict[str, Any]:
    unknown = set(row) - _FIELDS
    if unknown:
        raise EvaluationImportError("UNKNOWN_IMPORT_FIELD")
    if "input" in row and "prompt" in row:
        raise EvaluationImportError("AMBIGUOUS_INPUT_FIELDS")
    if "input" in row:
        model_input = row["input"]
        if not isinstance(model_input, dict):
            raise EvaluationImportError("INPUT_MUST_BE_OBJECT")
    elif isinstance(row.get("prompt"), str) and row["prompt"].strip():
        model_input = {"prompt": row["prompt"]}
    else:
        raise EvaluationImportError("MISSING_CASE_INPUT")

    case_id = row.get("case_id", f"case-{ordinal:06d}")
    if not isinstance(case_id, str) or not case_id.strip():
        raise EvaluationImportError("INVALID_CASE_ID")
    metadata: dict[str, Any] = {}
    for key in ("reference_context", "expected_behavior", "tags", "rag_references"):
        if key in row:
            metadata[key] = row[key]
    case: dict[str, Any] = {
        "case_id": case_id,
        "input": model_input,
        "metadata": metadata,
    }
    if "expected_output" in row:
        case["expected_output"] = row["expected_output"]
    return case


def parse_evaluation_dataset(content: str, file_format: str) -> list[dict[str, Any]]:
    """Parse supported dataset fields into the persisted EvaluationCase shape."""
    if not isinstance(content, str) or len(content.encode("utf-8")) > MAX_IMPORT_BYTES:
        raise EvaluationImportError("IMPORT_TOO_LARGE")
    if not content.strip():
        raise EvaluationImportError("EMPTY_IMPORT")
    if file_format == "jsonl":
        rows: list[dict[str, Any]] = []
        for line in content.splitlines():
            if not line.strip():
                continue
            value = _json(line)
            if not isinstance(value, dict):
                raise EvaluationImportError("JSONL_ROW_MUST_BE_OBJECT")
            rows.append(value)
            if len(rows) > MAX_IMPORT_CASES:
                raise EvaluationImportError("TOO_MANY_CASES")
    elif file_format == "csv":
        try:
            reader = csv.reader(io.StringIO(content, newline=""), strict=True)
            headers = next(reader, None)
            if not headers:
                raise EvaluationImportError("MISSING_CSV_HEADER")
            headers = [header.strip() for header in headers]
            if len(set(headers)) != len(headers):
                raise EvaluationImportError("DUPLICATE_CSV_HEADER")
            if set(headers) - _FIELDS:
                raise EvaluationImportError("UNKNOWN_IMPORT_FIELD")
            rows = []
            for cells in reader:
                if not cells or all(not cell.strip() for cell in cells):
                    raise EvaluationImportError("EMPTY_CSV_ROW")
                if len(cells) != len(headers):
                    raise EvaluationImportError("MALFORMED_CSV_ROW")
                row: dict[str, Any] = {}
                for key, value in zip(headers, cells, strict=True):
                    if value == "":
                        continue
                    row[key] = (
                        _json(value)
                        if key in {"input", "expected_output", "tags", "rag_references"}
                        else value
                    )
                rows.append(row)
                if len(rows) > MAX_IMPORT_CASES:
                    raise EvaluationImportError("TOO_MANY_CASES")
        except EvaluationImportError:
            raise
        except (csv.Error, StopIteration):
            raise EvaluationImportError("MALFORMED_CSV") from None
    else:
        raise EvaluationImportError("UNSUPPORTED_IMPORT_FORMAT")
    if not rows:
        raise EvaluationImportError("EMPTY_IMPORT")
    cases: list[dict[str, Any]] = []
    for index, row in enumerate(rows, start=1):
        try:
            case = EvaluationCase.model_validate(_case(row, index), strict=True)
        except ValidationError as error:
            if any("case_id" in item["loc"] for item in error.errors()):
                raise EvaluationImportError("INVALID_CASE_ID") from None
            raise EvaluationImportError("INVALID_CASE") from None
        cases.append(case.model_dump(mode="json", exclude_none=True))
    ids = [case["case_id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise EvaluationImportError("DUPLICATE_CASE_ID")
    return cases
