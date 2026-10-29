# Release hardening execution plan

Baseline HEAD: `25d1b031e45238ebd5297d0273ac4ac907765809`.
Preserve the existing dirty M9 roadmap/report, retry test fix, smoke proposal,
script/tests, and pre-existing `.agentrix/` data. No hosted CI, commit/push,
cloud infrastructure or paid model calls. Model downloads require approval.

1. Audit and parallel discovery: Sol owns dependency remediation/manifests/locks,
   Sol owns M7 acceptance/tests and its report, Luna owns semantic RAG corpus,
   evaluation harness and its report. Root owns infrastructure, package/license
   audit, integration and final report. Production M7 fixes require demonstrated
   defects and preserve the existing authorization model.
2. Start uniquely named, loopback-only disposable pgvector/Redis containers from
   cached images. Allocate separate databases/schemas per agent. Never modify
   existing local databases or unrelated containers. Serialize service mutations.
3. Resolve security dependencies before final environment sync/package builds.
   Chroma: patched compatible release, otherwise remove vulnerable optional
   support with explicit compatibility documentation. RSA: examine active chain,
   fix feature/dependency selection without suppression. Refresh audit databases.
4. Execute M7 backend/process/browser scenarios and real semantic retrieval where
   an actual embedding model is available/approved. Continue dataset and contract
   work while any download approval is pending. Keep generated/mock evidence
   distinct from real embedding quality and groundedness.
5. Rotate completed agent slots into clean wheel/sdist/install/license/DX audit
   and independent acceptance review. Root integrates fixes and checks SDK,
   Rust debug/release, frontend, replay, worker and migration acceptance.
6. Run final supported-profile tests, online dependency audits, clean install
   smokes and actual browser checks after integration. Retain exact failures,
   skips, blockers, versions and commands. Cleanup only owned resources.
7. Publish docs/RELEASE_HARDENING_ACCEPTANCE.md and update README/roadmap only
   for verified gates. Licensing intent, model approval, unresolved advisories
   or unsupported runtimes remain explicit release blockers; no stable v1 claim.
