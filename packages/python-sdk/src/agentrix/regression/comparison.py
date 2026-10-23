"""Bounded, type-strict JSON comparison with value-free diagnostics."""

from collections.abc import Iterable
from dataclasses import dataclass

from agentrix.recording.canonical import canonicalize_json_value
from agentrix.regression.models import EvidenceCategory, RegressionDifference
from agentrix.sensitive import is_sensitive_name

MAX_COMPARISON_BYTES = 256 * 1024
MAX_COMPARISON_DEPTH = 64
MAX_COMPARISON_NODES = 20_000
MAX_DIFFERENCES = 100
REDACTED_MARKER = "[REDACTED]"


class ComparisonLimitError(ValueError):
    """Evidence exceeded a deterministic comparison resource bound."""


@dataclass(slots=True)
class _DiffBudget:
    nodes: int = 0


def compare_json_values(
    source: object,
    current: object,
    *,
    category: EvidenceCategory,
) -> tuple[RegressionDifference, ...]:
    """Compare exact JSON values and report bounded leaf-path differences."""
    source_canonical = canonicalize_json_value(source, max_bytes=MAX_COMPARISON_BYTES)
    current_canonical = canonicalize_json_value(current, max_bytes=MAX_COMPARISON_BYTES)
    if source_canonical == current_canonical:
        return ()

    differences: list[RegressionDifference] = []
    _compare(
        source,
        current,
        path="",
        depth=0,
        category=category,
        budget=_DiffBudget(),
        differences=differences,
    )
    return tuple(differences)


def contains_redacted_marker(value: object) -> bool:
    """Find persisted redaction markers without unbounded recursion or traversal."""
    pending: list[tuple[object, int]] = [(value, 0)]
    visited = 0
    while pending:
        current, depth = pending.pop()
        visited += 1
        if visited > MAX_COMPARISON_NODES or depth > MAX_COMPARISON_DEPTH:
            raise ComparisonLimitError("JSON scan exceeded its depth or node limit.")
        if type(current) is str and current == REDACTED_MARKER:
            return True
        if type(current) is dict:
            children: Iterable[object] = current.values()
        elif type(current) is list:
            children = current
        else:
            continue
        for child in children:
            if visited + len(pending) >= MAX_COMPARISON_NODES:
                raise ComparisonLimitError(
                    "JSON scan exceeded its depth or node limit."
                )
            pending.append((child, depth + 1))
    return False


def _compare(
    source: object,
    current: object,
    *,
    path: str,
    depth: int,
    category: EvidenceCategory,
    budget: _DiffBudget,
    differences: list[RegressionDifference],
) -> None:
    budget.nodes += 1
    if budget.nodes > MAX_COMPARISON_NODES or depth > MAX_COMPARISON_DEPTH:
        raise ComparisonLimitError("JSON comparison exceeded its depth or node limit.")
    if len(differences) >= MAX_DIFFERENCES:
        raise ComparisonLimitError("JSON comparison exceeded its difference limit.")

    source_type = _json_type(source)
    current_type = _json_type(current)
    if source_type != current_type:
        _add_difference(
            differences,
            category,
            "type_changed",
            path,
            "JSON value types differ.",
        )
        return

    if type(source) is dict and type(current) is dict:
        source_object = source
        current_object = current
        keys = sorted(source_object.keys() | current_object.keys())
        for key in keys:
            child_path = _child_path(path, key)
            if key not in source_object or key not in current_object:
                _add_difference(
                    differences,
                    category,
                    "missing_key",
                    child_path,
                    "Object key is present on only one side.",
                )
                continue
            _compare(
                source_object[key],
                current_object[key],
                path=child_path,
                depth=depth + 1,
                category=category,
                budget=budget,
                differences=differences,
            )
        return

    if type(source) is list and type(current) is list:
        source_array = source
        current_array = current
        shared_length = min(len(source_array), len(current_array))
        for index in range(shared_length):
            _compare(
                source_array[index],
                current_array[index],
                path=f"{path}/{index}",
                depth=depth + 1,
                category=category,
                budget=budget,
                differences=differences,
            )
        for index in range(shared_length, max(len(source_array), len(current_array))):
            _add_difference(
                differences,
                category,
                "missing_index",
                f"{path}/{index}",
                "Array index is present on only one side.",
            )
        return

    if canonicalize_json_value(source) != canonicalize_json_value(current):
        _add_difference(
            differences,
            category,
            "value_changed",
            path,
            "JSON values differ.",
        )


def _json_type(value: object) -> type[object]:
    if value is None:
        return type(None)
    return type(value)


def _child_path(parent: str, key: str) -> str:
    safe_key = "[REDACTED]" if is_sensitive_name(key) else key
    escaped = safe_key.replace("~", "~0").replace("/", "~1")
    return f"{parent}/{escaped}"


def _add_difference(
    differences: list[RegressionDifference],
    category: EvidenceCategory,
    code: str,
    path: str,
    message: str,
) -> None:
    if len(differences) >= MAX_DIFFERENCES:
        raise ComparisonLimitError("JSON comparison exceeded its difference limit.")
    differences.append(
        RegressionDifference(
            category=category,
            code=code,
            path=path or "/",
            message=message,
        )
    )
