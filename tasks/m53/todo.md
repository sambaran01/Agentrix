# M5.3 Scope and Acceptance Checklist

- [x] Inspect git status, `AGENTS.md`, the checked-in roadmap, relevant
  architecture/API/execution/replay/security/testing decisions, and accepted
  M5.1–M5.2 evidence.
- [x] Run independent read-only roadmap, backend/Python, and
  frontend/security/CI subagent audits.
- [x] Confirm `ROADMAP.md` has no M5.3 task or exit criterion; record this
  without treating deferred ideas as requirements.
- [ ] Obtain an explicit M5.3 roadmap definition or authorization to draft a
  roadmap amendment. **Blocking prerequisite for implementation.**
- [ ] Turn each approved requirement into an owner, files, and unit,
  integration, negative, and real-process/browser acceptance tests.
- [ ] Assign non-overlapping implementation and review workstreams only after
  the scope is defined.
- [ ] Implement and verify each approved vertical slice, preserving M1–M5.2.
- [ ] Run database-gated Rust/Python, worker-process, frontend, browser,
  dependency-audit, and whole-change checks; record exact outcomes and skips.
- [ ] Publish `docs/M5_3_ACCEPTANCE.md` and update `ROADMAP.md` only from
  verified milestone evidence.

No M5.3 product implementation, regression run, commit, or push is recorded by
this audit checklist.
