from __future__ import annotations

from pathlib import Path

import pytest

from agentrix.evaluation.campaign_c import dataset_sha256, load_campaign_dataset
from agentrix.evaluation.campaign_scheduling import (
    CAMPAIGN_PROMPTS,
    CampaignCaseCheckpointStore,
    build_campaign_messages,
    next_development_batch,
    next_resumable_development_batch,
    plan_live_batch,
)
from agentrix.managed.models import RetrievalDocument
from agentrix.managed.rate_limits import RateLimitSnapshot


def test_batch_plan_caps_pilot_and_reserves_prompt_plus_output() -> None:
    dataset = load_campaign_dataset()
    selected = next_development_batch(dataset, completed_case_ids=())
    plan = plan_live_batch(
        dataset,
        selected[:3],
        RateLimitSnapshot(0, 0, 0, 0, None, 0),
    )
    assert len(selected) == 5
    assert len(plan.case_ids) == 3
    assert plan.requires_explicit_approval
    assert not plan.local_budget_is_provider_quota
    assert plan.maximum_reserved_tokens == (
        plan.estimated_input_tokens + plan.reserved_output_tokens
    )
    assert plan.reserved_output_tokens == 3 * 512
    with pytest.raises(ValueError, match="tokens/minute"):
        plan_live_batch(
            dataset,
            selected[:4],
            RateLimitSnapshot(0, 0, 0, 0, None, 0),
        )
    provider_constrained = RateLimitSnapshot(
        0,
        0,
        0,
        0,
        None,
        0,
        provider_requests_remaining=10,
        provider_tokens_remaining=3_000,
        provider_requests_limit=50,
        provider_tokens_limit=3_990,
    )
    with pytest.raises(ValueError, match="reported remaining tokens"):
        plan_live_batch(dataset, selected[:3], provider_constrained)
    assert plan.prompt_variant == "groundedness_v1"


def test_batch_preflight_can_reserve_actual_retrieved_context() -> None:
    dataset = load_campaign_dataset()
    case = next(item for item in dataset.cases if item.case_id == "str-001")
    source_documents = {item.document_id: item for item in dataset.documents}
    source_to_context = [
        RetrievalDocument(
            document_id=f"chunk-{source_id}",
            content=source_documents[source_id].content,
            metadata={"agentrix_source_id": source_id},
        )
        for source_id in list(source_documents)[:10]
    ]
    contexts = {case.case_id: tuple(source_to_context)}
    plan = plan_live_batch(
        dataset,
        (case.case_id,),
        RateLimitSnapshot(0, 0, 0, 0, None, 0),
        retrieved_contexts=contexts,
    )
    one_passage = plan_live_batch(
        dataset,
        (case.case_id,),
        RateLimitSnapshot(0, 0, 0, 0, None, 0),
        retrieved_contexts={case.case_id: tuple(source_to_context[:1])},
    )
    assert plan.estimated_input_tokens > one_passage.estimated_input_tokens
    system, user = build_campaign_messages(
        case, source_documents, retrieved_documents=source_to_context
    )
    assert "chunk-str-001-doc-1" in user.content or "chunk-" in user.content
    assert system.role == "system"


def test_resume_skips_completed_cases_and_keeps_acceptance_split_frozen() -> None:
    dataset = load_campaign_dataset()
    first = next_development_batch(dataset, completed_case_ids=())
    resumed = next_development_batch(dataset, completed_case_ids=first)
    assert not set(first) & set(resumed)
    frozen = next(
        case.case_id for case in dataset.cases if case.split == "frozen_acceptance"
    )
    with pytest.raises(ValueError, match="frozen acceptance"):
        plan_live_batch(dataset, (frozen,), RateLimitSnapshot(0, 0, 0, 0, None, 0))


def test_preflight_rejects_budget_overflow_unknown_ids_and_one_token_output() -> None:
    dataset = load_campaign_dataset()
    case_ids = next_development_batch(dataset, completed_case_ids=())
    exhausted = RateLimitSnapshot(9, 99, 3_900, 39_900, None, 0)
    with pytest.raises(ValueError, match="requests/minute"):
        plan_live_batch(dataset, case_ids[:2], exhausted)
    with pytest.raises(ValueError, match="128 and 512"):
        plan_live_batch(
            dataset,
            case_ids[:1],
            RateLimitSnapshot(0, 0, 0, 0, None, 0),
            output_limit=1,
        )
    with pytest.raises(ValueError, match="unknown dataset case"):
        plan_live_batch(
            dataset, ("no-such-case",), RateLimitSnapshot(0, 0, 0, 0, None, 0)
        )


def test_checkpoint_store_persists_completion_and_isolates_configurations(
    tmp_path: Path,
) -> None:
    dataset = load_campaign_dataset()
    store_path = tmp_path / "campaign.sqlite3"
    first_store = CampaignCaseCheckpointStore(store_path)
    initial = next_resumable_development_batch(dataset, first_store, "baseline-v1")
    for case_id in initial[:2]:
        first_store.mark_completed(
            dataset_sha256(dataset),
            "baseline-v1",
            case_id,
            artifact_id=f"artifact-{case_id}",
        )

    restarted_store = CampaignCaseCheckpointStore(store_path)
    resumed = next_resumable_development_batch(dataset, restarted_store, "baseline-v1")
    other_configuration = next_resumable_development_batch(
        dataset, restarted_store, "groundedness-v1"
    )
    assert not set(initial[:2]) & set(resumed)
    assert other_configuration[:2] == initial[:2]
    assert restarted_store.completed_case_ids(
        dataset_sha256(dataset),
        "baseline-v1",
    ) == frozenset(initial[:2])


def test_prompt_variants_share_case_evidence_and_encode_documents_as_data() -> None:
    dataset = load_campaign_dataset()
    case = dataset.cases[0]
    documents = {document.document_id: document for document in dataset.documents}
    messages = {
        variant: build_campaign_messages(
            case,
            documents,
            prompt_variant=variant,
        )
        for variant in CAMPAIGN_PROMPTS
    }

    assert set(messages) == {
        "baseline_v1",
        "groundedness_v1",
        "strict_citation_v1",
    }
    assert len({pair[0].content for pair in messages.values()}) == 3
    for pair in messages.values():
        assert pair[1].content.startswith("Question:")
        assert case.question in pair[1].content
        assert case.relevant_document_ids[0] in pair[1].content
