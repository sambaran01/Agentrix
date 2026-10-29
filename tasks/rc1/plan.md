# RC1 local release-candidate hardening plan

Baseline: `25d1b031e45238ebd5297d0273ac4ac907765809`, dirty tree including all
previous M9 and release-hardening work. Preserve it; do not commit or push.
This scoped plan leaves the existing M4.5 tasks/plan.md untouched.

1. Audit current evidence/manifests/security/RAG/packaging and record blocker
   severity, reachability, remediation, verification, residual risk and release impact.
2. Parallel initial work: Sol owns RSA disposition and coordinated Cargo changes;
   Luna owns the groundedness dataset/harness/tests/report; Luna owns licensing,
   clean Python installs and third-party/model/dataset license evidence. Root owns
   security review, infrastructure, regression orchestration and final integration.
3. Complete a generation-ready vertical pipeline using existing contracts. Inventory
   generation models first. No model download or cloud call without new authorization;
   if absent, finish code/negative tests/retrieval and state the exact approval blocker.
4. Rotate a completed slot into independent security review and then independent
   acceptance verification. Concrete defects require regression tests before fixes.
   No new providers/UI redesign or M7 semantic changes.
5. Serialize Cargo builds and process tests; use stable copied binaries on Windows.
   Start only label-owned, fixed-loopback disposable PostgreSQL/Redis. Coordinate
   agent database use and model inference to limit RAM pressure.
6. Verify supported Python/Rust/frontend profiles, online audits, clean installs,
   real workflow/M7/replay, semantic retrieval and browser checks. Every skip or
   blocked operation retains its literal status. No hosted CI.
7. Verify owned cleanup including anonymous volumes, retain redacted evidence,
   publish docs/RC1_RELEASE_ACCEPTANCE.md and current release gates. Update
   README/roadmap only from fresh evidence. No stable-v1 claim while gates remain.

Acceptance: all feasible phases have executed evidence, remaining technical,
environmental and owner-decision gates are explicit, and no unrelated state was changed.
