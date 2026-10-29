# M10 Campaign B — independent performance verification

Date: 2026-10-28. Scope: independent review of the M10B workload, stress, database, and Studio performance measurement methodology, followed by an independent review of recorded raw results and a small verification run when the root measurement owner opens the window. This report is the only file authored by this verifier. Product code and other harnesses are read-only for this workstream.

## Inputs and boundaries

Reviewed repository instructions, project architecture and decisions, M10 Campaign A acceptance and independent verification, RC1 independent review, M10B plan and workload/database/Studio specifications, workload fixtures, existing distributed stress runner, read-only database profiler, Studio browser probe, and current M10B tests. The working tree was already heavily modified before this review; no clean-tree diff is implied. No load, build, test, browser probe, service lifecycle operation, or database connection has been initiated by this verifier. The root owns the measurement windows and runtime resources; I will not overlap them.

No paid provider/model call, cloud service, hosted CI, commit, push, or unowned resource is in scope. No Rust durability, M7 approval, fencing, retry, or effect semantics may be weakened for benchmark purposes. Benchmark labels must preserve the distinction between one-at-a-time DAG readiness and actual parallel execution, deterministic fake-provider/RAG microbenchmarks and live generation, and offered work and achieved successful completions.

## Static methodology findings

### P1 — Failed workflow durations contaminate latency percentiles

In the reviewed `benchmarks/distributed/run_stress.py`, `_build_metrics()` appends `elapsed_ms` from every `SampleResult` to the per-workload end-to-end latency cohort, irrespective of `status`. The same function reports failed workflow counts separately. A request that times out or fails can therefore appear in a successful-workflow latency p50/p95/p99. Keep all terminal outcomes visible, but report latency cohorts with explicit success/failure status (and sample counts); do not label a mixed-outcome percentile as successful latency. Report failed elapsed times separately if useful.

This finding was sent to the root measurement owner before measurement. The runner may be changed by its owner; this verifier will review the exact version and raw artifact used for each campaign result.

### P2 — Attempted submissions and accepted workflow IDs need separate denominators

`_run_sample()` catches request errors and returns a `SampleResult` with `workflow_id=None` if creation failed before an ID was received. `len(workflow_results)` is the count of measured client-side sample attempts, while persisted evidence is reconstructed only for known workflow IDs. Those are distinct from offered requests, accepted workflow creations, and completed workflows. A lost creation acknowledgment can leave a persisted workflow whose ID is unknown to the harness. Campaign artifacts should name and count each denominator explicitly and should avoid asserting that locally unobserved submissions were not accepted.

### P1 — Safety-stop cleanup does not yet prove schema ownership

In the reviewed `benchmarks/performance/run_campaign.py`, `db_sample()` discovers every schema in the configured database matching the generic `agentrix_m46_stress_[a-f0-9]{12}` pattern. `monitored_run()` accumulates all discovered names and, on a safety stop, drops each matching schema. It does not take a pre-run inventory or constrain discovery/cleanup to this wrapper's run ID. A pre-existing schema with that name pattern could therefore be included in cleanup. Before any run, the owner must make schema cleanup target only a fresh schema whose identity is tied to the wrapper run and child process; if ownership cannot be confirmed, leave it untouched and fail closed. This finding was sent to the root before load measurement.

### Evidence quality checks required for final result review

