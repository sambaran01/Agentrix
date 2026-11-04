from __future__ import annotations

import pytest
from pydantic import ValidationError

from agentrix.studio.evaluation_contracts import RubricCreate
from agentrix.studio.evaluation_lab import EvaluationLabError, validate_judgment
from agentrix.studio.evaluation_schema import (
    SchemaDefinitionError,
    SchemaViolation,
    validate_instance,
    validate_schema,
)


def _rubric(**overrides: object) -> dict[str, object]:
    return {
        "criteria": [
            {"id": "first", "weight": 0.25, "min_score": 20, "max_score": 40},
            {"id": "second", "weight": 0.75, "min_score": 2, "max_score": 6},
        ],
        "pass_threshold": 87.5,
        **overrides,
    }


def _response(*, evidence: object = None, extras: str = "") -> str:
    extra_field = f',"confidence":{extras}' if extras else ""
    evidence_field = (
        '"evidence":["source"]' if evidence is None else f'"evidence":{evidence}'
    )
    return (
        '{"scores":{"first":30,"second":6},"reasoning":"Supported",'
        f"{evidence_field}{extra_field}" + "}"
    )


def test_configured_schema_accepts_typed_nested_properties_and_declared_extra() -> None:
    schema = {
        "type": "object",
        "properties": {
            "scores": {"type": "object"},
            "reasoning": {"type": "string", "minLength": 2},
            "evidence": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
            },
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["scores", "reasoning", "evidence", "confidence"],
        "additionalProperties": False,
    }
    result = validate_judgment(
        _response(extras="0.9"), _rubric(expected_json_schema=schema)
    )
    assert result["weighted_score"] == 87.5
    assert result["passed"] is True


@pytest.mark.parametrize(
    "raw",
    [
        '{"scores":{"first":30,"second":6},"reasoning":false,"evidence":["x"]}',
        '{"scores":{"first":30,"second":6},"reasoning":"ok","evidence":[2]}',
        '{"scores":{"first":30,"second":6},"reasoning":"ok","evidence":[]}',
        '{"scores":{"first":30,"second":6},"reasoning":"ok","evidence":["x"],"confidence":"high"}',
        '{"scores":{"first":30,"second":6},"reasoning":"ok","evidence":["x"],"unexpected":true}',
    ],
)
def test_configured_schema_rejects_wrong_types_required_or_unknown_fields(
    raw: str,
) -> None:
    schema = {
        "type": "object",
        "properties": {
            "scores": {"type": "object"},
            "reasoning": {"type": "string"},
            "evidence": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
            },
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["scores", "reasoning", "evidence", "confidence"],
        "additionalProperties": False,
    }
    with pytest.raises(EvaluationLabError, match="JUDGE_SCHEMA_VIOLATION"):
        validate_judgment(raw, _rubric(expected_json_schema=schema))


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "$ref": "#/defs/value"},
        {"type": "object", "anyOf": []},
        {"type": "object", "properties": {"x": {"type": "string", "pattern": ".*"}}},
        {
            "type": "object",
            "properties": {"x": {"type": "string"}},
            "required": ["missing"],
        },
    ],
)
def test_rubric_contract_rejects_unsupported_schema_features(
    schema: dict[str, object],
) -> None:
    rubric = {
        "name": "test",
        "criteria": [
            {
                "id": "x",
                "name": "X",
                "weight": 1,
                "min_score": 0,
                "max_score": 1,
                "instructions": "Score",
            }
        ],
        "pass_threshold": 0,
        "judge_instructions": "Judge",
        "expected_json_schema": schema,
    }
    with pytest.raises(ValidationError):
        RubricCreate.model_validate(rubric)


def test_schema_depth_limit_is_enforced() -> None:
    schema: dict[str, object] = {"type": "string"}
    for index in range(8):
        schema = {
            "type": "object",
            "properties": {f"level{index}": schema},
        }
    with pytest.raises(SchemaDefinitionError, match="complexity"):
        validate_schema(schema)


@pytest.mark.parametrize(
    ("value", "enum"),
    [
        ({"value": True}, [{"value": 1}]),
        ({"value": False}, [{"value": 0}]),
        ({"nested": [True]}, [{"nested": [1]}]),
        ({"value": [{"enabled": False}]}, [{"value": [{"enabled": 0}]}]),
    ],
)
def test_enum_distinguishes_booleans_from_numbers_recursively(
    value: object, enum: list[object]
) -> None:
    schema = {"type": "object", "enum": enum}
    with pytest.raises(SchemaViolation, match="enum"):
        validate_instance(value, schema)


@pytest.mark.parametrize(
    ("value", "enum"),
    [
        ({"value": True}, [{"value": True}]),
        ({"value": False}, [{"value": False}]),
        ({"value": "ready"}, [{"value": "ready"}, {"value": 1}]),
        ({"value": 1.0}, [{"value": 1}]),
    ],
)
def test_enum_accepts_matching_json_strings_booleans_and_numbers(
    value: object, enum: list[object]
) -> None:
    validate_instance(value, {"type": "object", "enum": [value]})
    validate_instance(value, {"type": "object", "enum": enum})


def test_rubric_defaults_and_optional_evidence_are_explicit() -> None:
    rubric_contract = RubricCreate.model_validate(
        {
            "name": "test",
            "criteria": [
                {
                    "id": "x",
                    "name": "X",
                    "weight": 1,
                    "min_score": 0,
                    "max_score": 1,
                    "instructions": "Score",
                }
            ],
            "pass_threshold": 0,
            "judge_instructions": "Judge",
        }
    )
    assert rubric_contract.description == ""
    assert rubric_contract.require_evidence is True
    result = validate_judgment(
        '{"scores":{"first":30,"second":6},"reasoning":"Supported"}',
        _rubric(require_evidence=False),
    )
    assert result["evidence"] == []


@pytest.mark.parametrize(
    "raw",
    [
        '{"scores":{"first":NaN,"second":6},"reasoning":"ok","evidence":["x"]}',
        '{"scores":{"first":Infinity,"second":6},"reasoning":"ok","evidence":["x"]}',
    ],
)
def test_nonfinite_judge_numbers_fail_closed(raw: str) -> None:
    with pytest.raises(EvaluationLabError):
        validate_judgment(raw, _rubric())
