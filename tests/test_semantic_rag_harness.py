from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from evaluate_semantic_rag import (
    SemanticRagDataset,
    has_expected_provenance,
    load_dataset,
    make_metric_samples,
)

from agentrix.rag.corpus import SourceDocument, build_corpus
from agentrix.rag.embeddings import DeterministicFakeEmbeddings

DATASET = (
    Path(__file__).resolve().parents[1]
    / "scenarios"
    / "rag"
    / "semantic-retrieval-v1.json"
)


def test_provenance_requires_matching_source_version() -> None:
    dataset = load_dataset(DATASET)
    source = dataset.documents[0]
    metadata = {
        "agentrix_source_id": source.source_id,
        "agentrix_source_version": source.version,
        "agentrix_corpus_version": dataset.corpus_version,
        "agentrix_dataset_id": dataset.dataset_id,
        "source_metadata": source.metadata,
    }
    assert has_expected_provenance(metadata, source, dataset)
    metadata["agentrix_source_version"] = "stale-version"
    assert not has_expected_provenance(metadata, source, dataset)
    del metadata["agentrix_source_version"]
    assert not has_expected_provenance(metadata, source, dataset)


def test_cli_does_not_print_database_error_details(monkeypatch, capsys) -> None:
    import evaluate_semantic_rag

    def fail(**kwargs):
        raise RuntimeError("postgres://user:private-test-value@localhost/db")

    monkeypatch.setattr(evaluate_semantic_rag, "run_acceptance", fail)
    monkeypatch.setattr(sys, "argv", ["evaluate_semantic_rag"])
    assert evaluate_semantic_rag.main() == 2
    output = capsys.readouterr().out
    assert "private-test-value" not in output
    assert json.loads(output)["error_category"] == "RuntimeError"


def test_dataset_is_versioned_and_covers_answerable_ambiguous_and_negative_cases() -> (
    None
):
    dataset = load_dataset(DATASET)

    assert dataset.dataset_id == "agentrix-semantic-retrieval"
    assert len(dataset.documents) == 11
    assert {query.kind for query in dataset.queries} == {
        "answerable",
        "ambiguous",
        "unanswerable",
    }
    assert sum(query.kind == "unanswerable" for query in dataset.queries) == 2
    assert all(
        query.relevance == {}
        for query in dataset.queries
        if query.kind == "unanswerable"
    )
    assert any(
        document.source_id == "guide/notification-preferences"
        and len(document.content) > 1200
        for document in dataset.documents
    )


def test_dataset_rejects_unknown_relevance_source_and_mislabelled_unanswerable() -> (
    None
):
    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    payload["queries"][0]["relevance"] = {"unknown/source": 3}
    with pytest.raises(ValueError, match="unknown document"):
        SemanticRagDataset.model_validate_json(json.dumps(payload), strict=True)


def test_dataset_requires_expected_evidence_in_a_relevant_document() -> None:
    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    payload["queries"][0]["expected_evidence"] = "invented policy text"

    with pytest.raises(ValueError, match="expected evidence"):
        SemanticRagDataset.model_validate_json(json.dumps(payload), strict=True)

    payload = json.loads(DATASET.read_text(encoding="utf-8"))
    payload["queries"][-1]["relevance"] = {"policy/refunds": 1}
    with pytest.raises(ValueError, match="unanswerable"):
        SemanticRagDataset.model_validate_json(json.dumps(payload), strict=True)


def test_metric_samples_keep_chunk_ids_and_explicit_negative_labels() -> None:
    dataset = load_dataset(DATASET)
    corpus = build_corpus(
        [
            SourceDocument(
                source_id=document.source_id,
                version=document.version,
                content=document.content,
                metadata=document.metadata,
            )
            for document in dataset.documents
        ],
        embedding_provider=DeterministicFakeEmbeddings(dimension=8),
        corpus_version=dataset.corpus_version,
    )
    assert len(corpus.chunks) == 12
    by_source = {chunk.source_id: chunk.chunk_id for chunk in corpus.chunks}
    # This is only a metric aggregation self-check; it makes no semantic-quality claim.
    rankings = {
        query.query_id: (
            (by_source["policy/refunds"],)
            if query.query_id == "refund-window-paraphrase"
            else ()
        )
        for query in dataset.queries
    }

    samples = make_metric_samples(dataset, corpus, rankings, {})

    refund = next(
        item for item in samples if item.query_id == "refund-window-paraphrase"
    )
    assert refund.ranked_document_ids == (by_source["policy/refunds"],)
    assert refund.relevance[by_source["policy/refunds"]] == 3
    unanswerable = next(
        item for item in samples if item.query_id == "unanswerable-courier"
    )
    assert len(unanswerable.relevance) == 12
    assert set(unanswerable.relevance.values()) == {0}
    assert unanswerable.ranked_document_ids == ()
