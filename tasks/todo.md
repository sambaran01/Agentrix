# M4.5.2 Task Checklist

- [x] Audit repository state, required docs, existing process tests, temporary credentials, and disposable PostgreSQL options.
- [x] Implement the combined multi-worker real-process acceptance suite and deterministic worker fixtures.
- [x] Implement the disabled/local/OTLP benchmark and local OTLP receiver.
- [x] Add explicit telemetry queue, batch, timeout, receiver, and deterministic RAG evaluation checks.
- [x] Update M4.5 observability acceptance and test-strategy documentation with exact commands and metric limitations.
- [x] Run checks that do not require PostgreSQL; record the locked dependency audit result.
- [ ] Run PostgreSQL-backed Rust/Python acceptance, retention, coordinator restart, and the benchmark against an accessible disposable loopback database.
- [ ] Verify end-to-end exporter shutdown against a live or unavailable collector.
- [ ] Mark M4.5 technically accepted only after the database-backed process matrix, benchmark, and all gates pass.

**Current state:** M4.5 is not technically accepted locally. The task-owned PostgreSQL cluster could not bind to loopback, Docker was unavailable, and the host database service was not modified. See `docs/M4_OBSERVABILITY_ACCEPTANCE.md` for counts and exact blockers.
