# RAG evaluation

Agentrix keeps retrieval quality checks deterministic by default. Calling `evaluate_rag_dataset` aggregates explicit relevance labels, measured retrieval durations, and the existing deterministic citation checks. It does not invoke a model, embed text, access a vector store, or send data over the network.

```python
from agentrix.rag.evaluation import RagDatasetSample, evaluate_rag_dataset

report = evaluate_rag_dataset(
    dataset_id="support-policy",
    dataset_version="2026-10-27",
    corpus_version="policy-corpus-v4",
    k=5,
    samples=(
        RagDatasetSample(
            query_id="refund-eligibility",
            ranked_document_ids=("chunk_current_policy", "chunk_shipping"),
            relevance={"chunk_current_policy": 2, "chunk_shipping": 0},
            retrieval_latency_ms=13.4,  # only a measured duration belongs here
        ),
    ),
)
```

The versioned result records dataset/corpus identity, sample count, per-example metric evidence, and macro-averaged Recall@k, Precision@k, hit rate, MRR, nDCG, retrieval latency percentiles, and citation validity. Each metric has its own `AVAILABLE` or `UNAVAILABLE` state, contributing sample count, unavailable sample count, and evidence scope. Aggregates use type-7 linear-interpolated p50/p95/p99. Retrieval values come only from explicit relevance labels and the existing `unjudged_documents_are_not_relevant` policy. Explicit all-negative labels yield zero precision/hit-rate/MRR while recall and nDCG remain unavailable because no positive judgment defines their denominators. Latency values are never inferred. Citation validity uses `evaluate_answer`'s supported-citation check; missing required citations fail, while an optional empty citation list is unavailable.

The dataset API accepts `RagDatasetSample` values from observed runs. It omits answer text and document content from the aggregate result, retaining only query/document IDs, deterministic scores/check names, and measured durations. It bounds datasets to 1,000 examples and 100,000 ranked/judgment observations.

## Deterministic answer checks

`evaluate_answer` checks structured fields, citation identifiers, and configured literal facts. Its evidence scope is always `deterministic_fixture_checks`; it is not semantic groundedness. A configured `forbidden_claims` phrase can fail that literal check. A `contradictory_facts` phrase is reported as an observed fixture contradiction only when its matching claim appears in the answer and all configured `required_facts` occur together in at least one retrieved document. If the claim appears without that source anchor, the contradiction check is `UNAVAILABLE`, not an observed contradiction. These literal comparisons do not perform entailment or natural-language inference.

## Explicit model judge

`evaluate_with_judge(...)` is a separate async operation. The caller must explicitly provide a configured SDK `ModelProvider`, provider/model identity, `kind="relevance"` or `kind="groundedness"`, query, candidate answer, retrieved evidence, and dataset/corpus versions. The function makes one `generate` call, asks for a strict score/label JSON object, validates that the label matches the selected five-point rubric, and records only provider-returned model identity and token usage. It does not retry independently or silently run as part of deterministic evaluation.

The built-in rubric IDs are `agentrix-relevance` and `agentrix-groundedness`, version `1`; the prompt contract is `agentrix-rag-judge-v1`. Provider errors and invalid outputs return a sanitized `ERROR` result with an error category. Raw provider responses are omitted by default. Set `retain_raw_response=True` only when retaining the specific response is appropriate; stored text is capped at 8 KiB. Report an observed cost only by supplying both `observed_cost_usd` and a short `cost_evidence_source`. Agentrix does not estimate judge cost here.

Judge input contains the query, candidate answer, and retrieved document IDs/content. Explicitly invoking a remote provider sends those values to that provider. Avoid sending sensitive evidence unless your provider and data-handling choices allow it. Provider/model/dataset/corpus/rubric/prompt provenance is returned with the decision. A judge score is a fallible model judgment, not objective ground truth; compare it with deterministic evidence and human review where needed.

The default suite uses deterministic aggregation tests and mocked `ModelProvider` fixtures. No live model judge request is made automatically.

## Local Studio groundedness workbench

The local Studio API exposes an explicit `POST /api/v1/evaluations/groundedness`
operation used by the browser workbench. It requires the server owner's
`--allow-live-provider-calls` gate and a registered provider/model. The request is
bounded to 16 documents and 48 KiB across the query, candidate answer, and evidence.
The UI requires the operator to acknowledge that those values will be sent to the
selected provider. The server makes one judge request with a 64-token output bound,
retains no raw response, and stores only the score, label, token usage when reported,
and provider/model/dataset/corpus/rubric/prompt provenance. Exported artifacts likewise
exclude the query, answer, and evidence text. A judge error remains an explicit
`ERROR` result with a sanitized category; it is not replaced with a deterministic
score. The output is fallible model judgment, never ground truth.
