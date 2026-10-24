"""Deterministic retrieval and answer checks over explicit fixture evidence."""

import math
from collections.abc import Mapping, Sequence
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentrix.managed.models import (
    MAX_MANAGED_PAYLOAD_BYTES,
    MAX_RETRIEVAL_DOCUMENTS,
    RetrievalDocument,
    to_json_object,
)
from agentrix.recording.canonical import canonicalize_json_value
from agentrix.scenarios.models import JsonObject

type EvaluationStatus = Literal["PASS", "FAIL", "UNAVAILABLE", "NOT_REQUESTED"]


class RagEvaluationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class RetrievalMetrics(RagEvaluationModel):
    k: int = Field(ge=1, le=10_000)
    status: Literal["AVAILABLE", "UNAVAILABLE"]
    recall_at_k: float | None = Field(default=None, ge=0, le=1)
    precision_at_k: float | None = Field(default=None, ge=0, le=1)
    hit_rate_at_k: float | None = Field(default=None, ge=0, le=1)
    mean_reciprocal_rank: float | None = Field(default=None, ge=0, le=1)
    ndcg_at_k: float | None = Field(default=None, ge=0, le=1)
    ranked_unique_document_ids: tuple[str, ...]
    duplicate_count: int = Field(ge=0)
    unjudged_document_ids: tuple[str, ...]
    relevance_policy: Literal["unjudged_documents_are_not_relevant"] = (
        "unjudged_documents_are_not_relevant"
    )


def evaluate_retrieval(
    *, ranked_document_ids: Sequence[str], relevance: Mapping[str, int], k: int
) -> RetrievalMetrics:
    """Evaluate first-occurrence ranks; unjudged IDs receive gain zero."""
    if type(k) is not int or not 1 <= k <= 10_000:
        raise ValueError("k must be between 1 and 10000")
    if len(ranked_document_ids) > 10_000 or len(relevance) > 10_000:
        raise ValueError("retrieval evaluation input exceeds the 10000-ID limit")
    if any(not isinstance(item, str) or not item for item in ranked_document_ids):
        raise ValueError("retrieved document IDs must be non-empty strings")
    if any(len(item.encode("utf-8")) > 256 for item in ranked_document_ids):
        raise ValueError("retrieved document IDs exceed the 256-byte limit")
    if any(
        not isinstance(identifier, str)
        or not identifier
        or len(identifier.encode("utf-8")) > 256
        or type(grade) is not int
        or not 0 <= grade <= 5
        for identifier, grade in relevance.items()
    ):
        raise ValueError("relevance labels require IDs and integer grades from 0 to 5")
    unique: list[str] = []
    seen: set[str] = set()
    for identifier in ranked_document_ids:
        if identifier not in seen:
            seen.add(identifier)
            unique.append(identifier)
    relevant = {identifier for identifier, grade in relevance.items() if grade > 0}
    unjudged = tuple(identifier for identifier in unique if identifier not in relevance)
    duplicate_count = len(ranked_document_ids) - len(unique)
    if not relevant:
        return RetrievalMetrics(
            k=k,
            status="UNAVAILABLE",
            ranked_unique_document_ids=tuple(unique),
            duplicate_count=duplicate_count,
            unjudged_document_ids=unjudged,
        )

    top = unique[:k]
    hits = [identifier in relevant for identifier in top]
    relevant_count = sum(hits)
    reciprocal_rank = next(
        (1.0 / index for index, hit in enumerate(hits, start=1) if hit), 0.0
    )
    dcg = sum(
        (2 ** relevance.get(identifier, 0) - 1) / math.log2(index + 1)
        for index, identifier in enumerate(top, start=1)
    )
    ideal = sorted(relevance.values(), reverse=True)[:k]
    idcg = sum(
        (2**grade - 1) / math.log2(index + 1)
        for index, grade in enumerate(ideal, start=1)
    )
    return RetrievalMetrics(
        k=k,
        status="AVAILABLE",
        recall_at_k=relevant_count / len(relevant),
        precision_at_k=relevant_count / k,
        hit_rate_at_k=float(relevant_count > 0),
        mean_reciprocal_rank=reciprocal_rank,
        ndcg_at_k=dcg / idcg if idcg else 0.0,
        ranked_unique_document_ids=tuple(unique),
        duplicate_count=duplicate_count,
        unjudged_document_ids=unjudged,
    )


