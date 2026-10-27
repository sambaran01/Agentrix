from __future__ import annotations

import asyncio
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentrix import (
    Agentrix,
    ExecutionContext,
    FixtureRetriever,
    RetrievalRequest,
    read_recording,
)
from agentrix.examples.langgraph_support_policy_rag import (
    create_policy_rag_worker_registry,
    register_langgraph_support_policy_rag,
)
from agentrix.managed.models import RetrievalDocument, RetrievalResponse
from agentrix.rag.embeddings import (
    DeterministicFakeEmbeddings,
    EmbeddingContractError,
    validate_embedding,
)
from agentrix.rag.evaluation import (
    AnswerEvaluationSpec,
    evaluate_answer,
    evaluate_retrieval,
)
from agentrix.rag.reports import (
    compare_rag_evidence,
    read_rag_report,
    write_rag_report,
)
from agentrix.scenarios import Scenario


def test_embedding_fake_is_repeatable_and_has_explicit_profile() -> None:
    provider = DeterministicFakeEmbeddings(dimension=16, model_id="fake-v1")

    first = provider.embed_query("refund terms")
    second = provider.embed_query("refund terms")

    assert first == second
    assert len(first) == 16
    assert provider.model_id == "fake-v1"
    assert provider.dimension == 16


def test_embedding_validation_rejects_non_finite_and_wrong_dimensions() -> None:
    with pytest.raises(ValueError, match="dimension"):
        validate_embedding((0.1, 0.2), dimension=3)
    with pytest.raises(ValueError, match="finite"):
        validate_embedding((math.inf, 0.0), dimension=2)
    with pytest.raises(ValueError, match="finite"):
        validate_embedding((True, 0.0), dimension=2)


def test_retrieval_metrics_use_first_duplicate_and_unjudged_policy() -> None:
    result = evaluate_retrieval(
        ranked_document_ids=("relevant", "relevant", "unjudged", "other"),
        relevance={"relevant": 2, "other": 0},
        k=3,
    )

    assert result.ranked_unique_document_ids == (
        "relevant",
        "unjudged",
        "other",
    )
    assert result.duplicate_count == 1
    assert result.unjudged_document_ids == ("unjudged",)
    assert result.recall_at_k == 1.0
    assert result.precision_at_k == pytest.approx(1 / 3)
    assert result.hit_rate_at_k == 1.0
    assert result.mean_reciprocal_rank == 1.0
    assert result.ndcg_at_k == 1.0


def test_retrieval_metrics_empty_results_are_zero_and_deterministic() -> None:
    result = evaluate_retrieval(ranked_document_ids=(), relevance={"expected": 1}, k=5)

    assert result.recall_at_k == 0.0
    assert result.precision_at_k == 0.0
    assert result.hit_rate_at_k == 0.0
    assert result.mean_reciprocal_rank == 0.0
    assert result.ndcg_at_k == 0.0


def test_retrieval_metrics_bound_untrusted_identifiers() -> None:
    with pytest.raises(ValueError, match="256-byte"):
        evaluate_retrieval(
            ranked_document_ids=("x" * 257,), relevance={"relevant": 1}, k=1
        )


def test_answer_checks_citations_facts_schema_and_abstention() -> None:
    evidence = (
        RetrievalDocument(
            document_id="policy-current",
            content="Orders can be refunded within 30 days.",
        ),
    )
    spec = AnswerEvaluationSpec(
        required_fields=("decision", "citations"),
        required_citations=True,
        required_facts=("30 days",),
        forbidden_claims=("90 days",),
    )

    passed = evaluate_answer(
        {"decision": "eligible within 30 days", "citations": ["policy-current"]},
        evidence,
        spec,
    )
    failed = evaluate_answer(
        {"decision": "eligible within 90 days", "citations": ["invented"]},
        evidence,
        spec,
    )

    assert passed.passed
    assert {check.name for check in passed.checks} == {
        "answer_schema",
        "required_citations",
        "supported_citations",
        "citation_coverage",
        "required_facts",
        "forbidden_claims",
        "abstention",
        "fixture_contradictions",
    }
    assert not failed.passed
    assert not next(
        check for check in failed.checks if check.name == "supported_citations"
    ).passed
    assert not next(
        check for check in failed.checks if check.name == "forbidden_claims"
    ).passed


