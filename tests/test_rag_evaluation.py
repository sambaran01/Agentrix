from __future__ import annotations

from agentrix.evaluation.engine import evaluate_assertions
from agentrix.scenarios.models import Scenario


def _scenario(assertions: list[dict[str, object]]) -> Scenario:
    return Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "rag-evaluation-test",
            "agent": "rag-agent",
            "input": {},
            "simulation": {"initial_state": {}},
            "assertions": assertions,
        }
    )


def test_output_assertions_check_structured_answer_and_observed_citations() -> None:
    scenario = _scenario(
        assertions=[
            {"type": "final_output", "path": ["status"], "equals": "answered"},
            {
                "type": "citations_supported",
                "path": ["citations"],
                "require_citation": True,
            },
        ]
    )

    results = evaluate_assertions(
        scenario.assertions,
        {},
        (),
        (),
        output={"status": "answered", "citations": ["policy-v1"]},
        retrieved_document_ids=("policy-v1",),
    )

    assert [result.passed for result in results] == [True, True]
    assert results[1].evidence_document_ids == ("policy-v1",)


def test_unsupported_citation_fails_without_echoing_citation_value() -> None:
    scenario = _scenario(
        assertions=[
            {"type": "citations_supported", "path": ["citations"]},
        ]
    )

    result = evaluate_assertions(
        scenario.assertions,
        {},
        (),
        (),
        output={"citations": ["private-doc-id"]},
        retrieved_document_ids=("observed-doc-id",),
    )[0]

    assert not result.passed
    assert "private-doc-id" not in result.message
    assert result.observed == ["private-doc-id"]


def test_required_citation_and_insufficient_output_paths_fail_explicitly() -> None:
    scenario = _scenario(
        assertions=[
            {
                "type": "citations_supported",
                "path": ["citations"],
                "require_citation": True,
            },
            {
                "type": "final_output",
                "path": ["decision"],
                "equals": "insufficient_evidence",
            },
        ]
    )

    results = evaluate_assertions(
        scenario.assertions,
        {},
        (),
        (),
        output={"citations": [], "decision": "insufficient_evidence"},
        retrieved_document_ids=(),
    )

    assert [result.passed for result in results] == [False, True]
