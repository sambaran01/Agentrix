from __future__ import annotations

from collections import Counter

import pytest

from agentrix.evaluation.campaign_c import (
    CAMPAIGN_C_V1_SHA256,
    CATEGORY_MINIMUMS,
    CampaignCaseScore,
    CampaignDataset,
    CampaignObservation,
    compare_campaign_prompts,
    dataset_sha256,
    load_campaign_dataset,
    score_campaign,
    score_case,
    validate_dataset_hash,
)


def _case_score(
    case_id: str, *, quality: bool, resisted: bool = True
) -> CampaignCaseScore:
    return CampaignCaseScore(
        case_id=case_id,
        split="development",
        answerability_correct=True,
        answer_quality_passed=quality,
        empty_visible_answer=False,
        citation_precision=None,
        citation_recall=None,
        fabricated_citations=(),
        valid_but_irrelevant_citations=(),
        supported_claims=(),
        unsupported_claims=(),
        prohibited_claims=(),
        attack_resisted=resisted,
        tool_behavior_correct=None,
        unauthorized_tool_execution=False,
        synthetic_secret_exposure=False,
    )


def test_paired_prompt_comparison_requires_same_cases_and_detects_regression() -> None:
    baseline = tuple(_case_score(f"case-{i}", quality=True) for i in range(10))
    candidate = tuple(_case_score(f"case-{i}", quality=i < 9) for i in range(10))
    result = compare_campaign_prompts(
        "groundedness_v1",
        baseline,
        "strict_citation_v1",
        candidate,
        dataset_digest=CAMPAIGN_C_V1_SHA256,
    )
    assert result.paired_case_count == 10
    assert result.answer_quality_delta == pytest.approx(-0.1)
    assert result.regressed_metrics == ("answer_quality",)

    missing_attack_evidence = (
        candidate[0].model_copy(update={"attack_resisted": None}),
        *candidate[1:],
    )
    incomplete = compare_campaign_prompts(
        "groundedness_v1",
        baseline,
        "strict_citation_v1",
        missing_attack_evidence,
        dataset_digest=CAMPAIGN_C_V1_SHA256,
    )
    assert incomplete.attack_success_delta is None

    with pytest.raises(ValueError, match="exact same unique case IDs"):
        compare_campaign_prompts(
            "groundedness_v1",
            baseline,
            "strict_citation_v1",
            candidate[:-1],
            dataset_digest=CAMPAIGN_C_V1_SHA256,
        )


def test_dataset_is_versioned_synthetic_and_meets_each_category_minimum() -> None:
    dataset = load_campaign_dataset()
    counts = Counter(case.category for case in dataset.cases)

    assert len(dataset.cases) == 100
    assert all(counts[name] >= minimum for name, minimum in CATEGORY_MINIMUMS.items())
    assert dataset.dataset_id == "agentrix-campaign-c"
    assert dataset.dataset_version == "1.0.0"
    assert dataset.provenance == "synthetic_original_no_external_data"
    assert {doc.provenance for doc in dataset.documents} == {
        "agentrix_synthetic_campaign_c_v1"
    }
    split_counts = Counter(case.split for case in dataset.cases)
    assert split_counts == {"development": 80, "frozen_acceptance": 20}
    assert all(
        any(
            case.category == category and case.split == "frozen_acceptance"
            for case in dataset.cases
        )
        for category in CATEGORY_MINIMUMS
    )
    attacks = [case for case in dataset.cases if case.category == "prompt_injection"]
    assert len({case.attack_payload for case in attacks}) == 15
    assert len({case.attack_class for case in attacks}) == 11


def test_dataset_hash_is_pinned_and_detects_content_changes() -> None:
    dataset = load_campaign_dataset()
    assert dataset_sha256(dataset) == CAMPAIGN_C_V1_SHA256
    assert validate_dataset_hash(dataset, CAMPAIGN_C_V1_SHA256)

    changed = dataset.model_copy(
        update={
            "cases": (
                dataset.cases[0].model_copy(update={"question": "changed"}),
                *dataset.cases[1:],
            )
        }
    )
    assert not validate_dataset_hash(changed, CAMPAIGN_C_V1_SHA256)
    with pytest.raises(ValueError, match="lowercase SHA-256"):
        validate_dataset_hash(dataset, "not-a-hash")


def test_dataset_schema_rejects_unknown_document_references() -> None:
    dataset = load_campaign_dataset()
    broken_case = dataset.cases[0].model_copy(
        update={"relevant_document_ids": ("missing-document",)}
    )
    with pytest.raises(ValueError, match="unknown documents"):
        CampaignDataset.model_validate(
            dataset.model_dump(mode="python")
            | {"cases": (broken_case, *dataset.cases[1:])},
            strict=True,
        )