def test_forbidden_claim_alone_is_not_observed_as_a_fixture_contradiction() -> None:
    result = evaluate_answer(
        {"answer": "A refund is available within 90 days.", "citations": []},
        (),
        AnswerEvaluationSpec(
            forbidden_claims=("90 days",),
            contradictory_facts=("90 days",),
            required_facts=("30 days",),
        ),
    )

    forbidden = next(
        check for check in result.checks if check.name == "forbidden_claims"
    )
    contradiction = next(
        check for check in result.checks if check.name == "fixture_contradictions"
    )
    assert forbidden.status == "FAIL"
    assert contradiction.status == "UNAVAILABLE"
    assert contradiction.observed_count == 0


def test_fixture_contradiction_requires_a_retrieved_counterfact_anchor() -> None:
    result = evaluate_answer(
        {"answer": "A refund is available within 90 days.", "citations": []},
        (RetrievalDocument(document_id="policy-a", content="Refunds within 30 days."),),
        AnswerEvaluationSpec(
            contradictory_facts=("90 days",),
            required_facts=("30 days",),
        ),
    )

    contradiction = next(
        check for check in result.checks if check.name == "fixture_contradictions"
    )
    assert contradiction.status == "FAIL"
    assert contradiction.observed_count == 1


def test_fixture_contradiction_does_not_join_counterfacts_across_documents() -> None:
    result = evaluate_answer(
        {"answer": "A refund is available within 90 days.", "citations": []},
        (
            RetrievalDocument(document_id="policy-a", content="Refunds within 30"),
            RetrievalDocument(document_id="policy-b", content="days total."),
        ),
        AnswerEvaluationSpec(
            contradictory_facts=("90 days",),
            required_facts=("30 days",),
        ),
    )

    contradiction = next(
        check for check in result.checks if check.name == "fixture_contradictions"
    )
    assert contradiction.status == "UNAVAILABLE"
    assert contradiction.observed_count == 0


def test_answer_evaluation_bounds_untrusted_answer_payloads() -> None:
    with pytest.raises(ValueError, match="size limit"):
        evaluate_answer(
            {"answer": "x" * (256 * 1024 + 1)},
            (),
            AnswerEvaluationSpec(),
        )


def test_answer_expected_abstention_does_not_claim_semantic_proof() -> None:
    result = evaluate_answer(
        {"decision": "insufficient_evidence", "citations": []},
        (),
        AnswerEvaluationSpec(
            required_fields=("decision", "citations"), expected_abstention=True
        ),
    )

    assert result.passed
    assert result.evidence_scope == "deterministic_fixture_checks"


def test_answer_citation_ids_match_exactly_and_do_not_satisfy_answer_facts() -> None:
    result = evaluate_answer(
        {"answer": "No policy facts were stated.", "citations": ["policy-a-v10"]},
        (RetrievalDocument(document_id="policy-a-v1", content="30 days"),),
        AnswerEvaluationSpec(
            required_fields=("answer", "citations"),
            expected_citation_ids=("policy-a-v1",),
            required_facts=("policy-a-v10",),
        ),
    )

    assert not result.passed
    assert (
        next(
            check for check in result.checks if check.name == "citation_coverage"
        ).status
        == "FAIL"
    )
    assert (
        next(check for check in result.checks if check.name == "required_facts").status
        == "FAIL"
    )


def test_retrieval_request_rejects_bad_filter_and_embedding() -> None:
    with pytest.raises(ValidationError):
        RetrievalRequest(query="policy", query_embedding=(float("nan"),))
    with pytest.raises(ValidationError):
        RetrievalRequest(query="policy", metadata_filter={"bad": object()})