- Warm-ups must be shown separately and excluded from every measured latency, rate, and resource cohort.
- Report configured/offered submission rate and actual accepted/completed rates separately. Use the actual measured interval, including in-flight drain time, as throughput denominator; state how the interval is defined.
- Keep successful end-to-end latency separate from errors/timeouts and label per-workload cohort counts. Small cohorts should remain descriptive; percentiles are not capacity guarantees.
- Show requested concurrency separately from achieved in-flight/accepted work. A serial client-side batch or unmet arrival rate is not evidence that the service sustained the requested rate.
- Tie every reported latency and threshold decision to a specific workload/profile and retained raw artifact. Any early stop, setup failure, missing sampler data, invariant failure, retry, or rerun remains visible and is not recast as a clean pass.
- Resource safety must include sampler availability and clearly distinguish periodic process RSS estimates from OS-wide memory. State whether aggregate child RSS includes the coordinator, all Rust/Python workers, and any other owned children; do not silently treat sample-end snapshots as peaks.
- A workload named `parallel_dag` measures graph persistence/readiness only while the coordinator executes one step at a time. Approval wait, retry, record/replay, retrieval, and fake-provider paths should use their correct setup and their own latency denominators.
- Database plans are representative bounded query shapes. The scheduler candidate is estimated without `ANALYZE` because the production query locks rows; this cannot alone establish the production scheduler's execution cost.
- Studio probe API timings are browser/proxy/coordinator/transfer observations, not direct server-only latency. The route, active-workflow state, request counts, statuses, and browser errors must be captured with a real owned workflow and no provider invocation.

## Independent evidence ledger

| Item | Status | Evidence / limit |
|---|---|---|
| Campaign A and RC1 source reports | Read | Historical campaign evidence only; not M10B performance evidence. |
| Workload definitions and acceptance labels | Read | Source-level review; no workloads executed by this verifier. |
| Existing stress runner methodology | Read | Source-level issue above; exact root-owned amended runner and wrapper remain to be reviewed. |
| Safety-stop schema cleanup ownership | FINDING SENT TO ROOT | Current wrapper discovery is pattern-wide; no measurement run has been started. |
| Database profiler safety and query selection | Read | Uses repeatable-read/read-only transaction, bounded statement and lock timeouts, rollback, and no `ANALYZE` for locking scheduler candidate. No profile run. |
| Studio probe measurement semantics | Read | One isolated browser page and loopback API observations; no browser run. |
| Load matrix, ten-minute baseline, thirty-minute soak | NOT RUN BY VERIFIER | Root owns the exclusive load window and will supply raw artifacts for independent review. |
| New M10B tests / focused independent check | NOT RUN | Awaiting root's explicit allowed verification window; no concurrent test load. |
| Raw-result review and final disposition | PENDING | Will record exact artifacts, status, denominator/cohort calculations, safety evidence, gaps, and any mismatch after handoff. |

## Disposition

No performance capacity conclusion is made at this stage. The initial methodology contains a confirmed failed-sample latency-cohort issue, a denominator ambiguity, and an unsafe broad schema cleanup target; all require explicit correction or bounded treatment before any run. No host load or service operation was performed by this verifier. Campaign completion, soak safety, and workload results remain **NOT DETERMINED** pending the root-owned measurement window and independent raw-artifact review.

## Follow-up source audit — 2026-10-29

This follow-up reviewed the amended `benchmarks/performance/run_campaign.py` and
`benchmarks/distributed/run_stress.py` without executing a campaign, starting or
stopping a service, connecting to a database, or running tests/builds.

### Findings resolved in the amended source

- The wrapper now pairs its child CLI settings with supported options: it passes
  the run ID, `--retain-logs`, pool size `8`, and log level `info`; the stress
  parser accepts these values. The report's command list replaces exact
  database and Redis URL arguments with redaction markers.
- The previous mixed-outcome end-to-end percentile issue is resolved: only
  completed samples enter `workflow_end_to_end_latency_by_workload`, while
  failed sample elapsed times go to `failed_elapsed_latency_by_workload`.
  The summary includes each cohort's count. Failed submissions and failed
  accepted workflows also have separate counts and rates, with one caveat below.
- The broad cleanup target is resolved in the current path: the wrapper queries
  only the schema named with its generated run ID, intersects discovered names
  with that exact expected name, and only drops the observed name on a safety
  stop. The child runner uses plain `CREATE SCHEMA` and sets its ownership flag
  only after creation succeeds, so a collision fails before child cleanup is
  enabled.

### Remaining review items

- **P2 — Submission outcome without an ID remains ambiguous.** The new
  `failed_submission_count` counts samples for which the client received no
  workflow ID. A lost creation acknowledgment can still leave a persisted,
  accepted workflow, so this count/rate cannot safely be labeled a confirmed
  submission failure rate. Preserve it as an unknown-ID/outcome cohort (or
  reconcile against persisted creation evidence) and keep accepted-workflow
  counts explicitly limited to IDs observed by the client.
