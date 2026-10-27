# Local semantic RAG pipeline

Agentrix provides an explicit corpus build and Qdrant indexing path. The Python SDK keeps chunking, embeddings, retrieval, model calls, and deterministic answer checks local; the React console and Rust coordinator are not involved in this example.

## Run the local fixture

Install the SDK and optional Qdrant client from the repository root:

```powershell
uv sync --all-packages --extra qdrant
uv run python examples/rag/semantic_qdrant.py
```

The checked-in corpus input is [`scenarios/rag/refund-policies.json`](../scenarios/rag/refund-policies.json). The example loads and validates that bounded JSON fixture, creates stable character-span chunks, builds a value-free corpus manifest, and explicitly indexes the chunks in Qdrant's in-memory local mode. It then queries through `QdrantRetriever.search`, sends the retrieved evidence to the selected managed model provider, and evaluates the returned JSON answer with existing deterministic citation/literal checks and retrieval metrics.

The default embedding provider is `DeterministicFakeEmbeddings`. Its token-hash vectors are stable test fixtures, **not semantic embeddings**. The one-document example is useful for wiring and provenance checks; its retrieval score does not establish retrieval quality or model superiority. The default answer provider is a deterministic fixture as well.

## Opt into real embeddings or inference

Real providers are selected explicitly and receive document/query text only after the operator opts in. Calls can incur provider costs and expose those texts to the configured provider. The example does not automatically download an Ollama model.

OpenAI embeddings:

```powershell
$env:AGENTRIX_EMBEDDING_PROVIDER = "openai"
$env:AGENTRIX_EMBEDDING_MODEL = "text-embedding-3-small"
$env:AGENTRIX_EMBEDDING_DIMENSION = "1536"
$env:OPENAI_API_KEY = "<your-key>"
uv sync --all-packages --extra qdrant --extra openai
uv run python examples/rag/semantic_qdrant.py
```

Ollama embeddings require an already installed embedding model and an Ollama server reachable on loopback:

```powershell
$env:AGENTRIX_EMBEDDING_PROVIDER = "ollama"
$env:AGENTRIX_EMBEDDING_MODEL = "<installed-embedding-model>"
$env:AGENTRIX_EMBEDDING_DIMENSION = "<verified-dimension>"
$env:AGENTRIX_OLLAMA_ENDPOINT = "http://127.0.0.1:11434"
uv sync --all-packages --extra qdrant --extra ollama
uv run python examples/rag/semantic_qdrant.py
```

To opt into a real model answer, set `AGENTRIX_MODEL_PROVIDER` to `openai` or `ollama` and set `AGENTRIX_OPENAI_MODEL` or `AGENTRIX_OLLAMA_MODEL`. OpenAI requires `OPENAI_API_KEY`. The Ollama model must already be installed. Model and embedding provider choices are independent. With `AGENTRIX_MODEL_PROVIDER=offline` and `AGENTRIX_EMBEDDING_PROVIDER=deterministic`, no provider network request occurs.

## SDK operations and guarantees

- `chunk_text(...)` uses bounded Python Unicode code-point slices, exact end-exclusive source spans, deterministic IDs derived from canonical JSON fields, and a configurable overlap. Delimiter/control characters cannot create chunk-ID field-boundary collisions. It does not normalize or rewrite source text.
- `build_corpus(...)` sorts documents by source ID and records a SHA-256 corpus identity, corpus/document versions, chunk IDs and spans, source/chunk/metadata digests, chunking configuration, and exact embedding profile. The strict manifest validates the global 128-chunk and 1 MiB serialized-size limits even when constructed directly. It contains hashes and identifiers, not source text or raw metadata.
- `index_corpus_qdrant(...)` is the only operation in this slice that sends chunk text to the embedding provider and creates a vector collection. Building a corpus, importing modules, or constructing providers does not make embedding calls. Querying remains a separate `await indexed.retriever.search(RetrievalRequest(...))` operation.
- The indexing duration is reported as separate measured embedding and Qdrant storage stages. Retrieval, model generation, chunking/manifest construction, and answer evaluation also have separate measured durations in the example. Cost remains unavailable unless a versioned pricing source is added; token usage is displayed only when the provider returns it.
- The returned Qdrant retriever validates the recorded model, provider, normalization, and dimension profile before retrieval. Same-dimension different-model indexes fail closed.
- The current Qdrant adapter accepts a single bounded batch (up to 128 chunks and 1 MiB of text); larger corpora must be split into explicitly versioned batches until a resumable multi-batch indexing contract is designed.
- The index stores chunk text and source metadata in Qdrant payloads. Keep local storage protected and avoid sending sensitive text to a real provider unless that is intentional. The manifest does not contain raw text, but hashes can still reveal equality and source IDs may themselves be identifying.
- Chroma remains optional and is not used here. pgvector remains query-only. The adapter computes embeddings before collection creation and makes a best-effort delete if its upsert fails. Qdrant creation/upsert is not transactional; inspect the target collection before retrying a failed indexing operation. This guide does not claim semantic quality for deterministic fixtures or objective groundedness.
- The Qdrant optional dependency is checked before embedding begins. Unexpected custom embedding-provider exceptions are sanitized as an `embedding` stage failure; contract/configuration errors retain their typed, sanitized messages.
