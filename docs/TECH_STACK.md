# Technology stack and introduction gates

| Technology | Responsibility | First needed | Why |
|---|---|---|---|
| Python 3.12+ | SDK, local runner, simulator, workers | M1 | Agent ecosystem and quick iteration |
| uv | Workspace, lockfile, reproducible dev environment | M1 | Fast, consistent packaging |
| Pydantic v2 | Versioned contracts and validation | M1 | Strict typed schema |
| Typer | CLI | M1 | Typed command surfaces |
| pytest | Unit/integration tests | M1 | Established testing tools |
| Ruff | Lint/format | M1 | Low-friction quality gate |
| mypy | Static checks | M1 | Public API safety |
| HTTPX (optional `durable` extra) | Async Python client for the Rust `/v1` workflow API | M3.5 | Connection pooling and typed HTTP/JSON calls without adding a core SDK dependency |
| LangGraph/LangChain | Optional adapters | M2+ | Interoperate, don't replace |
| Rust stable toolchain and Cargo | Shared Rust domain types and coordinator foundation | M3.1 | Explicit ownership and strong types for systems infrastructure; workload performance must be measured |
| Tokio | Rust async runtime and bounded service lifecycle | M3.1 | Async HTTP service and graceful shutdown |
| Axum | Rust health/version service and later backend APIs | M3.1 | Typed HTTP service surfaces |
| tower / tower-http | Rust HTTP middleware | M3.1 | Reusable middleware and request tracing |
| PostgreSQL | Authoritative durable workflow/step state and event history | M3.2 | Transactional persistence and restart recovery |
| SQLx and SQLx migrations | Rust/PostgreSQL access and embedded schema migrations | M3.2 | Async PostgreSQL integration and versioned migrations |
| Serde / serde_json | Rust serialization and JSON | M3.1 | Health/error JSON and future versioned HTTP/JSON contracts |
| thiserror / anyhow | Rust domain/library and application-level errors | M3.1 | Explicit typed errors with application context |
| tracing / tracing-subscriber | Rust structured logging | M3.1 | Request spans and service lifecycle diagnostics |
| HTTP/JSON (versioned) | Python SDK and Python/Rust workers ↔ Rust coordinator | M3.5 / M4.1–M4.3 | Workflow API plus authenticated `worker-protocol/v1`; additive runtime feature negotiation; workers never connect to PostgreSQL |
| `agentrix-protocol` | Shared Rust worker wire models (`worker-protocol/v1`, `task_execution_v1`, `python_execution_v1`) | M4.1–M4.3 | Shared coordinator/Rust worker contract and Python-compatible JSON fixtures |
| `agentrix-worker` | Separate Rust registration, heartbeat, and opt-in pure-handler execution executable | M4.1–M4.2 | Independent process lifecycle and execution; PostgreSQL remains coordinator-only |
| Python worker runtime | Optional `agentrix[worker]`, HTTPX, async runtime, bounded sync pool | M4.3 | Runs only locally registered trusted `python.*` pure handlers; uses Rust-owned claims, retries, leases, and results |
| LangChain Core / LangGraph | Optional Python adapters (`langchain`, `langgraph` extras) | M2.4 / M4.3 | Existing local integrations plus trusted, locally constructed remote handler wrappers; no mandatory framework dependency |
| tonic / Prost | Optional future Rust RPC | M3+ only if justified | Adopt only for demonstrated protocol requirements |
| cargo test / cargo fmt / cargo clippy | Rust tests, formatting, linting | M3.1 | Rust quality gates begin with the Rust workspace |
| OpenTelemetry SDK/exporters | Optional Python/Rust external trace export | M4.5 | Optional OTLP exporter and payload-free spans are locally tested; queues, batches, and request/flush waits are bounded; queue/drop counters are unavailable |
| React/TypeScript/Vite | Loopback developer console | M5.1 | Local workflow, trace, worker, evaluation, and system inspection |
| TanStack Query / React Router / Vitest | Console data fetching, routing, and tests | M5.1 | Bounded polling, shareable URLs, and frontend verification |
| Tailwind/shadcn/ui | Not selected | Deferred | M5.1 uses small custom accessible components |
| React Flow | Not selected | Deferred | Workflow DAG visualization remains later M5 scope |
| Redis Streams | Worker notifications/coordination | M6 | Horizontal scaling; never source of truth |
| Docker Compose | Local multi-service setup | M3+ | Reproducible integration environment |
| Qdrant / pgvector | Optional managed retrieval adapters | M4.4 | In-memory Qdrant, read-only pgvector; not coordinator storage; Chroma support removed during release hardening |
| GitHub Actions | CI | M1 | Automated verification |

## Deliberately deferred
Kubernetes, service mesh, hosted auth, managed queues beyond the M6 Redis Streams coordination role, cloud billing. Introduce only with measurable need.

## Dependency boundaries
Core Python `agentrix` imports no optional agent framework or HTTP client. Use extras for durable client, worker, and framework integrations. M1/M2 local artifacts live under `.agentrix/runs/`; PostgreSQL is authoritative for durable workflows. Never use Redis alone for persisted workflow truth. The Rust backend owns durable scheduling and state; durable execution requires a supported PostgreSQL deployment. M4.3 Python workers execute only trusted, explicitly registered pure handlers through the existing fenced protocol. Remote Rust and Python dispatch are opt-in and gated by coordinator allowlists. Neither runtime receives executable workflow payloads or direct database access. Core Python installs do not require Docker, PostgreSQL, OpenTelemetry Collector, Chroma, Qdrant, or cloud LLM credentials.

## Decisions to revisit
Consider tonic/Prost only if measured worker-protocol requirements justify RPC; object storage for large traces; dashboard deployment mode. Record implementation decisions without changing the defined system boundaries.
## M4.4 optional retrieval dependencies
The qdrant extra contains the Qdrant client and supports its in-memory local
mode; pgvector contains psycopg and the pgvector Python client for the read-only
adapter and requires a caller-provisioned PostgreSQL vector extension. The rag
extra aggregates these two integrations. Chroma support and its extra were
removed because no patched dependency was available; the compatibility class
fails closed with migration guidance. See ADR-045 and
[security findings](RELEASE_SECURITY_FINDINGS.md). None is a core dependency,
and none replaces the Rust coordinator database.

## M4.5 observability status
Rust `tracing` remains the logging foundation; optional OpenTelemetry SDKs
bridge Rust tracing and Python spans to OTLP. External export is disabled by
default. PostgreSQL persists bounded diagnostic summaries separately from
authoritative events, with indexed retention. Framework callbacks cover only
observed APIs, not arbitrary internal or unmanaged operations. Do not equate a
diagnostic trace with an M2 replay recording or universal execution coverage.
M4.5 passed local technical acceptance; the M4.6 local stress results and
fault/recovery evidence are in `docs/M4_DISTRIBUTED_RELIABILITY_ACCEPTANCE.md`.
M4.6 and M5.1 technical acceptance passed locally. The console uses no new
backend service: a loopback Vite proxy forwards same-origin read-only requests
to the Rust coordinator. PostgreSQL remains authoritative. The UI does not
claim RAG ranking scores or host-resource values that are not persisted by the
backend. M5.2 and hosted deployment remain unstarted; hosted CI is unverified.