- **P1 — Wrapper child logs are not sanitized before retention.** The guard
  redirects the stress runner's stdout and stderr directly to
  `child.stdout.log` and `child.stderr.log` in the retained run directory.
  The child runner sanitizes its coordinator/worker logs, but that does not
  sanitize these wrapper-level files. The structured command field redacts URL
  arguments, yet an exception or diagnostic printed by the stress runner could
  still include sensitive connection details. Before retaining those files,
  redact secrets and DSNs or otherwise verify that every possible emitted line
  is safe. No failure path was run as part of this static audit.
- The earlier measurement-lock concern is resolved in the current wrapper:
  `monitored_run()` holds `measurement_lock()` around the complete inner run,
  and the context manager removes the same lock file in its `finally` block.
  `tests/test_m10b_guard.py::test_artifact_failure_releases_measurement_lock`
  covers an exception while writing the guard artifact. The root reports that
  test passed in its red/green check; this verifier did not execute it.

No runtime evidence was produced by this verifier at the time of this source
review. The amended source closes the previously reported percentile and
schema-target findings; child-log sanitization was added before the retained
campaign, and the lock behavior now has the regression coverage above. Raw
result review and performance disposition remained pending at this point in
the report chronology.

## Static M10B microbench review — 2026-10-29

This review inspected `benchmarks/performance/microbench.py`,
`tests/test_m10b_microbench.py`, the pgvector adapter, its profile contract, and
the microbench instructions. No tests, services, database connections, or builds
were run.

### Measurement caveats

- Fixture setup timing includes table creation, inserting all 20 documents,
  index creation, and commit. The final artifact labels this
  `fixture_load_and_index_latency_ms`; a separate
  `hnsw_create_index_statement_ms` cohort times the index statement. Do not
  interpret the former as isolated index-build latency.
- **P2 — Retrieval latency is measured with a warm fake-embedding cache.** Every
  measured sample embeds the same query (`microbench.py:244-250`), and
  `DeterministicFakeEmbeddings` caches vectors by input digest. Warmup calls
  therefore populate the query entry before the measured cohort. This is valid as
  a warmed adapter-path measurement, but it does not include uncached fake
  token-hash work; retain that scope in any interpretation of the timing.

### Contract and safety inspection

The generated two-part `schema.table` name satisfies the adapter's simple
identifier contract. The table supplies the columns selected by the adapter
(`document_id`, `content`, `metadata`, `version`, `embedding`) and a 32-dimensional
vector matching the fake embedding profile. The supplied profile's `index_id`
matches the adapter table name. The adapter query is a parameterized read-only
`SELECT`; benchmark DDL and inserts are confined to the unique generated schema,
which is dropped in `finally`. No additional schema, delimiter, vector-profile,
or writable-adapter defect was identified by static inspection.

The source includes regression coverage for bounded sample values, DSN loopback
and test-database validation, and refusing an existing output path. Runtime
behavior remains unverified in this review because the measurement owner has
reserved the active resource window.

## Independent raw-result review — 2026-10-29

Reviewed the root-owned raw run `fa66757871df4b9b99a369eaaa31913d` under
`target/benchmark-results/m10b/` without starting/stopping services, connecting
to PostgreSQL/Redis, running tests or builds, or changing any other file. Inputs
were `schedule.json`, each profile's `load.json`, `guard.json`,
`resources.jsonl`, the two soak database profiles, and
`interval-observations.jsonl`. This is a review of retained evidence, not a
reproduction of the campaign. The source hashes recorded in the schedule
identify the exact stress runner and wrapper used by that run.

### Raw workload results

- The concurrency ladder contains two measured trials each at requested C=1,
  10, 25, and 50, followed by one C=100 trial. The observed reports mark each
  PASS with zero reported failures, zero unknown submission outcomes, and
  passing recorded invariants. Each workload had one warmup excluded from the
  measured cohort. Requested concurrency is the harness setting; these results
  do not demonstrate that all requested slots were concurrently active.
