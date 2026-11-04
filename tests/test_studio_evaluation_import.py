from __future__ import annotations

import json

import pytest

from agentrix.studio.evaluation_import import (
    EvaluationImportError,
    parse_evaluation_dataset,
)


def test_csv_maps_supported_fields_and_generates_repeatable_ids() -> None:
    content = (
        "prompt,expected_output,reference_context,tags,rag_references\n"
        'What is 2+2?,"4",math,"[""arithmetic""]","[""doc-1""]"\n'
    )
    first = parse_evaluation_dataset(content, "csv")
    assert first == parse_evaluation_dataset(content, "csv")
    assert first == [
        {
            "case_id": "case-000001",
            "input": {"prompt": "What is 2+2?"},
            "expected_output": 4,
            "metadata": {
                "reference_context": "math",
                "tags": ["arithmetic"],
                "rag_references": ["doc-1"],
            },
        }
    ]


def test_jsonl_preserves_explicit_ids_and_nested_case_data() -> None:
    cases = parse_evaluation_dataset(
        '{"case_id":"stable-1","input":{"query":"q"},'
        '"expected_behavior":"cite","expected_output":{"text":"a"}}\n',
        "jsonl",
    )
    assert cases == [
        {
            "case_id": "stable-1",
            "input": {"query": "q"},
            "expected_output": {"text": "a"},
            "metadata": {"expected_behavior": "cite"},
        }
    ]


@pytest.mark.parametrize(
    ("content", "file_format", "code"),
    [
        ("case_id,prompt,prompt\na,x,x\n", "csv", "DUPLICATE_CSV_HEADER"),
        ('{"input":{"a":1,"a":2}}', "jsonl", "DUPLICATE_JSON_KEY"),
        ('{"prompt":"x","n":NaN}', "jsonl", "NONFINITE_JSON_NUMBER"),
        ('{"prompt":"x"', "jsonl", "MALFORMED_JSON"),
        ("case_id,input,prompt\na,{},x", "csv", "AMBIGUOUS_INPUT_FIELDS"),
        ("prompt,unknown\nx,y", "csv", "UNKNOWN_IMPORT_FIELD"),
        ("prompt\n\n", "csv", "EMPTY_CSV_ROW"),
        (
            '{"case_id":"same","prompt":"x"}\n{"case_id":"same","prompt":"y"}',
            "jsonl",
            "DUPLICATE_CASE_ID",
        ),
    ],
)
def test_invalid_imports_fail_with_codes(
    content: str, file_format: str, code: str
) -> None:
    with pytest.raises(EvaluationImportError, match=code):
        parse_evaluation_dataset(content, file_format)


def test_oversized_import_is_rejected_by_utf8_bytes() -> None:
    with pytest.raises(EvaluationImportError, match="IMPORT_TOO_LARGE"):
        parse_evaluation_dataset("x" * (512 * 1024 + 1), "jsonl")


def test_input_json_must_be_an_object() -> None:
    with pytest.raises(EvaluationImportError, match="INPUT_MUST_BE_OBJECT"):
        parse_evaluation_dataset('{"input":[1]}', "jsonl")


@pytest.mark.parametrize(
    "case_id",
    ["bad id", "bad/id", "x" * 129],
)
def test_import_rejects_case_ids_outside_persisted_contract(case_id: str) -> None:
    content = json.dumps({"case_id": case_id, "prompt": "hello"})
    with pytest.raises(EvaluationImportError, match="INVALID_CASE_ID"):
        parse_evaluation_dataset(content, "jsonl")
