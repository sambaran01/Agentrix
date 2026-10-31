# M11 Security Acceptance

**Verdict: PARTIAL — dataflow and existing vault database tests are verified; worker credential resolution is not implemented.**

## Implemented security properties

- Typed references are recognized only with explicit workflow `dataflow_version: 1`; legacy strings are never interpolated.
- A step may reference only workflow input or outputs from direct declared dependencies in the same run.
- Outputs are selected with JSON paths; no JavaScript/Python evaluation or expression engine is used.
- Values are resolved in the coordinator's PostgreSQL claim transaction, after dependency completion is checked.
- Resolved inputs are persisted on their attempt and protected by the existing attempt/lease/fencing flow.
- M7 policy fingerprinting is computed over the actual resolved input before the worker is authorized to execute it.
- Invalid resolution fails closed with a sanitized error code; secret-bearing values are not included in that error/event metadata.
- Existing 1 MiB payload and 64-level nesting limits apply to resolved inputs.
- The newly added offline fixture registry accepts no API key or arbitrary provider URL. It is pure test support and does not resolve or transmit saved credentials.

## Not accepted / not verified

- No provider credential is resolved for workers; no new plaintext-secret transport path was introduced.
- No M11 model call, RAG, or effectful tool path exists to security-test end to end.
- PostgreSQL test `encrypted_provider_credentials_are_owner_scoped_and_replaceable` passed as part of the 30-test integration run against isolated `agentrix_test_m11`. This verifies the tested database path, not worker access.
- The run record has no owner credential ID, and worker assignments have no credential reference. A secure attempt-bound worker resolver therefore cannot be claimed. Adding a generic secret-return endpoint would be unsafe and was not done.
- No cross-user worker credential isolation, secret redaction in durable model traces, replay redaction, or attempt-bound credential access test exists yet.
- The fixture tests prove no live provider access is required for deterministic handler behavior. They do not prove credential resolution, coordinator registration, or durable worker execution.
- TLS, multi-user ownership, worker credential isolation, replay redaction for durable runs, and approval execution across the proposed new nodes are not accepted by this slice.

## Reproduction

Run the pure resolver tests:

```powershell
cargo test -p agentrix-coordinator --lib dataflow::tests
```

The latest integration run used an isolated database named `agentrix_test_m11`
and a test-only login scoped to that database. To reproduce when that local
test database exists, set `AGENTRIX_TEST_DATABASE_URL` without echoing it and
run:

```powershell
cargo test -p agentrix-coordinator --test postgres_integration versioned_dataflow
```

For the full verified run, the command was
`cargo test -p agentrix-coordinator --test postgres_integration --target-dir target/m11-acceptance`
with the same isolated database URL in the process environment; result: 30
passed, 0 failed. The test-only login setup and database creation are described
in `M11_IMPLEMENTATION_REPORT.md`.

The integration harness creates and drops a unique test schema, but the
database must be isolated and designated for tests. Never point it at the
running Studio/coordinator database.