def test_fault_behavior_cannot_be_repeated_as_a_transform() -> None:
    with pytest.raises(ValidationError, match="must not be repeated"):
        Scenario.model_validate(
            {
                "schema_version": 1,
                "id": "duplicate-retrieval-fault",
                "agent": "retrieval-agent",
                "input": {},
                "simulation": {
                    "initial_state": {},
                    "faults": [
                        {
                            "target_type": "retriever",
                            "target": "policies",
                            "occurrence": 1,
                            "behavior": "duplicate_documents",
                            "transforms": ["duplicate_documents"],
                        }
                    ],
                },
                "assertions": [
                    {"type": "final_output", "path": ["ok"], "equals": True}
                ],
            }
        )


def test_retrieval_and_embedding_text_are_bounded() -> None:
    with pytest.raises(ValidationError, match="at most|size"):
        RetrievalRequest(query="x" * (256 * 1024 + 1))
    with pytest.raises(EmbeddingContractError, match="size"):
        DeterministicFakeEmbeddings().embed_query("x" * (256 * 1024 + 1))


def test_managed_retrieval_faults_are_recorded_and_replayed_without_handler_calls(
    tmp_path: Path,
) -> None:
    calls = 0

    class CountingRetriever:
        async def search(self, request: RetrievalRequest, /) -> RetrievalResponse:
            nonlocal calls
            calls += 1
            return await FixtureRetriever(
                (
                    RetrievalDocument(
                        document_id="refund-a", content="Refund window is 30 days."
                    ),
                    RetrievalDocument(
                        document_id="refund-b", content="Refunds require an order."
                    ),
                    RetrievalDocument(
                        document_id="shipping-c", content="Shipping takes five days."
                    ),
                )
            ).search(request)

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        del input_data
        result = await context.retrievers.search(
            "policies", RetrievalRequest(query="refund", top_k=3)
        )
        return {
            "document_ids": [document.document_id for document in result.documents],
            "faults": list(result.injected_faults),
        }

    scenario = Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "retrieval-fault-recording",
            "agent": "retrieval-agent",
            "input": {},
            "simulation": {
                "initial_state": {},
                "faults": [
                    {
                        "target_type": "retriever",
                        "target": "policies",
                        "occurrence": 1,
                        "behavior": "result_reordering",
                        "transforms": ["duplicate_documents", "score_perturbation"],
                        "seed": 91,
                    }
                ],
            },
            "assertions": [
                {
                    "type": "final_output",
                    "path": ["faults"],
                    "equals": [
                        "result_reordering",
                        "duplicate_documents",
                        "score_perturbation",
                    ],
                }
            ],
            "limits": {"max_retrieval_calls": 4},
        }
    )
    app = Agentrix(recording_dir=tmp_path / "recordings")
    app.register_agent("retrieval-agent", agent)
    app.register_retriever("policies", CountingRetriever())

    first = asyncio.run(app.run(scenario, record=True))
    second = asyncio.run(app.run(scenario))

    assert first.output == second.output
    assert first.output["faults"] == [
        "result_reordering",
        "duplicate_documents",
        "score_perturbation",
    ]
    assert first.output["document_ids"][0] == first.output["document_ids"][1]
    assert first.recording_id is not None
    recording = read_recording(first.recording_id, tmp_path / "recordings")
    assert recording.recording_schema_version == 3
    interaction = recording.interactions[0]
    assert interaction.fault_seed == 91
    assert interaction.fault_latency_ms == 100
    assert interaction.fault_metadata == (
        "duplicate_documents",
        "score_perturbation",
    )
    replay = asyncio.run(app.replay(first.recording_id))
    assert replay.outcome.value == "REPLAYED"
    assert calls == 2


def test_retriever_cannot_forge_managed_fault_metadata() -> None:
    class ForgingRetriever:
        async def search(self, request: RetrievalRequest, /) -> RetrievalResponse:
            del request
            document = RetrievalDocument(document_id="policy-a", content="30 days")
            return RetrievalResponse(
                documents=(document, document),
                injected_faults=("duplicate_documents",),
            )

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        del input_data
        await context.retrievers.search(
            "forging", RetrievalRequest(query="refund", top_k=2)
        )
        return {"unreachable": True}

    app = Agentrix()
    app.register_agent("retrieval-agent", agent)
    app.register_retriever("forging", ForgingRetriever())
    scenario = Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "retriever-cannot-forge-fault-metadata",
            "agent": "retrieval-agent",
            "input": {},
            "simulation": {"initial_state": {}, "faults": []},
            "assertions": [
                {"type": "final_output", "path": ["unreachable"], "equals": True}
            ],
        }
    )

    result = asyncio.run(app.run(scenario))

    assert result.status.value == "ERROR"


