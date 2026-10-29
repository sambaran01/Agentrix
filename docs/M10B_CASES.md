# M10B durable case benchmarks

Status: runner prepared; no measurements taken here. The root campaign owner
controls the measurement window and supplies the disposable PostgreSQL DSN.

`benchmarks/performance/run_cases.py` runs nine existing durable fixtures:
noop, single, sequential, parallel DAG, Python, Rust, mixed, retry, and
approval. It performs two warmups and ten measured observations per case, in a
single reused `AsyncDurableClient` session. Warmups and service startup are
excluded from latency percentiles. Samples run serially to make case results
easy to attribute. `parallel_dag` measures the current coordinator's DAG
readiness/persistence path; it does not claim parallel step execution.

The runner creates a UUID-named schema, uses a random loopback coordinator
port, starts the production `target/release` coordinator and Rust worker by
default, plus the installed Python CLI worker. It configures pool size 8, INFO
logs, diagnostics, worker concurrency 2, one worker per runtime, and the
existing Python worker handler allowlist. The retry case uses the existing
five-second first-attempt timeout handler against a four-second coordinator
handler timeout. Operator credential setup runs against the owned schema; the
captured token stays in process memory and is not written to the report or
logs. All workers are local, and no provider or cloud service is called.

Run only during the owner-approved campaign window, after the soaks, and pass
the DSN provisioned for that window. Do not use a private `.env` value or point
the runner at a shared database:

```powershell
uv run python -m benchmarks.performance.run_cases `
  --database-url "postgresql://postgres:<owned-test-password>@127.0.0.1:33559/agentrix_test_m10b" `
  --output target/benchmark-results/m10b/cases-unique.json
```

The runner rejects remote PostgreSQL and non-`agentrix_test[_suffix]` database
names. It drops only its own UUID schema in `finally`, stops only processes it
started, and refuses to overwrite an existing output report. `--rust-workers`
and `--python-workers` accept 1 or 2 for a later comparison; both runtime roles
remain required because the fixed suite includes mixed and runtime-specific
cases. Use identical binaries, DSN, and flags when comparing 1+1 with 2+2.

Every completed sample is checked against PostgreSQL: workflow and steps must
be completed, every expected output must exist, attempt counts must match the
fixture, retry must contain exactly one timed-out attempt followed by one
successful attempt, and pure cases must have no external-operation row. The
approval sample creates the policy-gated workflow, waits for the authenticated
pending approval, reads its current version, submits a fresh decision ID, then
waits for completion. Pending-approval wait and post-decision execution have
separate percentiles; approval is excluded from the ordinary end-to-end latency
percentile. Each percentile reports its measured sample count.

An optional `--fairness-cohorts` adds four long and four short Python delay
workflows to one overlapping cohort. It uses only the existing
`python.agent.delay` handler: `duration_ms` accepts 50–30,000 ms, so the runner
uses 50 ms and 1,000 ms payloads. The worker registry and payload contract are
defined in `packages/python-sdk/src/agentrix/examples/observability_worker.py`.
These supplemental latency distributions are measured from the first cohort
submission and are descriptive scheduling evidence, not a fairness guarantee.

An optional `--throughput-cohorts` runs six additional bounded cohorts after the
serial case window: Rust `json.identity` noop, Python echo, and the existing
two-step Rust/Python mixed workflow, each at concurrency 1 and 10 with 40
workflows per cohort. A semaphore keeps a rolling set of at most C workflows in
flight; submissions do not wait for a batch-wide completion barrier. These
cohorts use sample indices starting at 1000 with distinct ranges per
profile/concurrency, and reuse the same `AsyncDurableClient` and existing
workflow fixtures. The report separates each workflow's submission-to-complete
latency from cohort elapsed time and achieved completed workflows per second.
DB invariant checks happen after the timed interval; they require 40 unique
accepted IDs, 40 completed persisted workflows, expected successful attempts,
zero duplicate successful steps, and worker attribution to the registered
runtime IDs. Worker attempt counts are reported by worker ID. The cohort is
deliberately small and bounded; its achieved rate describes these tiny local
workflows under the selected concurrency and is not a global capacity maximum.
It is separate from the M6 mixed stress runner's closed-batch throughput, which
includes intentionally slow timeout/retry work and answers a different question.

The report is local benchmark evidence only. It contains sample IDs, counts,
and latency summaries, not workflow payloads, DSNs, or operator credentials.
Offline checks live in `tests/test_m10b_cases.py`. Do not run tests, builds, or
the case runner while a root-owned serial matrix, soak, or other measurement is
active.
