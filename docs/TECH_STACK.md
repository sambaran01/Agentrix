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
| LangGraph/LangChain | Optional adapters | M2+ | Interoperate, don't replace |
| Rust stable toolchain and Cargo | Durable coordinator, scheduler, backend APIs | M3 | Explicit ownership and strong types for systems infrastructure; workload performance must be measured |
| Tokio | Rust async runtime and bounded scheduling | M3 | Async execution for coordinator and backend services |
| Axum | Rust HTTP server and API routing | M3 | Typed HTTP service surfaces |
| tower / tower-http | Rust HTTP middleware | M3 | Reusable middleware and request-layer composition |
| PostgreSQL | Authoritative durable state, transactions, leases, events | M3 | Recovery and consistency |
| SQLx and SQLx migrations | Rust/PostgreSQL access and schema migration | M3 | Async PostgreSQL integration and versioned migrations |
| Serde / serde_json | Rust serialization and JSON | M3 | Versioned HTTP/JSON and persisted payload contracts |
| thiserror / anyhow | Rust domain/library and application-level errors | M3 | Explicit typed errors with application context |
| tracing / tracing-subscriber | Rust structured logging | M3 | Correlated operational diagnostics |
| HTTP/JSON (versioned) | Rust coordinator ↔ Python worker protocol | M3 | Explicit initial service boundary across languages |
| tonic / Prost | Optional future Rust RPC | M3+ only if justified | Adopt only for demonstrated protocol requirements |
| cargo test / cargo fmt / cargo clippy | Rust tests, formatting, linting | M3 | Rust quality gates when Rust implementation begins |
| OpenTelemetry | Python/Rust traces and metrics | M5 | Cross-component observability |
| React/TypeScript/Vite | Local dashboard | M5 | Browser debugging experience |
| Tailwind/shadcn/ui | UI implementation | M5 | Consistent components |
| React Flow | DAG visualization | M5 | Workflow graph |
| Redis Streams | Worker notifications/coordination | M6 | Horizontal scaling; never source of truth |
| Docker Compose | Local multi-service setup | M3+ | Reproducible integration environment |
| Qdrant | Optional RAG test target | M2+ | Integration, not a core requirement |
| GitHub Actions | CI | M1 | Automated verification |

## Deliberately deferred
Kubernetes, service mesh, hosted auth, managed queues beyond the M6 Redis Streams coordination role, cloud billing. Introduce only with measurable need.

## Dependency boundaries
Core Python `agentrix` package should import no optional agent framework. Use extras for integrations. M1/M2 local artifacts live under `.agentrix/runs/`; M3 PostgreSQL is authoritative for durable workflows. Never use Redis alone for persisted workflow truth. The Rust backend does not absorb Python agent execution; the two communicate through the versioned HTTP/JSON worker protocol.

## Decisions to revisit
Consider tonic/Prost only if measured worker-protocol requirements justify RPC; object storage for large traces; dashboard deployment mode. Record implementation decisions without changing the defined system boundaries.