- At C=50, the two runs completed 100/100 accepted workflow IDs in 56.66 s and
  56.52 s, or 1.765 and 1.769 completed workflows/s. The worst per-workload
  end-to-end p95 was 28.24 s and 28.13 s. At C=100, 200/200 completed in
  123.01 s (1.626/s), but the worst workload p95 was 61.38 s. The ladder
  stopped at C=100 on its configured worst-workload p95 threshold; this is a
  latency-bound stop, not a guard safety stop or a demonstrated maximum
  capacity. Percentiles are descriptive local cohorts.
- The 600 s soak reports 597/597 completed workflows in 600.067 s (0.995/s),
  no failures, one warmup per workload excluded, and no guard stop. The 1,800 s
  soak reports 2,340/2,340 in 1,804.332 s (1.297/s), no failures, the same
  warmup rule, and no guard stop. These are achieved completions divided by
  actual measured duration, including the harness's measured interval; they
  are not offered-load rates or general capacity claims.
- Both soak reports show passing checks for unique terminal successful steps,
  diagnostic attempt/fence attribution, Rust and Python participation, persisted
  LangGraph and RAG spans, and the retry workload's completed/retried counts.
  These are the implemented bounded invariants. They do not prove full formal
  correctness, exactly-once external effects, fairness among workers, or every
  possible crash/recovery history.

### Resource, database, and guard evidence

- The 600 s guard retained 588 resource samples across 616.61 s of outer
  observation (maximum sample gap 1.172 s); the 1,800 s guard retained 1,733
  across 1,818.09 s (maximum gap 1.234 s). No RAM-floor or child-RSS breach was
  recorded. Available RAM minima were 517.0 MiB and 664.2 MiB versus a 384 MiB
  floor. Sampled child-tree RSS peaks were 213.7 MiB and 214.6 MiB versus a
  1,024 MiB ceiling. The 600 s run had one disk observation at 2,005.5 MiB,
  briefly below the 2,048 MiB threshold; it did not persist for the two samples
  required to trigger a stop. The 1,800 s run's minimum was 2,832.7 MiB. The
  longer run had one host CPU sample at 93.2%, but no 30-sample run at or above
  the 90% threshold. Neither guard recorded a safety stop.
- Periodic role-based sampled peak RSS for coordinator / Python worker / Rust
  worker was 18.42 / 5.77 / 8.90 MiB in the 600 s soak and 18.92 / 5.76 / 8.88
  MiB in the 1,800 s soak. These role samples do not include the harness and
  helper processes; the separate child-tree guard RSS does. RSS is sampled,
  so brief spikes between observations can be missed. End-of-measurement process
  snapshots are not peaks.
- PostgreSQL storage grew from 11.1 MiB to 25.6 MiB (+14.62 MiB) in the 600 s
  soak and from 11.0 MiB to 66.2 MiB (+55.21 MiB) in the 1,800 s soak. The
  diagnostic table grew to 9,511 and 37,145 rows respectively. This retained
  database growth is distinct from process RSS; the two soak artifacts do not
  establish long-term storage behavior after retention or cleanup policies.
  Connection sampling had zero collection errors and peaks of 7 and 9 total
  connections, with 2,304 and 6,926 samples. The interval observer reported
  zero deadlocks in its 82 retained observations. Those observations are about
  31–32 seconds apart and cover multiple profiles, so their per-minute
  persisted-latency cohorts must not be treated as one homogeneous workload or
  assigned to a particular soak without matching profile/time boundaries.
- The Redis wake stream remained at 1,024 entries (zero delta) in both soak
  artifacts; INFO connected-client counts include the harness sampler. The
  harness explicitly did not observe hint consumption, so unchanged stream
  length does not prove worker read/consumption behavior.

### Remaining verification and limitations

The measurement owner reports that 53 new benchmark tests passed after the
soaks; that result is inherited from the owner's run and was not independently
re-executed here. The microbenchmarks, durable cases, and post-soak profiles
are now present in the reviewed run directory. The Studio browser/API probe and
final regression remain pending; this section does not accept Campaign B as a
whole.

