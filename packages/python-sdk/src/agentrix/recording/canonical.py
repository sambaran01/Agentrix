"""Strict, deterministic JSON representation for captured requests and outputs."""

import json
import math
from typing import NoReturn

MAX_CANONICAL_JSON_DEPTH = 64


class CanonicalSizeLimitError(ValueError):
    """The canonical JSON representation exceeds its configured byte bound."""


def _validate_string(value: str, path: str, max_bytes: int | None) -> None:
    if max_bytes is not None and len(value) > max_bytes:
        raise CanonicalSizeLimitError(
            "canonical JSON exceeds maximum canonical JSON size"
        )
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ValueError(f"{path} must contain valid Unicode scalar values")


def _validate_json(
    value: object,
    path: str,
    active: set[int],
    depth: int,
    max_bytes: int | None,
) -> None:
    if depth > MAX_CANONICAL_JSON_DEPTH:
        raise ValueError(f"{path} exceeds the maximum JSON nesting depth")
    if value is None or type(value) in (bool, int):
        if type(value) is int and max_bytes is not None:
            if value.bit_length() > max_bytes * 4:
                raise CanonicalSizeLimitError(
                    "canonical JSON exceeds maximum canonical JSON size"
                )
        return
    if type(value) is str:
        _validate_string(value, path, max_bytes)
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError(f"{path} must contain finite JSON numbers")
        return
    if type(value) is list:
        if max_bytes is not None and len(value) > max_bytes:
            raise CanonicalSizeLimitError(
                "canonical JSON exceeds maximum canonical JSON size"
            )
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path} must not contain cyclic values")
        active.add(identity)
        try:
            for index, item in enumerate(value):
                _validate_json(item, f"{path}[{index}]", active, depth + 1, max_bytes)
        finally:
            active.remove(identity)
        return
    if type(value) is dict:
        if max_bytes is not None and len(value) > max_bytes:
            raise CanonicalSizeLimitError(
                "canonical JSON exceeds maximum canonical JSON size"
            )
        identity = id(value)
        if identity in active:
            raise ValueError(f"{path} must not contain cyclic values")
        active.add(identity)
        try:
            for key, item in value.items():
                if type(key) is not str:
                    raise ValueError(f"{path} must use string object keys")
                _validate_string(key, f"{path} object key", max_bytes)
                _validate_json(item, f"{path}.{key}", active, depth + 1, max_bytes)
        finally:
            active.remove(identity)
        return
    raise ValueError(f"{path} must contain only JSON-compatible values")


def _string_size(value: str, max_bytes: int | None) -> int:
    if max_bytes is not None and len(value) > max_bytes:
        raise CanonicalSizeLimitError(
            "canonical JSON exceeds maximum canonical JSON size"
        )
    size = 2
    for character in value:
        codepoint = ord(character)
        if character in ('"', "\\", "\b", "\f", "\n", "\r", "\t"):
            size += 2
        elif codepoint < 0x20:
            size += 6
        else:
            try:
                size += len(character.encode("utf-8"))
            except UnicodeEncodeError:
                raise ValueError("string contains invalid Unicode") from None
        if max_bytes is not None and size > max_bytes:
            raise CanonicalSizeLimitError(
                "canonical JSON exceeds maximum canonical JSON size"
            )
    return size


def _canonical_json_size(value: object, max_bytes: int | None) -> int:
    if value is None:
        return 4
    if type(value) is bool:
        return 4 if value else 5
    if type(value) is int:
        size = len(str(value))
    elif type(value) is float:
        size = len(repr(value))
    elif type(value) is str:
        return _string_size(value, max_bytes)
    elif type(value) is list:
        if max_bytes is not None and len(value) + 2 > max_bytes:
            raise CanonicalSizeLimitError(
                "canonical JSON exceeds maximum canonical JSON size"
            )
        size = 2 + max(0, len(value) - 1)
        for item in value:
            size += _canonical_json_size(item, max_bytes)
            if max_bytes is not None and size > max_bytes:
                raise CanonicalSizeLimitError(
                    "canonical JSON exceeds maximum canonical JSON size"
                )
    elif type(value) is dict:
        if max_bytes is not None and len(value) + 2 > max_bytes:
            raise CanonicalSizeLimitError(
                "canonical JSON exceeds maximum canonical JSON size"
            )
        size = 2 + max(0, len(value) - 1)
        for key in sorted(value):
            size += _string_size(key, max_bytes) + 1
            size += _canonical_json_size(value[key], max_bytes)
            if max_bytes is not None and size > max_bytes:
                raise CanonicalSizeLimitError(
                    "canonical JSON exceeds maximum canonical JSON size"
                )
    else:
        raise ValueError("value must contain only JSON-compatible values")
    if max_bytes is not None and size > max_bytes:
        raise CanonicalSizeLimitError(
            "canonical JSON exceeds maximum canonical JSON size"
        )
    return size


def canonicalize_json_value(value: object, *, max_bytes: int | None = None) -> str:
    """Serialize strict JSON values with sorted keys and stable separators.

    This is Agentrix's `agentrix-json-v1` format, not an RFC 8785
    implementation. Python integers and floats remain distinct; finite float
    spellings use Python's shortest round-trip JSON representation, including
    `-0.0`. An integer `-0` is already the integer zero at this API boundary.
    """
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 0):
        raise ValueError("max_bytes must be a nonnegative integer")
    _validate_json(value, "$", set(), 0, max_bytes)
    if max_bytes is not None:
        _canonical_json_size(value, max_bytes)
    try:
        return json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError):
        raise ValueError("value could not be serialized as canonical JSON") from None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"non-finite JSON number {value} is not permitted")


def parse_canonical_json(value: str) -> object:
    """Parse and verify an `agentrix-json-v1` payload without coercion."""
    try:
        parsed = json.loads(
            value,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except (json.JSONDecodeError, RecursionError, ValueError):
        raise ValueError("payload is not valid strict JSON") from None
    if canonicalize_json_value(parsed) != value:
        raise ValueError("payload is not in canonical agentrix-json-v1 form")
    return parsed
