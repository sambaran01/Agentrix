# M11.6.2 Persistent RAG Acceptance

**Status: PARTIAL — implementation slice present; live PostgreSQL/browser acceptance blocked.**

## Implementation

- Migration `0021_rag_collections_jobs_runs.sql` adds collections, document metadata and extracted text, persisted ingestion jobs, collection/run history, and legacy-safe nullable collection/document references on chunks. New chunks use an owner/collection/document foreign key. Migration `0020` remains unchanged.
- The Studio backend provides collection, upload, ingestion status/retry, deletion, search, generation, and run-history routes under `/api/v1/rag`. The owner UUID and PostgreSQL URL are server configuration; the browser cannot submit an owner ID.
- Upload parsing supports bounded TXT and Markdown and text-based PDF through the `rag` optional dependency. Ingestion uses configured embeddings, deterministic local embeddings for offline tests, bounded chunking, and the existing parameterized pgvector writer.
- Search filters by owner, collection, and embedding profile. Generation requires explicit provider-data-sharing acknowledgment and persists answer, retrieval evidence, citations, observed usage, and timing when the provider supplies them.
- The Studio RAG page supports collection selection/creation, upload, ingestion status, search, generation, retrieved chunk inspection, saved run history, and artifact reload.

## API routes

- `GET/POST /api/v1/rag/collections`
- `GET/POST/DELETE /api/v1/rag/collections/{collection_id}/documents`
- `GET /api/v1/rag/ingestions/{job_id}`
- `POST /api/v1/rag/ingestions/{job_id}/retry`
- `POST /api/v1/rag/collections/{collection_id}/search`
- `POST/GET /api/v1/rag/runs`
- `GET /api/v1/rag/runs/{run_id}`

## Verification

- Focused Python persistent-RAG/parser/pgvector suite: **62 passed, 2 skipped**; an independent final rerun of the parser/RAG/writer subset passed **19**, with the same **2 database-gated skips**. The skipped cases require an isolated migrated pgvector test database.
- Full Python suite: **1,330 passed, 20 skipped, 9 deselected**.
- Full frontend Vitest: **300 passed across 38 files**. TypeScript, ESLint, and Vite production build passed.
- Ruff check/format and mypy passed; `uv audit --locked` found no known advisories in 99 locked packages.
- Migration 0021 was **not applied**. PostgreSQL port 5433 is reachable, but the isolated pgvector test port 55432 is not listening and no trusted test DSN is configured. Development data was not modified.
- Browser workflow, migration execution, vector write/read, API restart persistence, and answer generation against persistent PostgreSQL remain unverified. The currently running Studio API was not restarted, so it does not yet serve these new routes.

## Limits and deployment

The Studio service requires trusted `AGENTRIX_DATABASE_URL` and `AGENTRIX_STUDIO_RAG_OWNER_ID` configuration plus the `rag` extra. The owner setting represents a local single-owner boundary; it is not a hosted multi-tenant identity bridge. Deterministic fake embeddings are repeatable test fixtures and do not establish semantic retrieval quality. PDF parsing enforces upload, page, and extracted-text bounds but does not provide OS-level CPU/memory isolation against decompression bombs. Run evaluation is truthfully `UNAVAILABLE` until an evaluator is configured. No paid provider calls or production-readiness claim are included.
