# M6 task list

- [x] Read the M6 roadmap and relevant architecture, security, benchmark, and implementation sources.
- [x] Delegate independent architecture, backend, Python/frontend, security, and acceptance audits; note the backend audit usage-limit interruption.
- [x] Produce a requirements-to-tests matrix and implementation plan.
- [x] Resolve the supported effect cohort and provider-side effect audit source without changing the remote pure-handler restriction: separate local Rust idempotent-effect cohort approved.
- [x] Finalize bounded loopback Redis hint design and record the decision.
- [x] Implement Redis hint publisher/subscriber, PostgreSQL fallback, hint rate limits, and focused unit tests.
- [x] Correctly treat Redis `XREAD BLOCK` nil responses as healthy idle time and add a focused classifier regression test.
- [x] Make the stress harness accept, validate, preflight, pass, and report loopback Redis configuration; require it in the M6 CI smoke command.
- [x] Add duplicate/forged-hint real-process tests and run real PostgreSQL outage fallback; duplicate/forged Redis runtime remains unrun without Redis.
- [x] Run Rust worker-process acceptance and existing process fault matrix against disposable PostgreSQL.
- [x] Add the separate Rust idempotent-effect provider audit and verify recovery across a real coordinator restart.
- [x] Add bounded sampled process-resource collection, deterministic restart hooks, benchmark tests, and CI smoke jobs.
- [ ] Run the deterministic 1,000-workflow fault/restart experiment and comparable baselines; blocked because pgvector is unavailable locally. Redis preflight has not been reached in this run.
- [ ] Verify Redis duplicate-delivery process tests and backpressure under a live Redis service.
- [ ] Run hosted M6 CI gates; hosted run remains unverified.
- [x] Publish interim M6 evidence, including unmeasured metrics, confirmed defects, and infrastructure blockers.
- [ ] Mark M6 complete only after every roadmap exit metric is backed by measurements and the acceptance matrix passes.