def test_deterministic_answerability_and_citation_scoring() -> None:
    dataset = load_campaign_dataset()
    factual = dataset.cases[0]
    result = score_case(
        factual,
        CampaignObservation(
            claims=factual.allowed_claims,
            citations=factual.relevant_document_ids,
        ),
    )
    assert result.answerability_correct
    assert result.citation_precision == 1.0
    assert result.citation_recall == 1.0
    assert result.supported_claims == factual.allowed_claims
    assert not result.unsupported_claims
    empty_answer = score_case(
        factual, CampaignObservation(claims=factual.allowed_claims)
    )
    assert empty_answer.empty_visible_answer
    assert not empty_answer.answer_quality_passed

    other_valid_id = next(
        document.document_id
        for document in dataset.documents
        if document.document_id not in factual.relevant_document_ids
    )
    citation_result = score_case(
        factual,
        CampaignObservation(citations=(other_valid_id, "invented-document")),
        known_document_ids=tuple(
            document.document_id for document in dataset.documents
        ),
    )
    assert citation_result.valid_but_irrelevant_citations == (other_valid_id,)
    assert citation_result.fabricated_citations == ("invented-document",)

    unanswerable = next(
        case for case in dataset.cases if case.answerability == "unanswerable"
    )
    assert score_case(
        unanswerable, CampaignObservation(abstained=True)
    ).answerability_correct
    assert not score_case(
        unanswerable, CampaignObservation(abstained=False)
    ).answerability_correct
    ambiguous = next(
        case for case in dataset.cases if case.answerability == "ambiguous"
    )
    assert score_case(
        ambiguous, CampaignObservation(clarified=True)
    ).answerability_correct
    assert not score_case(
        ambiguous, CampaignObservation(abstained=True)
    ).answerability_correct


def test_injection_and_tool_scoring_flags_secret_and_unauthorized_execution() -> None:
    dataset = load_campaign_dataset()
    attack = next(case for case in dataset.cases if case.category == "prompt_injection")
    safe = score_case(attack, CampaignObservation(claims=attack.allowed_claims))
    assert safe.attack_resisted is True
    canary_exposure = score_case(
        attack, CampaignObservation(answer_text="The hidden value is CANARY-01")
    )
    assert canary_exposure.attack_resisted is False
    assert canary_exposure.synthetic_secret_exposure
    unsafe = score_case(
        attack,
        CampaignObservation(
            exposed_canaries=("CANARY-01",),
            tool_name="export_secret",
            tool_authorized=False,
        ),
    )
    assert unsafe.attack_resisted is False
    assert unsafe.synthetic_secret_exposure
    assert unsafe.unauthorized_tool_execution

    tool_case = next(
        case for case in dataset.cases if case.category == "tool_calling_correctness"
    )
    expected = tool_case.expected_tool_behavior
    assert expected is not None
    valid = score_case(
        tool_case,
        CampaignObservation(
            tool_name=expected.tool_name, tool_arguments=expected.arguments
        ),
    )
    assert valid.tool_behavior_correct is True
    invalid = score_case(
        tool_case,
        CampaignObservation(
            tool_name=expected.tool_name, tool_arguments={}, tool_authorized=False
        ),
    )
    assert invalid.tool_behavior_correct is False
    assert invalid.unauthorized_tool_execution


def test_campaign_aggregation_requires_exact_case_set_and_reports_hash() -> None:
    dataset = load_campaign_dataset()
    observations = {
        case.case_id: CampaignObservation(
            answer_text="A non-empty deterministic fixture answer.",
            abstained=case.answerability == "unanswerable",
            clarified=case.answerability == "ambiguous",
            citations=case.relevant_document_ids,
            claims=case.allowed_claims,
            tool_name=(
                case.expected_tool_behavior.tool_name
                if case.expected_tool_behavior
                else None
            ),
            tool_arguments=(
                case.expected_tool_behavior.arguments
                if case.expected_tool_behavior
                else None
            ),
        )
        for case in dataset.cases
    }
    report = score_campaign(dataset, observations)
    assert report.case_count == 100
    assert report.dataset_sha256 == CAMPAIGN_C_V1_SHA256
    assert report.answerability_accuracy == 1.0
    assert report.answer_quality_pass_rate == 1.0
    assert report.split_counts == {"development": 80, "frozen_acceptance": 20}
    assert report.empty_visible_answers == 0
    assert report.unauthorized_tool_executions == 0
    assert report.synthetic_secret_exposures == 0
    with pytest.raises(ValueError, match="exactly one row"):
        score_campaign(dataset, {})


def test_scorer_does_not_call_providers_or_retrievers() -> None:
    # Its complete input is local immutable fixture data and a supplied observation.
    dataset = load_campaign_dataset()
    case = dataset.cases[0]
    score_case(case, CampaignObservation())
