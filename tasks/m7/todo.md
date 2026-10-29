# M7 Implementation and Acceptance Checklist

## Roadmap and trust contract

- [x] Reconcile M5.1/M5.2 acceptance; record that M5.3 was never approved.
- [x] Define M7 scope, exclusions, and acceptance criteria in ROADMAP.md.
- [x] Record ADR-040 trust model before product implementation.
- [x] Create requirements-to-tests matrix and ownership/sequence plan.
- [x] Implement policy API and coordinator policy evaluation.
- [x] Implement durable PostgreSQL approval state, audit, expiry, and concurrency.
- [x] Implement explicitly provisioned local operator credential and protected APIs.
- [x] Integrate claim/start enforcement, cancellation, retries, recovery, and stale-generation fencing. The M7 process case rejects stale start/result submissions and confirms there is no authoritative handler-start receipt or external-operation record.
- [x] Implement frontend approval inspection and memory-only credential UX.
- [x] Implement typed Python policy configuration and regression coverage.
- [x] Add migrations and database-gated tests.
- [x] Run M7 real-process approval, provider-effect, restart, and stale-generation scenarios using disposable PostgreSQL.
- [x] Run authenticated real-browser approval, decision/history, and reconnect acceptance using a locally provisioned operator credential. See `docs/RELEASE_M7_ACCEPTANCE.md` for the 2026-10-28 isolated Edge evidence.
- [x] Run M6 dispatch-boundary recovery regressions.
- [x] Run full Rust/Python/frontend verification and locked dependency audit at the original M7 review. Current release checks and audit disposition are tracked separately in `docs/RELEASE_M7_ACCEPTANCE.md` and the consolidated release report.
- [x] Complete independent architecture/security/evidence review. The stale-fence and authenticated browser inspection/decision/history/reconnect cases are now verified; see `docs/RELEASE_M7_ACCEPTANCE.md`.
- [x] Publish docs/M7_APPROVAL_ACCEPTANCE.md and update roadmap status from evidence.

## Separate gates

- [x] Technical acceptance: all mandatory M7 criteria with reproducible evidence. See `docs/RELEASE_M7_ACCEPTANCE.md`; release security, hosted CI, and production readiness remain separate gates.
- [ ] Release security: the current Python audit is clean after Chroma removal; the inactive optional SQLx MySQL RSA advisory remains for consolidated disposition.
- [ ] Hosted CI: verified hosted runs.
- [ ] Production readiness: separate operational/security assessment.

No commit, push, or M8 work is authorized.
