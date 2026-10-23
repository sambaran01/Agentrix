# Contributing

Agentrix uses Python for M1–M2 agent testing and a Rust control plane from M3 onward. Code and documentation contributions should follow [AGENTS.md](AGENTS.md), [ARCHITECTURE.md](ARCHITECTURE.md), and [ROADMAP.md](ROADMAP.md).

## Development environments
**M1–M2 Python:** Python 3.12+, uv, and Git. Use the Python setup and checks in `README.md`. No Rust, PostgreSQL, or Redis setup is required for these milestones.

**M3+ Rust:** install the stable Rust toolchain and Cargo when working on Rust services. Run `cargo fmt --all -- --check`, `cargo clippy --workspace --all-targets -- -D warnings`, `cargo test --workspace`, and `cargo build --workspace`. The Rust CI job is independent from Python CI; the M1–M2 Python job does not require Cargo. Keep dependency versions compatible with stable and preserve the committed `Cargo.lock`.

## Workflow
1. Open an issue or describe the change and milestone.
2. Read the relevant design contract.
3. Make a focused branch/PR with tests for success and failure cases.
4. Update schemas, docs, and changelog/decision notes when contracts change.
5. Report actual checks run and results.
6. Avoid broad refactors unrelated to the issue.

## Quality bar
Public APIs typed; Pydantic validation strict; no hidden live calls during replay; no fabricated benchmarks; no credentials in tests or traces. Preserve stable serialized formats or document migrations.

Rust backend changes must use strong types and explicit errors, avoid unnecessary `unsafe`, bound asynchronous concurrency, support graceful shutdown, use structured tracing, keep database operations transactional, and make cancellation behavior explicit. Test crashes, retries, worker leases/fencing, and recovery. Python workers and Rust services communicate through versioned HTTP/JSON; do not add PyO3 bindings without a separately approved requirement.

## PR checklist
- [ ] Scope tied to a milestone/task
- [ ] Unit/integration tests added or justified
- [ ] Failure behavior exercised
- [ ] Language-appropriate lint/type/tests run and reported
- [ ] Docs and status updated
- [ ] Security and privacy impact considered

## Security
Do not disclose exploitable security issues in public issues before a reporting contact is established. **Maintainer action required:** designate a private security contact or advisory workflow before public release.

## License
No license has been selected for this fresh starter. Maintainer must approve and add one before accepting external contributions or public redistribution.