class AnswerEvaluationSpec(RagEvaluationModel):
    required_fields: tuple[str, ...] = Field(default=(), max_length=128)
    citation_field: str = Field(default="citations", max_length=128)
    required_citations: bool = False
    expected_citation_ids: tuple[str, ...] = Field(default=(), max_length=128)
    required_facts: tuple[str, ...] = Field(default=(), max_length=128)
    forbidden_claims: tuple[str, ...] = Field(default=(), max_length=128)
    contradictory_facts: tuple[str, ...] = Field(default=(), max_length=128)
    expected_abstention: bool | None = None
    decision_field: str = Field(default="decision", max_length=128)
    abstention_value: str = Field(default="insufficient_evidence", max_length=256)

    @model_validator(mode="after")
    def fields_are_well_formed(self) -> "AnswerEvaluationSpec":
        values = (
            *self.required_fields,
            self.citation_field,
            self.decision_field,
            *self.expected_citation_ids,
            *self.required_facts,
            *self.forbidden_claims,
            *self.contradictory_facts,
        )
        if any(
            not value.strip() or len(value.encode("utf-8")) > 1024 for value in values
        ):
            raise ValueError("evaluation fields must be non-blank and evidence bounded")
        if len(set(self.required_fields)) != len(self.required_fields):
            raise ValueError("required answer fields must be unique")
        return self


class AnswerCheck(RagEvaluationModel):
    name: str
    status: EvaluationStatus
    message: str
    observed_count: int = Field(ge=0)

    @property
    def passed(self) -> bool | None:
        if self.status == "PASS":
            return True
        if self.status == "FAIL":
            return False
        return None


class AnswerEvaluationResult(RagEvaluationModel):
    passed: bool
    evidence_scope: Literal["deterministic_fixture_checks"] = (
        "deterministic_fixture_checks"
    )
    checks: tuple[AnswerCheck, ...]
    retrieved_document_ids: tuple[str, ...]


