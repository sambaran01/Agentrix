# M4.4 RAG Acceptance Evidence

**Assessment date:** 2026-10-24
**Technical status:** Accepted locally
**Release security:** Blocked pending patched Chroma dependency or explicit
human risk acceptance
**Hosted CI:** Unverified

This report records M4.4.1 verification evidence. It does not claim production
readiness or hosted GitHub Actions success.

## Environment and database isolation

- Windows, CPython 3.12.10, Rust 1.99.0, Cargo 1.99.0, uv 0.13.5, Docker
  29.8.2.
- The installed PostgreSQL 18 service was running on the host, but no disposable
  test credentials/DSN were configured. It was not used or modified.
- Docker was available. A loopback-bound disposable container using
  `pgvector/pgvector:pg16` supplied PostgreSQL 16.15 with pgvector 0.8.7.
  The image used its anonymous, container-scoped PostgreSQL data volume. Tests
  used database `agentrix_test_m44_1` via port 55433, isolated from the host
  service and application data. After acceptance, the named `--rm` container
  and its anonymous volume were removed; post-cleanup inspection found neither.
- `AGENTRIX_DURABLE_TEST_DATABASE_URL`, `AGENTRIX_TEST_DATABASE_URL`,
  `AGENTRIX_DATABASE_URL`, and `AGENTRIX_PGVECTOR_TEST_DSN` were set only for
  local acceptance commands. The independent Python worker process had the
  database variables removed; it communicated only with the Rust coordinator.

## Verification matrix

| Requirement | Status | Evidence |
|---|---|---|
| Chroma integration | PASS | `uv run pytest -q tests/test_vectordb_integrations.py -ra`: 9 passed; local ephemeral collection, no Chroma server/cloud. |
| Qdrant integration | PASS | Same 9-test integration file; Qdrant in-memory collection, no cloud service. |
| pgvector integration | PASS | Same 9-test integration file against real PostgreSQL 16.15 + vector 0.8.7; see details below. |
| Distributed RAG | PASS | `.\.venv\Scripts\python.exe -m pytest -q tests/test_durable_e2e.py -ra`: 9 passed using real coordinator/PostgreSQL and independent worker process; fault matrix persisted results and events. |
| Full Rust workspace | PASS | Formatting, Clippy, workspace tests (138 passed, 2 ignored by default), and build all exit 0; ignored worker-process acceptance then explicitly passed 2/2. |
| Python suite | PASS | `uv sync --locked --all-packages --all-extras`, Ruff, format, mypy, and full `uv run pytest -ra`: all passed; 371 tests passed. |
| Packaging matrix | PASS | Built fresh 0.1.0 wheel; clean core, `rag`, `chroma`, `qdrant`, `pgvector`, and all-extras environments each passed `uv pip check`, installed CLI `--help`, and expected import checks. |
| Dependency audit | BLOCKED | `uv audit --locked` exited 1: 8 records covering 4 distinct unresolved Chroma advisories, no fixed versions. CI ignores exactly those IDs; this is not a clean audit or approved exception. |
| Hosted CI | UNVERIFIED | No hosted workflow run was inspected; `gh` CLI is unavailable. |

### Real pgvector evidence

`tests/test_vectordb_integrations.py::test_pgvector_read_only_query_against_disposable_database`
used the real `vector` extension, seeded three deterministic four-dimensional
vectors/documents, and issued real cosine, Euclidean, and dot-product searches.
It checked ordering and score semantics, metadata and document identity,
parameterized metadata filtering (including injection-like input), dimension
mismatch rejection, unsafe identifier rejection, and a read-only connection.
It verified seed rows were unchanged and removed its uniquely named table. The
initial run exposed the adapter passing a tuple to `pgvector.Vector`; the
adapter now constructs `Vector(list(vector))`. The real test passed. No mock
substituted for pgvector.

### Distributed RAG and process evidence

The Python E2E suite started the built Rust coordinator against disposable
PostgreSQL and launched the installed `agentrix worker start` console script as
an independent OS process. The worker had no PostgreSQL DSN and used only
allowlisted local Python handler code. The real workflow persisted seven
sequential LangGraph RAG outputs, attempts, and ordered completion events:

1. Healthy retrieval produced a valid observed-policy citation.
2. Empty retrieval abstained.
3. Irrelevant-document injection lowered retrieval evaluation and produced a
   regression comparison.
