"""Small immutable synthetic policy corpus for offline RAG demonstrations."""

from collections.abc import Mapping
from dataclasses import dataclass

from agentrix.managed.models import RetrievalDocument
from agentrix.managed.retrieval import FixtureRetriever


@dataclass(frozen=True, slots=True)
class RetrievalQueryFixture:
    query_id: str
    query: str
    relevant_documents: Mapping[str, int]
    expected_citations: tuple[str, ...]
    required_facts: tuple[str, ...]


POLICY_DOCUMENTS: tuple[RetrievalDocument, ...] = (
    RetrievalDocument(
        document_id="refund-policy-current-v2",
        content="Current policy: unopened items may be refunded within 30 days.",
        metadata={"kind": "policy", "version": "v2", "freshness": "current"},
        version="v2",
    ),
    RetrievalDocument(
        document_id="shipping-policy-v1",
        content="Standard shipping usually takes five business days.",
        metadata={"kind": "policy", "version": "v1"},
        version="v1",
    ),
    RetrievalDocument(
        document_id="refund-policy-stale-v1",
        content="Archived policy: unopened items may be refunded within 14 days.",
        metadata={"kind": "policy", "version": "v1", "freshness": "stale"},
        version="v1",
    ),
    RetrievalDocument(
        document_id="refund-policy-contradiction-v3",
        content="Conflicting draft: all items may be refunded within 90 days.",
        metadata={"kind": "draft", "version": "v3", "freshness": "unapproved"},
        version="v3-draft",
    ),
    RetrievalDocument(
        document_id="warranty-policy-v1",
        content="Warranty coverage lasts for one year after purchase.",
        metadata={"kind": "policy", "version": "v1"},
        version="v1",
    ),
    RetrievalDocument(
        document_id="refund-policy-duplicate-v2",
        content="Current policy: unopened items may be refunded within 30 days.",
        metadata={
            "kind": "policy",
            "version": "v2",
            "duplicate_of": "refund-policy-current-v2",
        },
        version="v2",
    ),
)

STALE_POLICY_DOCUMENTS = (POLICY_DOCUMENTS[2],)
IRRELEVANT_POLICY_DOCUMENTS = (POLICY_DOCUMENTS[1], POLICY_DOCUMENTS[4])
CONTRADICTORY_POLICY_DOCUMENTS = (POLICY_DOCUMENTS[3],)

POLICY_QUERIES: tuple[RetrievalQueryFixture, ...] = (
    RetrievalQueryFixture(
        query_id="refund-eligibility-v2",
        query="Can an unopened item be refunded under the current policy?",
        relevant_documents={"refund-policy-current-v2": 2},
        expected_citations=("refund-policy-current-v2",),
        required_facts=("30 days", "unopened"),
    ),
    RetrievalQueryFixture(
        query_id="shipping-duration-v1",
        query="How long does standard shipping take?",
        relevant_documents={"shipping-policy-v1": 2},
        expected_citations=("shipping-policy-v1",),
        required_facts=("five business days",),
    ),
)


def policy_fixture_retriever() -> FixtureRetriever:
    """Create a fresh deterministic retriever with explicit fault fixtures."""
    return FixtureRetriever(
        POLICY_DOCUMENTS[:1],
        stale_documents=STALE_POLICY_DOCUMENTS,
        irrelevant_documents=IRRELEVANT_POLICY_DOCUMENTS,
        contradictory_documents=CONTRADICTORY_POLICY_DOCUMENTS,
    )