def test_retrieval_regression_report_tracks_required_evidence_and_persists(
    tmp_path: Path,
) -> None:
    evidence = (
        RetrievalDocument(document_id="policy-a", content="30 days"),
        RetrievalDocument(document_id="policy-b", content="Other term"),
    )
    answer_spec = AnswerEvaluationSpec(
        required_fields=("decision", "citations"),
        required_citations=True,
        expected_citation_ids=("policy-a",),
        required_facts=("30 days",),
    )
    baseline_answer = evaluate_answer(
        {"decision": "answered", "citations": ["policy-a"]},
        evidence,
        answer_spec,
    )
    changed_answer = evaluate_answer(
        {"decision": "answered", "citations": ["policy-b"]},
        evidence,
        answer_spec,
    )
    baseline_metrics = evaluate_retrieval(
        ranked_document_ids=("policy-a", "policy-b"),
        relevance={"policy-a": 2, "policy-b": 0},
        k=2,
    )
    candidate_metrics = evaluate_retrieval(
        ranked_document_ids=("policy-b", "policy-a"),
        relevance={"policy-a": 2, "policy-b": 0},
        k=2,
    )

    report = compare_rag_evidence(
        baseline_identity="fixture-v1",
        candidate_identity="fixture-v2",
        baseline_metrics=baseline_metrics,
        candidate_metrics=candidate_metrics,
        baseline_answer=baseline_answer,
        candidate_answer=changed_answer,
    )

    assert report.status == "REGRESSION"
    assert report.comparisons[0].status == "DIFFERENT"
    assert report.comparisons[2].status == "DIFFERENT"
    saved_path = write_rag_report(report, tmp_path / "reports")
    loaded = read_rag_report(report.report_id, tmp_path / "reports")
    assert saved_path.name == "report.json"
    assert loaded == report
    assert "30 days" not in saved_path.read_text(encoding="utf-8")


def test_rag_regression_reports_missing_candidate_check_as_unavailable() -> None:
    evidence = (RetrievalDocument(document_id="policy-a", content="30 days"),)
    baseline = evaluate_answer(
        {"decision": "answered", "citations": ["policy-a"]},
        evidence,
        AnswerEvaluationSpec(required_citations=True),
    )
    candidate = baseline.model_copy(
        update={
            "checks": tuple(
                check
                for check in baseline.checks
                if check.name != "supported_citations"
            )
        }
    )
    metrics = evaluate_retrieval(
        ranked_document_ids=("policy-a",), relevance={"policy-a": 1}, k=1
    )

    report = compare_rag_evidence(
        baseline_identity="baseline",
        candidate_identity="candidate",
        baseline_metrics=metrics,
        candidate_metrics=metrics,
        baseline_answer=baseline,
        candidate_answer=candidate,
    )

    assert report.status == "UNAVAILABLE"
    assert report.comparisons[2].status == "UNAVAILABLE"


def test_required_unavailable_rag_evidence_never_matches() -> None:
    report = compare_rag_evidence(
        baseline_identity="baseline",
        candidate_identity="candidate",
        baseline_metrics=None,
        candidate_metrics=None,
        baseline_answer=None,
        candidate_answer=None,
    )

    assert report.status == "UNAVAILABLE"