4. Stale policy evidence abstained.
5. Contradictory evidence abstained.
6. Retrieval timeout followed the configured insufficient-evidence fallback.
7. Unsupported citation evidence failed the deterministic supported-citation
   check.

`tests/test_durable_e2e.py` completed 9/9 tests, including independent Python
and Rust workers, mixed Rust/Python/LangGraph execution, a worker process kill
followed by pure-handler lease recovery, coordinator restart, cancellation,
and the RAG fault matrix. The Rust/PostgreSQL integration suite additionally
exercised capability dispatch, concurrent claims, old fencing-token rejection,
stale registration rejection, and duplicate result-submission acknowledgments.
The two ignored Rust process tests were explicitly run and passed 2/2.

This evidence establishes these local test paths only. It does not prove
exactly-once handler invocation, external-effect safety for unsupported
effectful handlers, arbitrary network isolation, or production-scale behavior.

## Security advisory assessment

The locked optional package is `chromadb==1.5.9`. `uv audit --locked` exited 1
and emitted eight vulnerability records because two IDs were duplicated; the
four unique advisories all report no fixed release. OSV marks 1.5.9 as the last
affected version. PyPI's visible release history and the upstream tracking
issue showed 1.5.9 as latest on 2026-10-24.

| Advisory | Severity | Affected behavior | Local exposure assessment |
|---|---:|---|---|
| `PYSEC-2026-311` / `CVE-2026-45829` | Critical, 9.3 | Pre-auth code injection through collection creation using an untrusted model repository and `trust_remote_code=true`. | The default ephemeral adapter does not set `trust_remote_code` or run a server. No exploitability test was performed. |
| `PYSEC-2026-3813` / `CVE-2026-45830` | High, 8.8 | Authenticated cross-tenant collection read/write/update/delete. | Local ephemeral use does not exercise multi-tenant server authorization. Caller-supplied Chroma clients remain possible. |
| `PYSEC-2026-3814` / `CVE-2026-45833` | Critical, 9.4 | Authenticated collection-update code injection with `trust_remote_code=true` and update permission. | Default adapter does not set this flag or expose an update endpoint. No exploitability test was performed. |
| `PYSEC-2026-3815` / `CVE-2026-45831` | High, 8.8 | SimpleRBAC authorization does not scope permissions to tenant/database/collection. | The default ephemeral test path does not enable SimpleRBAC; server deployments remain exposed. |

This is not a comprehensive exploitability assessment. Installing or testing the
optional extra does not fix the package. CI's `--ignore-until-fixed` list is
restricted to these four IDs so other advisories still fail; it is an explicit
exception, not a clean security scan. **Release is blocked** until a patched
dependency is available or a human approves a narrowly scoped risk acceptance.
The agent did not grant that approval. Avoid exposing Chroma's Python server
and do not enable `trust_remote_code` for untrusted repositories.

Sources checked on 2026-10-24: [OSV PYSEC-2026-311](https://osv.dev/vulnerability/PYSEC-2026-311),
[OSV PYSEC-2026-3813](https://osv.dev/vulnerability/PYSEC-2026-3813),
[OSV PYSEC-2026-3814](https://osv.dev/vulnerability/PYSEC-2026-3814),
[OSV PYSEC-2026-3815](https://osv.dev/vulnerability/PYSEC-2026-3815),
[PyPI ChromaDB release history](https://pypi.org/project/chromadb/), and
[upstream tracking issue #7909](https://github.com/chroma-core/chroma/issues/7909).

## CI and remaining blockers

`.github/workflows/ci.yml` provisions a disposable pgvector service, explicitly
runs the Chroma/Qdrant/pgvector integration file, runs the full Python and Rust
suites, and runs PostgreSQL-backed Python worker E2E plus the distributed RAG
fault matrix. The dependency audit exception is visibly limited to the four
known IDs. These are workflow definitions only; no hosted run is claimed.

Remaining release blockers and caveats:

- Chroma's four unpatched advisories require upstream fixes or human-approved
  risk acceptance.
- Hosted GitHub Actions remains unverified.
- Evidence is local to this Windows/Docker environment and the selected
  disposable PostgreSQL image; it is not a production readiness claim.
- Retrieved text remains untrusted. Citation membership and fixture-based
  checks do not prove semantic grounding or prompt-injection resistance.
- Distributed handlers remain trusted code; unmanaged network operations are
  not intercepted, and effectful remote execution remains unsupported.

M4.4 is technically accepted locally. M4.5 and M4.6 remain not started.