def evaluate_answer(
    answer: JsonObject,
    retrieved_documents: Sequence[RetrievalDocument],
    spec: AnswerEvaluationSpec,
) -> AnswerEvaluationResult:
    """Evaluate explicit schema, citation, and literal fixture constraints only."""
    if len(retrieved_documents) > MAX_RETRIEVAL_DOCUMENTS or any(
        not isinstance(document, RetrievalDocument) for document in retrieved_documents
    ):
        raise ValueError("answer evaluation evidence exceeds the document limit")
    answer = to_json_object(answer)
    try:
        canonicalize_json_value(answer, max_bytes=MAX_MANAGED_PAYLOAD_BYTES)
    except ValueError:
        raise ValueError("answer exceeds the configured JSON size limit.") from None
    retrieved_ids = tuple(document.document_id for document in retrieved_documents)
    retrieved_set = set(retrieved_ids)
    citations_value = answer.get(spec.citation_field)
    citations_valid = isinstance(citations_value, list)
    raw_citations = cast(list[object], citations_value) if citations_valid else []
    citations = tuple(
        value for value in raw_citations if isinstance(value, str) and value
    )
    citations_valid = citations_valid and len(citations) == len(raw_citations)
    answer_content = {
        key: value for key, value in answer.items() if key != spec.citation_field
    }
    text = " ".join(_string_leaves(answer_content)).casefold()
    checks: list[AnswerCheck] = []
    missing_fields = tuple(
        field for field in spec.required_fields if field not in answer
    )
    schema_valid = not missing_fields and citations_valid
    checks.append(
        AnswerCheck(
            name="answer_schema",
            status="PASS" if schema_valid else "FAIL",
            message=(
                "Required structured fields are present."
                if schema_valid
                else "Required fields or the citation list are missing or malformed."
            ),
            observed_count=len(answer),
        )
    )
    if spec.required_citations:
        checks.append(
            AnswerCheck(
                name="required_citations",
                status="PASS" if citations else "FAIL",
                message=(
                    "At least one citation is present."
                    if citations
                    else "At least one citation is required."
                ),
                observed_count=len(citations),
            )
        )
    else:
        checks.append(
            AnswerCheck(
                name="required_citations",
                status="NOT_REQUESTED",
                message="A citation is not required by this evaluation spec.",
                observed_count=len(citations),
            )
        )
    unsupported = tuple(
        identifier for identifier in citations if identifier not in retrieved_set
    )
    checks.append(
        AnswerCheck(
            name="supported_citations",
            status="PASS" if citations_valid and not unsupported else "FAIL",
            message=(
                "Every citation ID was observed in retrieved evidence."
                if citations_valid and not unsupported
                else "A citation is malformed or was not observed in retrieved "
                "evidence."
            ),
            observed_count=len(citations) - len(unsupported),
        )
    )
    _append_membership_check(
        checks, "citation_coverage", spec.expected_citation_ids, citations
    )
    _append_text_check(checks, "required_facts", spec.required_facts, (text,))
    forbidden_present = tuple(
        claim
        for claim in (*spec.forbidden_claims, *spec.contradictory_facts)
        if claim.casefold() in text
    )
    requested_claims = bool(spec.forbidden_claims or spec.contradictory_facts)
    checks.append(
        AnswerCheck(
            name="forbidden_claims",
            status=(
                "NOT_REQUESTED"
                if not requested_claims
                else "FAIL"
                if forbidden_present
                else "PASS"
            ),
            message=(
                "No forbidden fixture claim was found."
                if requested_claims and not forbidden_present
                else "A forbidden or fixture-contradicting literal claim was found."
                if forbidden_present
                else "No forbidden-claim check was requested."
            ),
            observed_count=len(forbidden_present),
        )
    )
    if spec.expected_abstention is None:
        abstention_status: EvaluationStatus = "NOT_REQUESTED"
        abstention_matches = False
    else:
        decision = answer.get(spec.decision_field)
        abstention_matches = (
            decision == spec.abstention_value
        ) is spec.expected_abstention
        abstention_status = "PASS" if abstention_matches else "FAIL"
    checks.append(
        AnswerCheck(
            name="abstention",
            status=abstention_status,
            message=(
                "The answer matches the configured abstention expectation."
                if abstention_matches
                else "The answer does not match the configured abstention expectation."
                if spec.expected_abstention is not None
                else "No abstention expectation was requested."
            ),
            observed_count=int(abstention_matches),
        )
    )
    checks.append(
        AnswerCheck(
            name="fixture_contradictions",
            status=(
                "FAIL"
                if forbidden_present and spec.contradictory_facts
                else "PASS"
                if spec.contradictory_facts
                else "NOT_REQUESTED"
            ),
            message=(
                "An explicit contradictory fixture fact appears in the answer."
                if forbidden_present and spec.contradictory_facts
                else "No explicit contradictory fixture fact appears in the answer."
                if spec.contradictory_facts
                else "No contradiction facts were configured."
            ),
            observed_count=len(forbidden_present),
        )
    )
    passed = all(check.status not in {"FAIL", "UNAVAILABLE"} for check in checks)
    return AnswerEvaluationResult(
        passed=passed, checks=tuple(checks), retrieved_document_ids=retrieved_ids
    )


def _append_text_check(
    checks: list[AnswerCheck],
    name: str,
    expected: Sequence[str],
    observed: Sequence[str],
) -> None:
    if not expected:
        checks.append(
            AnswerCheck(
                name=name,
                status="NOT_REQUESTED",
                message=f"No {name.replace('_', ' ')} were configured.",
                observed_count=0,
            )
        )
        return
    observed_text = " ".join(observed).casefold()
    missing = sum(value.casefold() not in observed_text for value in expected)
    checks.append(
        AnswerCheck(
            name=name,
            status="PASS" if not missing else "FAIL",
            message=(
                f"All configured {name.replace('_', ' ')} were observed."
                if not missing
                else f"One or more configured {name.replace('_', ' ')} "
                "were not observed."
            ),
            observed_count=len(expected) - missing,
        )
    )


def _append_membership_check(
    checks: list[AnswerCheck],
    name: str,
    expected: Sequence[str],
    observed: Sequence[str],
) -> None:
    if not expected:
        checks.append(
            AnswerCheck(
                name=name,
                status="NOT_REQUESTED",
                message=f"No {name.replace('_', ' ')} were configured.",
                observed_count=0,
            )
        )
        return
    observed_values = set(observed)
    present = sum(value in observed_values for value in expected)
    checks.append(
        AnswerCheck(
            name=name,
            status="PASS" if present == len(expected) else "FAIL",
            message=(
                f"All configured {name.replace('_', ' ')} were observed."
                if present == len(expected)
                else f"One or more configured {name.replace('_', ' ')} "
                "were not observed."
            ),
            observed_count=present,
        )
    )


def _string_leaves(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        return [item for child in value.values() for item in _string_leaves(child)]
    if isinstance(value, list):
        return [item for child in value for item in _string_leaves(child)]
    return []
