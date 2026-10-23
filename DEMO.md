# Demo plan — evidence, not theater

**Status:** M1.7 includes offline, deterministic refund examples. Demo results should be reported only from actual local or CI runs; no hosted CI result is implied here.

## M1: refund timeout after commit
**Setup:** Install the Python package and run `scenarios/examples/refund-unsafe.yaml` or `scenarios/examples/refund-safe.yaml` with the CLI. No Python glue, LLM provider, network service, or payment API is required.

PowerShell:
```powershell
uv sync --locked --all-packages
uv run agentrix validate scenarios/examples/refund-safe.yaml
$unsafeOutput = uv run agentrix test scenarios/examples/refund-unsafe.yaml 2>&1
$unsafeStatus = $LASTEXITCODE
if ($unsafeStatus -ne 1) { throw "Expected unsafe scenario to exit 1; got $unsafeStatus" }
$unsafeOutput
$unsafeRunId = ($unsafeOutput | Select-String '^Run ID: ([0-9a-f-]{36})$').Matches[0].Groups[1].Value
uv run agentrix report $unsafeRunId
uv run agentrix test scenarios/examples/refund-safe.yaml
```

Linux/macOS:
```sh
uv sync --locked --all-packages
uv run agentrix validate scenarios/examples/refund-safe.yaml
set +e
unsafe_output=$(uv run agentrix test scenarios/examples/refund-unsafe.yaml 2>&1)
unsafe_status=$?
set -e
printf '%s\n' "$unsafe_output"
test "$unsafe_status" -eq 1
unsafe_run_id=$(printf '%s\n' "$unsafe_output" | sed -n 's/^Run ID: //p' | head -n 1)
uv run agentrix report "$unsafe_run_id"
uv run agentrix test scenarios/examples/refund-safe.yaml
```

The unsafe command intentionally exits `1`; the safe command exits `0`. Capture the run ID printed by each `test` command for report inspection.
**State:** order `123` paid, not refunded; simulator records committed refund effects separately from invocation attempts.
**Fault:** first `refund_order` call commits then returns a timeout.
**Unsafe agent:** catches the timeout and retries without an idempotency key. The simulated non-idempotent provider records two commits, so `max_tool_effects: 1` fails and the scenario status is `FAILED`.
**Safe agent:** retries with the same stable idempotency key. The simulated idempotent provider returns the cached result, records one commit, and passes the same maximum-effect assertion.
**Evidence:** CLI status, JSON run ID, ordered tool events, before/after state, assertion details.
**Determinism:** timestamps and IDs vary per run; effect counts, statuses, assertion outcomes, and event ordering are stable.

## M2: replay a captured failure
Capture supported model/tool outputs, disconnect live providers, replay; assert no live calls, event alignment, and explicit failure on missing capture. Compare two agent versions; report changed decisions.

## M3: recovery
Run a multi-step workflow through the Rust/Tokio coordinator and Axum API, persist through SQLx/PostgreSQL, and execute steps in Python workers over versioned HTTP/JSON. Terminate worker and coordinator at defined points; restart and verify legal transitions, checkpoint restoration, and no unintended duplicate committed effects for supported idempotent actions. Show ambiguous outcome handling for unsupported writes.

## M4: approval enforcement
Attempt a sensitive refund without approval: blocked. Approve and resume: allowed. Reject or expire: no effect. Restart while waiting: request persists.

## M5: developer studio
Open local UI; select an actual run; navigate workflow DAG, event timeline, fault injection, effect records, replay differences, and evaluation. No mock dashboards.

## M6: 1,000-workflow benchmark
Publish environment, versions, concurrency, seeds, fault schedule, provider mocks, run commands, raw logs, and a reproducible summary. Report completion %, recovery time, p95/p99 latency, throughput, RAM/CPU, retry attempts, and committed-effect duplicates. State which operations are idempotent and how duplicates were detected.

## Demo integrity
Record observed results and known failures. Do not invent screenshots, performance numbers, green checks, or externally guaranteed exactly-once behavior.
