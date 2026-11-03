# M11.6.3 Persistent RAG Runtime Acceptance

**Verdict: PASS for local deterministic persistent-RAG acceptance.** This does
not establish production readiness or external-provider verification.

## Runtime and database

- Development database: `agentrix_dev`, role `agentrix_app`, PostgreSQL 18.6.
- `vector` extension: 0.8.7.
- SQLx migrations 0020 and 0021 are recorded successful in the development
  database. The schema was first exercised in the isolated `agentrix_test_m1163`
  database; development data was not reset.
- A pre-migration development dump was saved at the ignored path
  `target/agentrix-dev/m1163-pre-migration.dump` (1,062,429 bytes).
- The final read-only verification found the RAG collection, document, job,
  chunk, embedding, and run tables present. The final acceptance chunk uses 32
  dimensions and remains queryable after Studio API restart.

## Studio API and authentication

The current Studio API on `127.0.0.1:8766` serves `/api/v1/rag/*`. Its health
route returned 200; an unauthenticated collection request returned 401 rather
than 404. The API obtains the owner from the coordinator's short-lived HttpOnly
operator session and requires the session CSRF token for mutations. No static
owner ID or browser-supplied owner is used.

The local API process uses the repository virtual environment and the existing
ignored files `target/agentrix-dev/agentrix-dev.env` and
`target/agentrix-dev/m11-provider.env`. Values were not written to this report.
The coordinator remains on `127.0.0.1:8081`; its health endpoint reported
PostgreSQL and pgvector healthy and one of one Python workers healthy. Redis on
`127.0.0.1:60007` replied `+PONG`, but the coordinator reports Redis
`not_configured`; PostgreSQL polling fallback is active. Redis is not part of
this RAG acceptance path.

## End-to-end evidence

The Playwright workflow used the real Vite frontend, Studio API, coordinator
session, PostgreSQL, pgvector, and local OpenAI-compatible deterministic
fixture. No paid provider was called.

| Artifact | ID / observed value |
| --- | --- |
| Collection | `3dace513-796b-4d97-ac96-7a3ec10882f8` |
| Document | `c746f384-60ea-4c20-bde7-9d327c708316` |
| Ingestion job | `394c0f47-a34f-43cf-8c16-9aef5de0eba4` |
| RAG run | `1db1e4bb-2980-42af-8094-e0ec94a48dd7` |
| Indexed chunks | 1, embedding dimension 32 |
| Result | `COMPLETED`; “The return window is thirty days.” |
| Citation | The persisted `returns-policy.md` chunk, chars 0–74 |
| Provider/model | `local-fixture` / `agentrix-local-openai-v1` |
| Fixture-reported token use | 13 input, 10 output, 23 total |
| Persisted retrieval/generation latency | 82.94 ms / 607.71 ms |
| Evaluation | `UNAVAILABLE`, `NO_EVALUATOR_CONFIGURED` |

The answer, citation, retrieved evidence, usage, provider/model identity, and
latencies were persisted in PostgreSQL. The UI showed the generated answer,
source reference, and saved history. A browser reload loaded the same run.

### API restart and recovery

After the normal workflow, only the task-created acceptance job was changed to
persisted `INDEXING` state to represent a process interrupted at that point.
The Studio API was then actually restarted. The authenticated first RAG request
recovered that job to `FAILED/SERVICE_RESTARTED`; the UI exposed **Retry
ingestion**, the retry completed, and the original run remained accessible.
Final database verification showed the job and document `COMPLETED`, retry
count 1, and exactly one chunk. This is controlled persisted-state injection
plus a real service restart; it is not a forced OS-level kill during an active
embedding call.

The isolated PostgreSQL regression parametrizes all five recoverable states:
`QUEUED`, `PARSING`, `CHUNKING`, `EMBEDDING`, and `INDEXING`. Each is marked
recoverable after restart and retried without a duplicate chunk.

## Security and limitations

- Session/authentication unit tests cover missing cookie, invalid CSRF, and
  malformed authority responses. RAG tests reject browser-supplied owner IDs
  and hide cross-owner collections. pgvector tests verify owner-scoped writes,
  duplicate idempotency, and conflicting duplicate rollback.
- Markdown upload and retrieval were exercised through the browser. TXT,
  Markdown, and text-PDF parsing and malformed/oversized-input cases are covered
  by the Python parser tests; only Markdown was used in this live browser run.
- Deterministic hash embeddings are useful for reproducible plumbing checks;
  they do not establish semantic retrieval quality.
- No evaluator is configured, so no groundedness or relevance score is shown.
- External provider adapters and live-provider behavior were not exercised.
- Stage recovery tests reproduce persisted in-progress states; active-process
  termination at every ingestion instruction boundary was not performed.
- Redis was reachable but not configured in the coordinator. Polling fallback
  remains active.
- Production readiness is not assessed.

## Verification

- Isolated database RAG/auth/pgvector tests: **19 passed** before the final
  five-stage parameterization; the pgvector ingestion file then passed **12**
  tests including all five interrupted states.
- Full Python suite: **1,338 passed, 26 skipped, 9 deselected**. The skipped
  cases were reported by pytest as skips; they are not counted as passes.
- Ruff lint: passed. Ruff format check: **455 files already formatted**.
- mypy: passed with no issues across **140** Python SDK source files.
- Rust workspace: **252 passed, 16 ignored**; formatting and Clippy passed.
- Frontend: **304 Vitest tests passed**; typecheck, lint, and production build
  passed.
- Dependency audit: `uv audit --locked` reported **no known vulnerabilities
  among 99 audited packages** at the time of this run.
- Real browser flow: upload/retrieval/generation **1 passed**; post-restart
  recovery/retry/history **1 passed**.
- Authenticated RAG route: 401 when unauthenticated, collection and document
  operations successful with a valid coordinator session.

Screenshots and the machine-readable ID record are private ignored artifacts in
`target/m1163-rag-browser/`; they are not source-controlled.

The full Python run initially encountered one intermittent Windows loopback
RST in the local provider's invalid-credential test. The test fixture now
consumes the request body before returning 401, avoiding a reset caused by
closing a socket with unread body bytes. Repeated focused runs passed after this
change, and the subsequent full Python suite passed.
