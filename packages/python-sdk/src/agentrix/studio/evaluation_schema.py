"""A deliberately small, bounded JSON Schema subset for judge responses."""

from __future__ import annotations

import json
import math
from typing import Any

MAX_SCHEMA_BYTES = 32 * 1024
MAX_SCHEMA_DEPTH = 8
MAX_SCHEMA_NODES = 128
_KEYWORDS = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "enum",
    "minimum",
    "maximum",
    "minLength",
    "maxLength",
    "items",
    "minItems",
    "maxItems",
}


class SchemaDefinitionError(ValueError):
    """A supplied schema is outside the supported subset."""


class SchemaViolation(ValueError):
    """A JSON value does not satisfy a valid schema."""


def _json_equal(left: Any, right: Any) -> bool:
    """Compare JSON values without Python's bool-is-an-int coercion."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is bool and type(right) is bool and left is right
    if isinstance(left, dict) or isinstance(right, dict):
        return (
            isinstance(left, dict)
            and isinstance(right, dict)
            and left.keys() == right.keys()
            and all(_json_equal(left[key], right[key]) for key in left)
        )
    if isinstance(left, list) or isinstance(right, list):
        return (
            isinstance(left, list)
            and isinstance(right, list)
            and len(left) == len(right)
            and all(_json_equal(a, b) for a, b in zip(left, right, strict=True))
        )
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left <= right and left >= right
    return False


def validate_schema(schema: Any) -> None:
    """Validate schema shape, supported keywords, and resource bounds."""
    try:
        encoded = json.dumps(schema, ensure_ascii=False, allow_nan=False).encode(
            "utf-8"
        )
    except (TypeError, ValueError, RecursionError):
        raise SchemaDefinitionError("schema is not finite JSON") from None
    if len(encoded) > MAX_SCHEMA_BYTES:
        raise SchemaDefinitionError("schema exceeds byte limit")
    nodes = 0

    def visit(current: Any, depth: int) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_SCHEMA_NODES or depth > MAX_SCHEMA_DEPTH:
            raise SchemaDefinitionError("schema complexity limit exceeded")
        if not isinstance(current, dict):
            raise SchemaDefinitionError("schema nodes must be objects")
        if set(current) - _KEYWORDS:
            raise SchemaDefinitionError("unsupported schema keyword")
        kind = current.get("type")
        if not isinstance(kind, str) or kind not in {
            "object",
            "array",
            "string",
            "number",
            "integer",
            "boolean",
            "null",
        }:
            raise SchemaDefinitionError("unsupported or missing schema type")
        if kind == "object":
            properties = current.get("properties", {})
            required = current.get("required", [])
            if not isinstance(properties, dict) or any(
                not isinstance(key, str) for key in properties
            ):
                raise SchemaDefinitionError("properties must be an object")
            if (
                not isinstance(required, list)
                or any(not isinstance(key, str) for key in required)
                or len(required) != len(set(required))
                or not set(required) <= set(properties)
            ):
                raise SchemaDefinitionError("required must name declared properties")
            additional = current.get("additionalProperties", True)
            if type(additional) is not bool:
                raise SchemaDefinitionError("additionalProperties must be boolean")
            for child in properties.values():
                visit(child, depth + 1)
        if kind == "array":
            if "items" not in current:
                raise SchemaDefinitionError("array schema requires items")
            visit(current["items"], depth + 1)
        for minimum, maximum in (
            ("minimum", "maximum"),
            ("minLength", "maxLength"),
            ("minItems", "maxItems"),
        ):
            if minimum in {"minimum", "maximum"} and kind not in {"number", "integer"}:
                if minimum in current or maximum in current:
                    raise SchemaDefinitionError("numeric bounds require a number type")
            if minimum in {"minLength", "maxLength"} and kind != "string":
                if minimum in current or maximum in current:
                    raise SchemaDefinitionError("length bounds require a string type")
            if minimum in {"minItems", "maxItems"} and kind != "array":
                if minimum in current or maximum in current:
                    raise SchemaDefinitionError("item bounds require an array type")
            low, high = current.get(minimum), current.get(maximum)
            if low is not None and (type(low) is not int and type(low) is not float):
                raise SchemaDefinitionError("schema bounds must be numeric")
            if low is not None and (not math.isfinite(low) or low < 0):
                raise SchemaDefinitionError(
                    "schema bounds must be finite and nonnegative"
                )
            if high is not None and (type(high) is not int and type(high) is not float):
                raise SchemaDefinitionError("schema bounds must be numeric")
            if high is not None and (not math.isfinite(high) or high < 0):
                raise SchemaDefinitionError(
                    "schema bounds must be finite and nonnegative"
                )
            if low is not None and high is not None and low > high:
                raise SchemaDefinitionError("schema minimum exceeds maximum")
        enum = current.get("enum")
        if enum is not None:
            if not isinstance(enum, list) or not enum:
                raise SchemaDefinitionError("enum must be a nonempty array")
            try:
                json.dumps(enum, allow_nan=False)
            except (TypeError, ValueError):
                raise SchemaDefinitionError("enum must contain finite JSON") from None

    visit(schema, 1)
    if schema.get("type") != "object":
        raise SchemaDefinitionError("judge response schema must describe an object")


def validate_instance(value: Any, schema: dict[str, Any]) -> None:
    """Raise ``SchemaViolation`` when value fails the supported schema."""

    def visit(item: Any, rule: dict[str, Any]) -> None:
        kind = rule["type"]
        valid = {
            "object": isinstance(item, dict),
            "array": isinstance(item, list),
            "string": isinstance(item, str),
            "number": type(item) in (int, float) and math.isfinite(item),
            "integer": type(item) is int,
            "boolean": type(item) is bool,
            "null": item is None,
        }[kind]
        if not valid:
            raise SchemaViolation("type")
        if "enum" in rule and not any(
            _json_equal(item, allowed) for allowed in rule["enum"]
        ):
            raise SchemaViolation("enum")
        if kind == "object":
            props = rule.get("properties", {})
            if not set(rule.get("required", [])) <= set(item):
                raise SchemaViolation("required")
            if rule.get("additionalProperties", True) is False and set(item) - set(
                props
            ):
                raise SchemaViolation("additionalProperties")
            for key, child in props.items():
                if key in item:
                    visit(item[key], child)
        elif kind == "array":
            if len(item) < rule.get("minItems", 0) or len(item) > rule.get(
                "maxItems", math.inf
            ):
                raise SchemaViolation("items")
            for child in item:
                visit(child, rule["items"])
        elif kind == "string":
            if len(item) < rule.get("minLength", 0) or len(item) > rule.get(
                "maxLength", math.inf
            ):
                raise SchemaViolation("length")
        elif kind in {"number", "integer"}:
            if item < rule.get("minimum", -math.inf) or item > rule.get(
                "maximum", math.inf
            ):
                raise SchemaViolation("range")

    validate_schema(schema)
    visit(value, schema)
