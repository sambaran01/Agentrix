# Release semantic RAG acceptance

**Run date:** 2026-10-28  
**Result:** Real local embedding and pgvector indexing/retrieval completed twice.  
**Scope:** Retrieval quality and plumbing only; no answer generation was run.

## Dataset and method

The versioned fixture is [`scenarios/rag/semantic-retrieval-v1.json`](../scenarios/rag/semantic-retrieval-v1.json), dataset `agentrix-semantic-retrieval` version `1.0.0`. It contains 11 source documents, 12 chunks, and 12 queries: 9 answerable, 1 ambiguous, and 2 unanswerable. It includes query-specific zero-grade negative documents and expected evidence. One 1,410-character source is split into two chunks by Agentrix's existing `build_corpus`/`chunk_text` path.

The acceptance harness uses the existing `EmbeddingProfile`, `build_corpus`, `PgVectorRetriever`, `VectorIndexProfile`, and `evaluate_rag_dataset` contracts. An acceptance-only adapter wraps FastEmbed's local CPU ONNX model. It records model, dataset, and source provenance; validates 384-dimensional embeddings and rejects a deliberately mismatched dimension and index profile. Each run creates a random schema in the supplied disposable PostgreSQL database, inserts vectors and metadata, performs cosine search through `PgVectorRetriever`, and drops the schema. The report verifies that the schema is absent afterward.

The model was [FastEmbed](https://github.com/qdrant/fastembed) 0.9.1 with `BAAI/bge-small-en-v1.5`, using [Qdrant's ONNX model repository](https://huggingface.co/Qdrant/bge-small-en-v1.5-onnx-Q): revision `aa8f8b060edb00e03bfdd08813a2949946c8ba55`, `model_optimized.onnx`, 66,465,124 bytes, SHA-256 `51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431`. The embedding profile is 384-dimensional with L2 normalization. The dataset SHA-256 is `9dcb124bb06ec801ebda032fbf228bd20e7e6c4df1a15a1a08f7909580491c72`.

## Retrieval results at k=3

| Query group | n | Recall@3 | Precision@3 | Hit rate | MRR | nDCG@3 | Retrieval latency mean / p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Answerable | 9 | 1.000 | 0.333 | 1.000 | 1.000 | 1.000 | 174.3 / 275.7 ms |
| Ambiguous | 1 | 1.000 | 0.667 | 1.000 | 1.000 | 1.000 | 120.3 / 120.3 ms |
| Unanswerable | 2 | unavailable | 0.000 | 0.000 | 0.000 | unavailable | 116.7 / 121.2 ms |
| All queries | 12 | 1.000* | 0.306 | 0.833 | 0.833 | 1.000* | 160.2 / 271.0 ms |

`*` Recall and nDCG average only the 10 queries with at least one relevant document; both are unavailable for the two all-negative queries. Precision, hit rate, and MRR include all 12. Retrieval returns nearest neighbors for unanswerable queries because the current vector contract has no abstention threshold. These results do not establish answer safety or groundedness.

Additional measured durations from the second run:

- Embedding 12 document chunks as one batch: 1,867 ms.
- Query embedding: mean 32.0 ms, p50 32.9 ms, p95 40.4 ms, p99 41.9 ms over 12 queries.
- PostgreSQL row insertion: 31.5 ms for 12 vectors.
- End-to-end retriever search, including query embedding, adapter dispatch, and database query: mean 160.2 ms, p50 143.9 ms, p95 271.0 ms.

Two runs used the same dataset and model hashes and produced identical ordered top-k document IDs for all 12 queries. Latencies varied between runs; they are local point observations, not a performance guarantee. Metadata checks confirmed source ID, source version, corpus version, dataset ID, and original source metadata on returned results. Both dimension/profile mismatch checks rejected the invalid profile, and both disposable schemas were confirmed removed.

Independent review checked the saved source-version evidence against the dataset
for all 72 returned rows across the two runs. The harness now explicitly compares
source versions as part of its provenance gate; focused regression tests reject
missing and stale versions. Its CLI reports error categories without printing
database exception text, which can contain connection credentials.

## Generation and limits

No local generation model was installed. Groundedness, citation behavior, and generated abstention remain **pending**; no fabricated answer or model-judge score is included. The dataset is small and hand-authored, with one English support-policy corpus. Its scores are useful as a reproducible integration check, not a general benchmark or a release-quality threshold. The current result is retrieval-only and should not be interpreted as a v1.0 quality gate.

The host had 8.1 GB total RAM and about 0.85 GB available before the run; C: had about 9.78 GB free. FastEmbed and the 67.4 MB model ran successfully, but latency is specific to this host and its resource pressure. The model and dependency packages were installed only into `target/release-semantic-venv`; no Python dependency manifest or lockfile was changed.

## Reproduction

The first-time model prefetch downloads the approved model, so obtain explicit approval before running it on a fresh machine. The acceptance script itself sets `local_files_only=True` and fails if the model cache is missing.

```powershell
$env:UV_CACHE_DIR = Join-Path (Get-Location) 'target/uv-cache'
uv venv target/release-semantic-venv --python 3.12
uv pip install --cache-dir target/uv-cache --python target/release-semantic-venv/Scripts/python.exe -e 'packages/python-sdk[pgvector]' 'fastembed==0.9.1'

# First-time cache setup only, after approval for this exact model:
target/release-semantic-venv/Scripts/python.exe -c "from fastembed import TextEmbedding; TextEmbedding(model_name='BAAI/bge-small-en-v1.5', cache_dir='target/release-semantic-model', threads=2, cuda=False, local_files_only=False)"

$env:AGENTRIX_SEMANTIC_PGVECTOR_DSN = 'postgres://agentrix_acceptance@127.0.0.1:26610/agentrix_test_rag_release'
target/release-semantic-venv/Scripts/python.exe scripts/evaluate_semantic_rag.py --output target/semantic-rag-acceptance.json --cache-dir target/release-semantic-model
```

The temporary environment, model cache, and full machine-readable run outputs are under ignored `target/`. The dataset, harness, and this summary are the durable acceptance artifacts.

A separate fresh `uv audit --script target/release-semantic-audit.py` pinned
the environment's 45 installed third-party versions and reported zero known
vulnerabilities. This point-in-time dependency audit is separate from the
main project lock and does not certify model content or general application safety.
