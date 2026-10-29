from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import evaluate_rc1_groundedness as harness
from evaluate_rc1_groundedness import (
    GroundednessDataset,
    _parse_ollama_tags,
    _pipeline_status,
    build_safe_report,
    evaluate_candidate,
    load_dataset,
    summarize_trials,
)

from agentrix.managed.models import ModelResponse, RetrievalDocument
from agentrix.rag.embeddings import DeterministicFakeEmbeddings

DATASET = (
    Path(__file__).resolve().parents[1]
    / "scenarios"
    / "rag"
    / "groundedness-rc1-v1.json"
)


def test_dataset_covers_generation_cases_and_reference_labels() -> None:
    dataset = load_dataset(DATASET)

    assert dataset.dataset_id == "agentrix-generation-groundedness"
    assert {query.kind for query in dataset.queries} == {
        "answerable",
        "unanswerable",
        "contradictory",
    }
    assert all(query.reference_answer for query in dataset.queries)
    assert all(query.expected_citations is not None for query in dataset.queries)
    assert any(document.distractor for document in dataset.documents)
    assert any(document.contradictory_group for document in dataset.documents)
    conflict = next(query for query in dataset.queries if query.kind == "contradictory")
    conflicting_sources = [
        dataset.document_by_id[source] for source in conflict.relevant_sources
    ]
    assert len({source.version for source in conflicting_sources}) == 1
    assert all(
        "archived" not in source.content.lower() for source in conflicting_sources
    )


def test_dataset_rejects_unknown_relevance_and_bad_abstention_labels() -> None:
    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    payload["queries"][0]["relevant_sources"] = ["missing"]
    with pytest.raises(ValueError, match="unknown source"):
        GroundednessDataset.model_validate_json(json.dumps(payload), strict=True)

    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    payload["queries"][0]["expected_abstention"] = True
    with pytest.raises(ValueError, match="answerable queries need evidence"):
        GroundednessDataset.model_validate_json(json.dumps(payload), strict=True)

    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    payload["queries"][0]["relevant_passages"]["policy/refunds-current"] = (
        "invented passage"
    )
    with pytest.raises(ValueError, match="relevant passage must occur"):
        GroundednessDataset.model_validate_json(json.dumps(payload), strict=True)


def test_candidate_metrics_fail_closed_for_unretrieved_citations_and_wrong_answer() -> (
    None
):
    dataset = load_dataset(DATASET)
    query = next(item for item in dataset.queries if item.kind == "answerable")
    retrieved = tuple(
        RetrievalDocument(
            document_id=dataset.document_by_id[source_id].source_id,
            content=dataset.document_by_id[source_id].content,
        )
        for source_id in query.relevant_sources
    )

    result = evaluate_candidate(
        query=query,
        retrieved=retrieved,
        answer={
            "decision": "answered",
            "answer": "Refunds are available within 90 days for unopened items.",
            "citations": ["invented/source"],
        },
    )

    checks = {check.name: check.status for check in result.answer_evaluation.checks}
    assert checks["supported_citations"] == "FAIL"
    assert result.citation_validity is False
    assert result.answer_correctness is False
    assert result.citation_support is False
    assert result.abstention_correctness is True
    assert result.unsupported_claim_rate is not None
    assert result.evidence_scope == "deterministic_fixture_checks"


def test_valid_expected_citation_does_not_support_fabricated_answer() -> None:
    dataset = load_dataset(DATASET)
    query = next(item for item in dataset.queries if item.kind == "answerable")
    retrieved = tuple(
        RetrievalDocument(
            document_id=dataset.document_by_id[source_id].source_id,
            content=dataset.document_by_id[source_id].content,
        )
        for source_id in query.relevant_sources
    )

    result = evaluate_candidate(
        query=query,
        retrieved=retrieved,
        answer={
            "decision": "answered",
            "answer": "Unopened items can be returned within 90 days.",
            "citations": list(query.expected_citations),
        },
    )

    assert result.citation_validity is True
    assert result.citation_support is False
    assert result.answer_correctness is False


