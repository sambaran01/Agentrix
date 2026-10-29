# M10 Campaign A execution plan

Scope: adversarial security/correctness only; preserve existing RC1 dirty tree.
No live providers, models, hosted CI, commits, cloud or unrelated resources.

1. Architecture/threat inventory and baseline manifest (root). Model local processes and installed tools as trusted; HTTP/browser/content and external transports untrusted.
2. Parallel API/M7 (Luna m10_api), replay/secrets/tool boundaries (Luna m10_replay), Studio (Luna m10_studio). Each owns named tests/docs; coordinate production fixes before editing.
3. Root owns disposable loopback PG/pgvector + Redis, new seeded database state/concurrency tests, process/chaos matrix and runtime evidence. Heavy Rust builds serialized, memory bounded.
4. Reproduce confirmed bugs red; apply minimal fixes; green focused regression. No semantic relaxation.
5. After an initial stream finishes, assign Luna distributed/chaos verification and separate independent remediation audit. Test actual stack/browser plus deny-network replay; classify every requested scenario.
6. Full supported Python/Rust/frontend regression, security audits, source manifest, owned cleanup and final docs/M10_CAMPAIGN_A_ACCEPTANCE.md with PASS/FAIL/BLOCKED/NOT TESTED/NOT APPLICABLE.

Acceptance: confirmed critical/high defects fixed or release blockers; no invented passes. Real DB/worker failure boundaries, policy enforcement, artifact integrity and browser behavior require direct evidence. Deterministic fakes never prove real-model safety. Incomplete older tasks/plan.md is preserved; this task uses tasks/m10-a/.
