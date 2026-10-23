# M2 Release Readiness

**Audit date:** 2026-10-23
**Scope:** M1 and M2.1–M2.6 local implementation and release-candidate checks.
**Verdict:** **READY WITH DOCUMENTED LIMITATIONS** as a locally verified SDK
release candidate. This is not production-readiness or hosted-CI certification.

## Implemented capabilities

- Strict versioned scenario validation and local sync/async agent execution.
- Isolated stateful simulation, deterministic faults, effect accounting,
  assertions, and bounded local run reports.
- Opt-in recording at Agentrix-managed boundaries; schema-v1 tool recordings and
  schema-v2 tool/model/retrieval recordings are readable.
- Strict replay returns captured outcomes only, consumes an ordered interaction
  sequence, and does not recommit historical effects or invoke registered
  managed handlers.
- Regression comparison reuses strict replay. Default required evidence is
  managed interactions and agent output; assertion and final-state evidence is
  unavailable unless independently supported.
- Optional LangGraph adapter and offline model/retrieval fixtures; the OpenAI
  adapter remains an explicitly selected optional integration.
- CLI commands: `validate`, `test`, `report`, `replay`, and `regress`.

Multi-run baseline management and broader prompt/model/scenario provenance
comparison are deferred. M2.6 does not implement an `agentrix compare` command.

## Verified environment and workflows

Local verification used Windows PowerShell, Python 3.12.10, uv 0.13.5,
Ruff 0.17.2, mypy 1.20.2, and pytest 9.1.1. The package metadata requires
Python 3.12 or newer. The configured CI target is Ubuntu with Python 3.12. The
GitHub Actions API returned 404 for the configured origin under the available
connection, so hosted workflow status is not verified.

| Check | Result |
|---|---|
| Locked workspace sync with all packages and extras | PASS |
| Ruff lint and format check | PASS |
| mypy on SDK source | PASS |
| Full pytest suite | PASS; 294 tests |
| `uv audit --locked` | PASS; no known vulnerabilities reported in the audited lock at audit time |
| Wheel build, fresh core install, `pip check`, console script and entry points | PASS |
| Fresh all-extras wheel install and `pip check` | PASS; LangGraph and OpenAI imports available |
| Core-only optional dependency absence | PASS; LangGraph and OpenAI absent |
| Installed CLI safe/unsafe refund and report JSON | PASS |
| Installed offline RAG, strict replay, and regression | PASS |
| Installed LangGraph safe/unsafe run, replay, regression | PASS |
| CI workflow YAML syntax parse | PASS |
| Local Markdown link check | PASS; 25 files, 21 local links, 0 missing targets |
| `git diff --check` | PASS |
| GitHub-hosted CI | NOT VERIFIED; GitHub Actions API returned 404 under the available connection |

The source-tree scenarios under `scenarios/examples/` are not embedded in the
wheel. Installed-package demonstrations in this audit used scenario files from
the checkout by path; downstream users must supply their own scenarios or run
from a source checkout.

## Acceptance evidence

- Refund unsafe run `49ed65ae-14fd-4448-ace2-b3f435a535c0` exited 1 with status
  `FAILED`, exactly two refund effects, and ordered events `commit → timeout →
  retry commit`. Safe run `ced16aa2-3b62-44e7-8b56-887dec683963` exited 0 with
  status `PASSED` and exactly one effect.
- Unsafe refund recording `026b889c-becb-4098-9fca-5b97a71982d5` replayed all
  3/3 managed interactions with no new effects and regressed to `MATCH`. The
  safe recording `583cd248-d1ac-4525-89b0-df81f0807700` correctly failed replay
  with exit 2 because its idempotency key is redacted/unavailable.
- LangGraph unsafe run `b10e5a95-cd00-4707-ae71-37e8799d4ce7` exited 1 with
  exactly two effects; its replay consumed 3/3 interactions without new effects
  and regression returned `MATCH`. The safe graph run
  `3318f8fe-779c-44f7-b304-5e4cd9df2f32` exited 0 with one effect; replay failed
  closed on its redacted idempotency key.
- Grounded RAG run `fd5762c8-2c5d-47d7-8528-1da773df2fc9` exited 0, recorded
  schema v2 with two managed interactions and no business effects, replayed 2/2,
  and regressed to `MATCH`. Empty, missing, stale, and conflicting evidence
  scenarios returned their asserted safe outcomes; unsupported citation exited
  1 and provider timeout exited 2.
- Human and JSON report reads succeeded. Replay outputs identify historical
  effect IDs separately and report `newly_committed_effect_ids: []`.

IDs above identify captured local artifacts in the audit environment; artifacts
remain unsigned and are not distributed as trusted evidence.

## Hardening changes

- Run-report and recording readers/writers now reject symbolic links in
  configured artifact-root ancestors, as well as run directories and files.
- Caller cancellation still propagates as `CancelledError`; when recording was
  requested, Agentrix now finalizes the observed capture first. Cancellation
  includes a safe note with the recording ID and capture-completeness status, or
  a sanitized note that finalization failed. It does not manufacture a run
  report or successful result.
- Focused regression tests cover report-root/ancestor protection and persisted
  managed-model cancellation capture.

## Security boundaries and remaining limitations

- **P0/P1:** No unresolved P0/P1 defect was identified in the inspected M1–M2
  paths. This is an audit result, not proof of absence of vulnerabilities.
- **P2, mitigated:** Report artifact-root symlink handling was inconsistent
  with recording storage. Reader/writer checks and regression tests now protect
  the configured report root. This does not prevent filesystem races involving
  an attacker who can replace directories concurrently.
- **P2, mitigated:** A caller-cancelled opted-in recording was previously not
  finalized. The runner now writes captured cancellation evidence before
  re-raising; a filesystem failure is surfaced as a sanitized exception note.
- **P2, residual:** Redaction is field-name based and cannot reliably discover
  credentials or PII embedded in ordinary prompt, response, document, tool, or
  agent-output strings. Inspect sensitive data before opting into persistence.
- **P2, residual:** Installed Python plugins and LangGraph nodes are trusted
  code with process privileges. Agentrix does not sandbox them or intercept
  direct HTTP/provider/database calls outside managed boundaries; replay is not
  universal network isolation.
- **P2, residual:** Reports and recordings are local, unsigned artifacts.
  Schema validation detects malformed shapes, not maliciously edited but
  schema-valid evidence or provenance tampering.
- **P2, residual:** Async cancellation is cooperative, synchronous functions
  cannot be forcibly stopped, and code suppressing cancellation may continue.
  Agentrix seals managed simulation state and prevents late managed commits, but
  cannot control unmanaged effects.
- **P3, governance blocker for public release:** Repository documentation still
  records that the project license and private vulnerability-reporting contact
  are owner decisions pending. Establish both before public distribution.
- Dependency audit is point-in-time and limited to the selected package
  vulnerability database. Real OpenAI API execution was not tested and is not
  required for acceptance; provider-side logging/retention is outside Agentrix.

## Release blockers and M3 prerequisites

For a local M2 release candidate, no M1/M2 functional blocker remains in this
audit. Before public release, decide and publish the project license and a
private security contact. Run the updated GitHub Actions workflow and record its
actual result; local verification does not substitute for hosted CI.

Before M3, preserve the current boundary that Python owns agent execution and
testing while Rust owns durable coordination. Specify versioned Python-worker
protocols, durable state and migration ownership, lease fencing, cancellation
and recovery semantics, and crash/ambiguous-commit tests. M3 remains not started.
