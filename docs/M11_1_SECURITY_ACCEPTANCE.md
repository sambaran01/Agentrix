# M11.1 Security Acceptance

**Verdict: PARTIAL PASS — authenticated owner binding and existing vault tests pass; attempt-scoped worker credential delivery and inference dispatch are not accepted.**

## Implemented in this revision

- New API workflow submissions are behind the existing operator authentication middleware. Identity is obtained from the persisted operator authority/session, never from request JSON.
- Authenticated submissions persist `owner_credential_id` on the run. A PostgreSQL trigger prevents owner mutation. Existing rows remain NULL and are not backfilled.
- A forward migration adds durable inference-attempt and append-only inference-event storage. No worker can currently create or update these records through an authorized attempt contract.
- No credential is returned to Studio and no plaintext credential delivery path was introduced.

## Not implemented / not accepted

- Worker attempt authorization and encrypted secret envelope delivery.
- Credential owner/provider/revocation checks at the worker dispatch boundary.
- Durable state transitions and explicit recovery API for inference ambiguity.
- Runtime live-call gate and atomic shared-budget admission at provider dispatch.
- Secret canary coverage across real worker logs, DB execution artifacts, traces, and replay.
- Run read endpoints do not yet enforce workflow owner access. The new submit path binds identity, but complete owner isolation is not established.

The app-layer AEAD envelope described in `M11_1_INFERENCE_ARCHITECTURE.md` is a required next step before any worker can receive provider secret bytes. No unauthenticated plaintext endpoint was added.

## Tests

- `cargo test --target-dir target/m11-acceptance -p agentrix-coordinator --test postgres_integration`: **32 passed, 0 failed** against isolated `agentrix_test_m11`. This includes owner immutability, anonymous submission denial, authenticated API owner binding, vault isolation/replacement, and dataflow integration.
- `cargo test --target-dir target/m11-acceptance -p agentrix-coordinator --lib`: **53 passed, 0 failed**.
- `cargo fmt --all -- --check`: passed.
- Default AWS-LC/MSVC build initially failed with `LNK1114`; serial build with `AWS_LC_SYS_NO_ASM=1` and `CARGO_BUILD_JOBS=1` succeeded.
- No live inference calls were made.