The amended wrapper sanitizes captured child logs before persistence and
redacts database/Redis URLs in its structured command record. The submission
field is named `submission_outcome_unknown_count`, correctly preserving the
ambiguity that a lost acknowledgment can follow a persisted acceptance. The
successful run's absent safety stop avoided the safety-stop database-cleanup
branch; cleanup under an actual safety stop is not established by these
artifacts.

This raw-result disposition is: **the recorded matrix and both endurance soaks
passed their stored workload/guard checks, with the brief threshold observations
and scope limitations above; Campaign B acceptance remains pending the other
profiles and the owner’s final consolidation.**

## Additional raw-result and coverage review — 2026-10-29

The run directory was re-enumerated and the follow-on raw artifacts were
reviewed. This supplements the earlier raw-result section; it does not claim a
browser run, test/build run, service operation, or database connection by this
verifier.

- The saved catalog report contains **nine durable workload cases** (including
  approval, whose pending-wait and post-decision execution latencies are
  separate) and two worker topologies. It also contains fairness cohorts and
  six bounded throughput cohorts per topology. These are not twelve durable
  cases.
- `microbench.json` records three standalone probes: Python record/strict
  replay (20 measured samples), real loopback pgvector with deterministic fake
  embeddings (20), and a local synthetic HTTP responder through the Ollama
  adapter (20). The pgvector query uses a warm repeated-query cache and
  synthetic, non-semantic vectors; the fake provider is not an Ollama model or
  live inference measurement.
- The C=100 profile itself is marked PASS because it completed without reported
  failures or a guard stop. Its worst-workload p95 is 61.376 s, so the
  configured latency escalation rule stops later levels. This is not a C=100
  latency acceptance or maximum-capacity result.
- The 600 s and 1,800 s soaks passed their stored checks: 597/597 and
  2,340/2,340 client-observed accepted workflow IDs completed, respectively,
  with zero reported failures. This remains local closed-loop evidence, not an
  open-loop rate or production-capacity guarantee.
- The profile set includes coordinator restart, worker crash, Redis outage,
  polling-only, worker-count, slot-count, and post-recovery comparisons. It does
  **not** include a PostgreSQL outage/restart during sustained load. Campaign A
  records PostgreSQL session-termination process coverage, which is narrower
  and should not be described as a full database outage under load. The M10B
  plan does not list a PostgreSQL outage profile, so classify this as an
  explicit coverage limit unless the final acceptance contract expands.
- The guard samples aggregate process-tree RSS and per-process CPU, thread, and
  Windows handle counts roughly once per second. This supports its configured
  RSS safety stop but can miss short spikes. It does not capture process heap
  attribution; the Python microbench's `tracemalloc` peak is limited to its
  record/replay probe. Do not present the campaign as a full heap/FD
  characterization.
- The run folder has `schedule.json` with source hashes and individual reports,
  but no `current.json` or final aggregate evidence/checksum manifest was
  present at review time. Guard files carry binary hashes per profile. Final
  acceptance should consolidate exact statuses, browser/API output, regression
  evidence, cleanup outcomes, and a retained-file/source manifest.

The Studio/browser probe and final regression remain pending in the current
campaign sequence. No final Campaign B acceptance is inferred from the load
artifacts alone.

## Owner follow-through after the independent review

The paragraphs above describe evidence available at review time. Subsequently
the owner completed the actual Studio/browser run and a stricter pagination
repeat, reproduced/fixed the probe's vacuous workflow-list envelope assertion,
and ran a bounded owned-PostgreSQL pause with 12/12 durable workflows recovered.
That closes the earlier absence of a database fault under a bounded backlog;
it is not a prolonged partition or a fault during the 30-minute soak.
Final local Python/Rust/frontend regression passed with the exact counts in
`M10_CAMPAIGN_B_ACCEPTANCE.md`; initial failed attempts are retained. A final
aggregate/checksum manifest and exact owned-container cleanup record are now
generated. These follow-through results were executed/consolidated by the
owner, not independently rerun by the Luna reviewer. Heap/FD attribution,
production capacity and long-duration limitations remain unchanged.
