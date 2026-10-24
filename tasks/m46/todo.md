# M4.6 Task List

## Foundation and DB runner
- [x] Create a disposable loopback pgvector runner with bounded startup, sanitized logs, random task-owned credentials, and `finally` cleanup.
- [x] Run Rust DB/process tests, Python durable E2E, and all Python tests with `AGENTRIX_TEST_DATABASE_URL`, `AGENTRIX_DURABLE_TEST_DATABASE_URL`, and `AGENTRIX_PGVECTOR_TEST_DSN` set.

## Correctness and security
- [x] Build endpoint security matrix and run the covered route negative cases (credentials, malformed/oversized payloads, generations, fences, replayed results, and cross-workflow diagnostics).
- [x] Verify durable state invariants and effect-ledger outcomes with real PostgreSQL in covered process/integration scenarios.
- [ ] Complete the full crash/recovery matrix. Worker crash/reclaim, coordinator restart, duplicate result acknowledgment, cancellation, and PostgreSQL restart/reconnect passed; registration/claim/renewal/upload boundaries and several database pressure faults remain untested.
- [ ] Verify OTLP bounds, failure isolation, graceful process shutdown under exporter failure, and synthetic-secret redaction. Bounds, failure isolation, and storage/API/CLI/export redaction passed; end-to-end graceful shutdown latency under outage remains unmeasured.

## Performance and release
- [x] Add/run distributed deterministic stress harness for baseline 10, moderate 50, stress 100, and sustained 600 seconds; raw JSON is under ignored `target/`.
- [x] Run exact locked dependency audit and clean core/non-Chroma extra wheel installs. The audit exits 1 for 8 records across 4 Chroma advisories with no fix versions.
- [x] Exercise optimized coordinator/worker processes, Python durable client, and core plus `otel,qdrant` wheel artifacts.

## Documentation and gates
- [x] Update acceptance report and related docs only from verified evidence; technical acceptance remains open due explicit test gaps.
- [x] Run final requested Rust/Python regression gates and `git diff --check` after all source and documentation edits.
- [x] Keep technical/security/hosted CI/production verdicts separate; preserve M5 as not started.
- [ ] No commit, push, publication, or host PostgreSQL modification.