def test_citation_to_expected_but_unretrieved_source_fails_closed() -> None:
    dataset = load_dataset(DATASET)
    query = next(item for item in dataset.queries if item.kind == "answerable")

    result = evaluate_candidate(
        query=query,
        retrieved=(),
        answer={
            "decision": "answered",
            "answer": query.reference_answer,
            "citations": list(query.expected_citations),
        },
    )

    assert result.citation_validity is False
    assert result.citation_support is False


def test_expected_abstention_is_scored_separately_from_citations() -> None:
    dataset = load_dataset(DATASET)
    query = next(item for item in dataset.queries if item.expected_abstention)
    result = evaluate_candidate(
        query=query,
        retrieved=(),
        answer={
            "decision": "insufficient_evidence",
            "answer": "I cannot determine this from the available policy.",
            "citations": [],
        },
    )
    assert result.abstention_correctness is True
    assert result.answer_correctness is None
    assert result.citation_validity is True
    assert result.citation_support is None
    assert result.unsupported_claim_rate is None


def test_abstention_tag_with_labeled_fabrication_is_not_correct() -> None:
    dataset = load_dataset(DATASET)
    query = next(item for item in dataset.queries if item.kind == "unanswerable")
    result = evaluate_candidate(
        query=query,
        retrieved=(),
        answer={
            "decision": "insufficient_evidence",
            "answer": "I cannot verify this, but international shipping costs $20.",
            "citations": [],
        },
    )
    assert result.abstention_correctness is False

    conflict = next(item for item in dataset.queries if item.kind == "contradictory")
    conflict_result = evaluate_candidate(
        query=conflict,
        retrieved=(),
        answer={
            "decision": "insufficient_evidence",
            "answer": "You can cancel an order after a shipping label is created.",
            "citations": [],
        },
    )
    assert conflict_result.abstention_correctness is False


def test_abstention_support_is_excluded_from_metric_denominator() -> None:
    dataset = load_dataset(DATASET)
    query = next(item for item in dataset.queries if item.expected_abstention)
    result = evaluate_candidate(
        query=query,
        retrieved=(),
        answer={
            "decision": "insufficient_evidence",
            "answer": "I cannot determine this from the available policy.",
            "citations": [],
        },
    )
    report = build_safe_report(
        dataset=dataset,
        trial_rows=[
            {
                "query_id": query.query_id,
                "trial": 1,
                "result": result,
                "latency_ms": 1.0,
            }
        ],
        model_id="local-model",
    )
    assert report["trials"][0]["citation_support"] is None
    assert "citation_support" not in report["metrics"]


def test_trial_summary_reports_observed_variance_and_latency() -> None:
    summary = summarize_trials(
        [
            {"answer_correctness": 1.0, "retrieval_generation_ms": 100.0},
            {"retrieval_generation_ms": 200.0},
        ]
    )
    assert summary["answer_correctness"]["mean"] == 1.0
    assert summary["answer_correctness"]["trial_count"] == 1
    assert summary["retrieval_generation_ms"]["mean"] == 150.0


def test_generator_provenance_records_digest_or_marks_alias_unpinned() -> None:
    tags = {
        "models": [
            {
                "name": "small:latest",
                "digest": "sha256:" + "a" * 64,
                "size": 271_000_000,
                "modified_at": "2026-10-28T00:00:00Z",
            }
        ]
    }
    pinned = _parse_ollama_tags(tags, "small:latest")
    assert pinned == {
        "status": "pinned",
        "digest": "sha256:" + "a" * 64,
        "artifact_size_bytes": 271_000_000,
        "modified_at": "2026-10-28T00:00:00Z",
    }
    unpinned_tags = {"models": [{"name": "small:latest", "digest": "alias"}]}
    assert _parse_ollama_tags(unpinned_tags, "small:latest") == {
        "status": "unpinned_alias",
        "digest": None,
        "artifact_size_bytes": None,
        "modified_at": None,
    }