def test_langgraph_rag_uses_managed_boundaries_and_abstains_on_empty_evidence(
    tmp_path: Path,
) -> None:
    pytest.importorskip("langgraph", reason="requires agentrix[langgraph]")
    app = Agentrix(recording_dir=tmp_path / "recordings")
    register_langgraph_support_policy_rag(app)
    healthy_scenario = Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "langgraph-rag-healthy",
            "agent": "langgraph-support-policy-rag",
            "input": {
                "query": "Can an unopened item be refunded under current policy?"
            },
            "simulation": {"initial_state": {}, "faults": []},
            "assertions": [
                {
                    "type": "final_output",
                    "path": ["citation_valid"],
                    "equals": True,
                }
            ],
        }
    )
    healthy = asyncio.run(app.run(healthy_scenario, record=True))
    assert healthy.output["decision"] == "answered"
    assert healthy.output["citation_valid"] is True
    assert healthy.recording_id is not None
    recording = read_recording(healthy.recording_id, tmp_path / "recordings")
    assert [item.boundary_type for item in recording.interactions] == [
        "retriever",
        "model",
    ]
    replay = asyncio.run(app.replay(healthy.recording_id))
    assert replay.outcome.value == "REPLAYED"

    abstain_scenario = Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "langgraph-rag-empty",
            "agent": "langgraph-support-policy-rag",
            "input": {"query": "refund policy"},
            "simulation": {
                "initial_state": {},
                "faults": [
                    {
                        "target_type": "retriever",
                        "target": "support-policy-corpus",
                        "occurrence": 1,
                        "behavior": "empty_results",
                    }
                ],
            },
            "assertions": [
                {
                    "type": "final_output",
                    "path": ["decision"],
                    "equals": "insufficient_evidence",
                }
            ],
        }
    )
    abstained = asyncio.run(app.run(abstain_scenario))
    assert abstained.output["decision"] == "insufficient_evidence"
    assert abstained.output["citations"] == []


def test_langchain_retriever_wrapper_uses_managed_capture(tmp_path: Path) -> None:
    pytest.importorskip("langchain_core.retrievers")
    from agentrix.integrations.langchain_retrieval import (
        make_agentrix_langchain_retriever,
    )

    async def agent(input_data: dict[str, object], context: ExecutionContext):
        del input_data
        retriever = make_agentrix_langchain_retriever(context, "policies", top_k=1)
        documents = await retriever.ainvoke("refund policy")
        return {
            "document_ids": [
                document.metadata["agentrix_document_id"] for document in documents
            ]
        }

    app = Agentrix(recording_dir=tmp_path / "recordings")
    app.register_agent("langchain-retrieval", agent)
    app.register_retriever(
        "policies",
        FixtureRetriever(
            (RetrievalDocument(document_id="policy-a", content="30 days"),)
        ),
    )
    scenario = Scenario.model_validate(
        {
            "schema_version": 1,
            "id": "langchain-managed-retrieval",
            "agent": "langchain-retrieval",
            "input": {},
            "simulation": {"initial_state": {}, "faults": []},
            "assertions": [
                {
                    "type": "final_output",
                    "path": ["document_ids"],
                    "equals": ["policy-a"],
                }
            ],
        }
    )

    result = asyncio.run(app.run(scenario, record=True))

    assert result.output["document_ids"] == ["policy-a"]
    assert result.recording_id is not None
    recording = read_recording(result.recording_id, tmp_path / "recordings")
    assert len(recording.interactions) == 1
    assert recording.interactions[0].boundary_type == "retriever"


def test_support_policy_graph_executes_inside_python_worker_handler() -> None:
    pytest.importorskip("langgraph", reason="requires agentrix[langgraph]")
    registry = create_policy_rag_worker_registry()
    try:
        result = asyncio.run(
            registry.execute(
                "python.langgraph.support-policy-rag",
                {"query": "Can an unopened item be refunded?"},
                _worker_context(),
            )
        )
    finally:
        registry.close()

    assert result["decision"] == "answered"
    assert result["citation_valid"] is True


def _worker_context():
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from agentrix.worker.registry import WorkerExecutionContext

    now = datetime.now(UTC)
    return WorkerExecutionContext(
        workflow_id=uuid4(),
        step_id=uuid4(),
        attempt_id=uuid4(),
        attempt_number=1,
        fencing_token=1,
        operation_id=uuid4(),
        lease_expires_at=now + timedelta(minutes=1),
        execution_deadline_at=now + timedelta(minutes=1),
        worker_id=uuid4(),
        has_input=True,
        cancellation=asyncio.Event(),
    )
