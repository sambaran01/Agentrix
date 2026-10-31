# M11.1 Runtime Acceptance

**Verdict: PARTIAL PASS — owner persistence and coordinator regressions pass; no coordinator-backed four-node inference execution was performed.**

## Implemented

- `workflow_runs.owner_credential_id` nullable migration with no historical backfill.
- Immutable owner trigger.
- `WorkflowGraphCreate::with_owner` and repository insertion support.
- New `POST /v1/workflows` uses the existing operator-authenticated route group and persists that server-derived identity for graph and legacy-chain submissions.
- Added `workflow_inference_attempts` and append-only `workflow_inference_events` schema for planned dispatch states.
- Added PostgreSQL regressions for owner persistence/immutability, ownerless legacy rows, anonymous submission denial, and API owner binding.

## Not implemented

- Four executable handlers are not registered in the coordinator allowlist/worker process.
- Saved encrypted credentials are not resolved for a current worker attempt.
- Python worker transport remains PURE-only and cannot securely execute BYOK inference.
- Inference-attempt schema has no runtime transition/API implementation and does not gate provider dispatch.
- Durable LLM outputs, traces, strict replay, and Studio execution history are unverified.
- M7 owner isolation on workflow inspection/result APIs is incomplete.

## Verification

Commands and results:

```powershell
cargo fmt --all -- --check
# passed
cargo test --target-dir target/m11-acceptance -p agentrix-coordinator --lib
# 53 passed, 0 failed
cargo test --target-dir target/m11-acceptance -p agentrix-coordinator --test postgres_integration
# 32 passed, 0 failed against isolated agentrix_test_m11
```

The default AWS-LC/MSVC configuration first hit `LNK1114`; serial build with `AWS_LC_SYS_NO_ASM=1` and `CARGO_BUILD_JOBS=1` succeeded. Tests used a temporary login scoped to `agentrix_test_m11`, which was removed after the run.

No LLM execution IDs are claimed. No live inference calls were made. Existing local containers include PostgreSQL and Redis only; coordinator, workers, Studio API, and frontend are not running. Existing binaries were not restarted and do not contain these changes.