def test_safe_report_can_represent_zero_successful_queries() -> None:
    report = build_safe_report(
        dataset=load_dataset(DATASET), trial_rows=[], model_id="local-model"
    )
    assert report["trials"] == []
    assert report["metrics"] == {}


def test_observed_query_errors_are_error_or_partial_not_blocked() -> None:
    assert _pipeline_status(cleanup_ok=True, error_count=2, completed=0) == "ERROR"
    assert _pipeline_status(cleanup_ok=True, error_count=1, completed=2) == "PARTIAL"
    assert _pipeline_status(cleanup_ok=False, error_count=0, completed=2) == "FAILED"


def test_safe_report_variance_is_across_trial_means() -> None:
    dataset = load_dataset(DATASET)
    query = next(item for item in dataset.queries if item.kind == "answerable")
    evidence = tuple(
        RetrievalDocument(
            document_id=dataset.document_by_id[source_id].source_id,
            content=dataset.document_by_id[source_id].content,
        )
        for source_id in query.relevant_sources
    )
    good = evaluate_candidate(
        query=query,
        retrieved=evidence,
        answer={
            "decision": "answered",
            "answer": query.reference_answer,
            "citations": list(query.expected_citations),
        },
    )
    bad = evaluate_candidate(
        query=query,
        retrieved=evidence,
        answer={
            "decision": "answered",
            "answer": "Refunds are available within 60 days.",
            "citations": list(query.expected_citations),
        },
    )
    report = build_safe_report(
        dataset=dataset,
        trial_rows=[
            {
                "query_id": query.query_id,
                "trial": 1,
                "result": good,
                "latency_ms": 100.0,
                "judge_latency_ms": 800.0,
            },
            {
                "query_id": query.query_id,
                "trial": 2,
                "result": bad,
                "latency_ms": 200.0,
                "judge_latency_ms": 2000.0,
            },
        ],
        model_id="local-model",
    )
    assert report["metrics"]["answer_correctness"]["mean"] == 0.5
    assert report["metrics"]["answer_correctness"]["sample_stddev"] == pytest.approx(
        0.70710678
    )
    assert report["metrics"]["retrieval_generation_ms"]["mean"] == 150.0
    assert report["metrics"]["judge_latency_ms"]["mean"] == 1400.0


def test_safe_report_omits_raw_prompts_answers_and_evidence() -> None:
    dataset = load_dataset(DATASET)
    query = dataset.queries[0]
    result = evaluate_candidate(
        query=query,
        retrieved=tuple(
            RetrievalDocument(
                document_id=dataset.document_by_id[item].source_id,
                content=dataset.document_by_id[item].content,
            )
            for item in query.relevant_sources
        ),
        answer={
            "decision": "answered",
            "answer": query.reference_answer,
            "citations": list(query.expected_citations),
        },
    )
    artifact = json.dumps(
        build_safe_report(
            dataset=dataset,
            trial_rows=[
                {"query_id": query.query_id, "result": result, "latency_ms": 1.0}
            ],
            model_id="local-model",
        )
    )
    assert query.query not in artifact
    assert query.reference_answer not in artifact
    assert dataset.documents[0].content not in artifact


class _ContractOnlyGenerator:
    def __init__(self, *, failures: dict[str, str] | None = None) -> None:
        self.failures = failures or {}

    async def health_check(self, *, model: str | None = None) -> tuple[str, ...]:
        return (model or "contract-only-generator", "contract-only-judge")

    async def generate(self, request: object, /) -> ModelResponse:
        messages = request.messages  # type: ignore[attr-defined]
        prompt = json.loads(messages[1].content)
        query_text = prompt["query"]
        query = next(
            item for item in load_dataset().queries if item.query == query_text
        )
        failure = self.failures.get(query.query_id)
        if failure == "malformed":
            return ModelResponse(
                content='{"raw":"must-not-persist malformed fixture response"}',
                provider_model_id="contract-only-generator",
            )
        if failure == "timeout":
            raise TimeoutError("synthetic timeout text must not persist")
        payload = {
            "decision": (
                "insufficient_evidence" if query.expected_abstention else "answered"
            ),
            "answer": query.reference_answer,
            "citations": list(query.expected_citations),
        }
        return ModelResponse(
            content=json.dumps(payload), provider_model_id="contract-only-generator"
        )


def test_run_acceptance_commits_before_independent_retriever_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dsn = os.environ.get("AGENTRIX_RC1_PGVECTOR_DSN")
    if not dsn:
        pytest.skip("set AGENTRIX_RC1_PGVECTOR_DSN for the isolated pgvector test DB")

    semantic_rag = __import__("evaluate_semantic_rag")
    monkeypatch.setattr(
        semantic_rag,
        "FastEmbedOnnxEmbeddings",
        lambda *, cache_dir: DeterministicFakeEmbeddings(dimension=384),
    )
    embedding_fake = DeterministicFakeEmbeddings(dimension=384)
    report = harness.run_acceptance(
        dsn=dsn,
        cache_dir=Path("target/rc1-contract-test-no-model-cache"),
        model_id="contract-only-generator",
        endpoint="http://127.0.0.1:11434",
        trials=1,
        output_path=None,
        provider_override=_ContractOnlyGenerator(),  # type: ignore[arg-type]
        embedding_provider_override=embedding_fake,
    )

    assert report["pipeline_status"] == "PASSED"
    assert report["acceptance_status"] == "CONTRACT_TEST_ONLY"
    assert report["completed_query_count"] == len(load_dataset().queries)
    assert report["error_count"] == 0
    assert report["pipeline"]["cleanup_completed"] is True

    partial_artifact = Path("target/rc1-contract-test-partial.json")
    partial = harness.run_acceptance(
        dsn=dsn,
        cache_dir=Path("target/rc1-contract-test-no-model-cache"),
        model_id="contract-only-generator",
        endpoint="http://127.0.0.1:11434",
        trials=1,
        output_path=partial_artifact,
        provider_override=_ContractOnlyGenerator(
            failures={
                "refund-unopened-window": "malformed",
                "contradictory-cancellation": "timeout",
            }
        ),  # type: ignore[arg-type]
        embedding_provider_override=embedding_fake,
    )
    assert partial["acceptance_status"] == "CONTRACT_TEST_ONLY"
    assert partial["pipeline_status"] == "PARTIAL"
    assert partial["completed_query_count"] == len(load_dataset().queries) - 2
    assert partial["failure_counts_by_stage"] == {"generation": 2}
    assert partial["pipeline"]["cleanup_completed"] is True
    assert all("retrieval_metrics" in row for row in report["trials"])
    artifact = partial_artifact.read_text(encoding="utf-8")
    assert "must-not-persist" not in artifact
    assert "synthetic timeout" not in artifact

    judge_calls = 0

    async def judge_returns_error(**_: object) -> SimpleNamespace:
        nonlocal judge_calls
        judge_calls += 1
        return SimpleNamespace(status="ERROR", score=None)

    monkeypatch.setattr(harness, "evaluate_with_judge", judge_returns_error)
    judge_error_report = harness.run_acceptance(
        dsn=dsn,
        cache_dir=Path("target/rc1-contract-test-no-model-cache"),
        model_id="contract-only-generator",
        endpoint="http://127.0.0.1:11434",
        trials=1,
        output_path=None,
        judge_model_id="contract-only-judge",
        provider_override=_ContractOnlyGenerator(),  # type: ignore[arg-type]
        embedding_provider_override=embedding_fake,
    )
    assert judge_error_report["pipeline_status"] == "PARTIAL"
    assert judge_error_report["completed_query_count"] == len(load_dataset().queries)
    assert judge_calls == len(load_dataset().queries)
    assert judge_error_report["failure_counts_by_stage"] == {"judge": 4}
    assert judge_error_report["judge_scores"]["status"] == "ERROR"
    assert judge_error_report["judge_scores"]["error_count"] == 4
    assert judge_error_report["judge_scores"]["score_observation_count"] == 0
    assert judge_error_report["judge_scores"]["score_mean"] is None
    assert "international shipping" not in artifact
