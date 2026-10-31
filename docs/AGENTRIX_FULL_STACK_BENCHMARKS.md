# Agentrix full-stack benchmark evidence

Status: **PARTIAL — historical local service benchmarks are retained; a current browser render sample exists for the visual workflow canvas; BYOK gateway performance remains unmeasured.**

This report separates measurements already present in the repository from measurements made against the current task revision. Historical performance artifacts are preserved and remain useful baselines, but their results are not represented as measurements of newly implemented code.

## Revision and environment

The retained distributed benchmark was run on 2026-10-28/29 at source revision `25d1b031e45238ebd5297d0273ac4ac907765809` (M10B). This task started at `7ac2a9588674e21ddc80c6fdb33f9774dd6d93b5`; the visual builder and credential gateway changes therefore have no benchmark result in the retained M10B run.

Recorded M10B host: Windows, Intel Core i5-1235U (10 physical / 12 logical cores), 8,301,043,712 bytes visible RAM (about 7.73 GiB). The benchmark's isolated Docker environment used PostgreSQL 18.6 with pgvector 0.8.7 (384 MiB limit, 2 CPUs, `fsync=on`, `synchronous_commit=on`, `full_page_writes=on`) and Redis 7-alpine (64 MiB, 1 CPU). Coordinator pool size was 8. Worker topology was one Rust and one Python worker unless a row says otherwise. Available RAM and disk were shared-host observations, not reserved capacity.

The current-turn direct loopback probe and Docker CLI probe could not reach services from this restricted command environment: loopback socket creation returned “access ... forbidden by its access permissions,” and Docker returned permission denied for `dockerDesktopLinuxEngine`. Windows CIM hardware queries were also denied. No current-revision load or database benchmark was run, and no services or database state were changed by this benchmark subtask.

## Reproduction and retained raw evidence

The complete bounded M10B campaign, raw JSON, per-second resource samples, sanitized logs, workload definitions, exact safety limits, and prior analysis are retained under:

- `target/benchmark-results/m10b/fa66757871df4b9b99a369eaaa31913d/`
- `docs/M10_CAMPAIGN_B_ACCEPTANCE.md`
- `docs/M10B_RESULT_TABLES.md`
- `docs/M10B_WORKLOADS.md`
- `docs/M10B_MICROBENCH.md`
- `docs/M10B_STUDIO.md`

The measured closed-loop ladder was run through the guarded campaign harness. The campaign used two trials at concurrency 1, 10, 25, and 50; one trial at 100 stopped further escalation because the slowest workload p95 exceeded the predeclared 30-second bound. It ran only local deterministic handlers and made no paid-provider calls.

To reproduce the full historical campaign in a properly provisioned local benchmark window, follow the exact setup, guard and invocation instructions in `docs/M10_CAMPAIGN_B_ACCEPTANCE.md` and `tasks/m10-b/plan.md`. Do not run against the current Studio database: the harness requires its own explicitly owned isolated database/Redis resources. The key reproduction commands in that campaign include:

```powershell
uv --cache-dir target/.uv-cache run python -m benchmarks.performance.run_campaign --help
uv --cache-dir target/.uv-cache run python -m benchmarks.performance.run_cases --help
uv --cache-dir target/.uv-cache run python -m benchmarks.performance.microbench --help
uv --cache-dir target/.uv-cache run python -m benchmarks.performance.run_pg_recovery --help
```

The Campaign C semantic retrieval benchmark is separate. Its measured output is preserved at `.agentrix/campaign-c/retrieval/campaign-c-bge-pgvector-positive-query-metrics.json`; its exact command, required isolated DSN, cached BGE artifact and database provenance are documented in `docs/M10_CAMPAIGN_C_ACCEPTANCE.md` § “Reproduction.” It uses 95 persisted BGE vectors and 90 retrieval queries. Do not overwrite this artifact or conflate synthetic M10B retrieval timings with semantic retrieval quality.

## Durable workflow throughput and latency

The mix contains deterministic pure Python, mixed Rust/Python, LangGraph, fixture RAG, retry and 12-step diagnostic workflows. Closed-loop batches submit up to concurrency C and wait for the batch, so throughput is not an open-loop arrival rate. Successful-workflow latency excludes failures; failed outcomes are accounted for separately. These values are local capacity observations, not a production guarantee.

| Offered concurrency | Trial completions/s | Slowest workload p95 (ms) | Outcome |
|---:|---:|---:|---|
| 1 | 0.969 / 0.919 | 4,295 / 4,315 | 12/12 accepted workflows completed in both trials |
| 10 | 1.468 / 1.378 | 8,417 / 8,211 | Both trials passed |
| 25 | 1.475 / 1.731 | 16,967 / 14,442 | Both trials passed |
| 50 | 1.765 / 1.769 | 28,237 / 28,134 | Both trials passed |
| 100 | 1.626 / not run | 61,376 | 200/200 completed in one trial; escalation stopped by the 30-second p95 guard |

Short rolling-semaphore cohorts at C=10 measured 40 workflows per configuration:

| Workload/topology | Throughput (workflows/s) | p50 / p95 / p99 (ms) |
|---|---:|---:|
| Rust no-op; 1 Rust + 1 Python worker | 20.578 | 459.667 / 510.226 / 549.029 |
| Python echo; 1 Rust + 1 Python worker | 19.350 | 492.792 / 549.074 / 569.848 |
| Mixed 2-step; 1 Rust + 1 Python worker | 18.319 | 527.999 / 580.835 / 644.984 |

## Recovery, resources, and database observations

The retained campaign includes dedicated worker/coordinator/Redis failure runs, PostgreSQL pause recovery, and 10- and 30-minute bounded endurance mixes. The PostgreSQL pause recovery cohort resumed and completed all 12 workflows 5.76 seconds after unpause, with zero lost workflows, invalid committed transitions, duplicate successful steps, or event sequence gaps. Pure handlers were used; this does not claim exactly-once external effects.

At concurrency 50 the campaign's monitored child tree stayed within its 1 GiB RSS guard and host CPU stayed below the configured sustained 90% stop threshold. At concurrency 100, the campaign intentionally stopped escalation after a 61.376-second worst-workload p95. PostgreSQL query timings and detailed host resource samples are in `summary-tables.json`, `profiles.csv`, `interval-observations.jsonl`, `post-profiles.json`, and per-run `resources.jsonl` within the retained artifact directory. This report does not collapse database query or worker scheduling timings into a fabricated single number.

## Retrieval and provider-path measurements

### Semantic BGE / pgvector (Campaign C)

The retained Campaign C run used the local `BAAI/bge-small-en-v1.5` ONNX model, real embeddings, persisted pgvector rows, and Agentrix retrieval. It measured 95 rows / 90 queries:

| Metric | Measured result |
|---|---:|
| Recall@1 | 0.6214 (70 positive-judgment queries) |
| Recall@5 | 0.9857 (70 positive-judgment queries) |
| Recall@10 | 1.0000 (70 positive-judgment queries) |
| MRR@10 | 0.8911 (all positive-query scope as documented in the corrected artifact) |
| nDCG@10 | 0.9053 |
| Retrieval latency p50 / nearest-rank p95 | 191.5 / 214.4 ms (90 queries) |

The 20 no-positive queries are not answerability judgments. All 20 returned passages; this does not establish generated-answer abstention. No retrieval tuning was performed in this benchmark report.

### Synthetic provider and retrieval probes (M10B)

M10B's local fake-provider adapter probe used the Agentrix `OllamaProvider` against a synthetic loopback HTTP responder with a configured 50 ms delay; it did not use an Ollama model or a paid provider. The 20 measured requests were p50/p95/p99 62.390 / 64.505 / 64.898 ms. Separate throttle and timeout probes returned their expected typed errors with retries set to zero. This validates only adapter overhead and error mapping against a local responder.

The M10B synthetic pgvector probe used 20 documents, 32-dimensional deterministic fake vectors and a warm repeated query. Retrieval was p50/p95/p99 29.630 / 55.385 / 62.417 ms. This is not comparable to BGE semantic retrieval and must not replace Campaign C measurements.

No credential lookup/decryption benchmark is available yet: encrypted credential persistence and server-side BYOK routing did not exist in the M10B benchmark revision. No synthetic secret was decrypted for performance measurement in this run.

## Python recording/replay microbenchmark

The M10B Agentrix SDK probe recorded and strictly replayed 20 local simulation runs after 3 warmups. Recording latency was p50/p95/p99 13.527 / 16.698 / 19.344 ms; strict replay was 22.354 / 24.815 / 25.141 ms. Every replay outcome was `REPLAYED`; peak traced Python heap was 8,655,975 bytes. The scope includes event-loop creation and local artifact I/O, and it makes zero provider calls.

## Frontend/browser observations

The retained M10B Edge probe rendered an active 256-node workflow graph. Its recorded result was approximately 2.8 seconds to render in the campaign summary; the corresponding browser/API probe observed 19 successful coordinator requests and no page errors or blocked external requests. One recorded run had route render 2,814.6 ms and trace click-to-API response 1,026 ms, with the next animation frame at 1,450.2 ms (not INP). Another run in `docs/M10B_RESULT_TABLES.md` reports route render 2,223.8 ms and trace response 460.3 ms. The variance is retained rather than averaged away. These measurements cover the then-existing graph debugger, not the new visual builder.

The visual builder's first browser sample is now recorded in `docs/AGENTRIX_VISUAL_BUILDER_ACCEPTANCE.md` and raw data in `target/local-full-stack-browser-acceptance/workflow-builder-render-benchmark.json`. It measures reload through handler API completion and React render until all draft nodes appear at 10/50/100/256 nodes. It does not measure pointer-move frame rate, drag latency, validation CPU time, graph-serialization CPU time, or long trace rendering.

## Current task measurement ledger

| Area | Classification | Evidence / limitation |
|---|---|---|
| Historical durable 1/10/25/50/100 concurrency ladder | VERIFIED LOCAL INTEGRATION (historical M10B revision) | Full raw artifacts retained; 100 concurrency correctly stopped after one trial by p95 guard. |
| Historical Campaign C BGE/pgvector quality | VERIFIED OFFLINE (historical local run) | Preserved artifact; Recall@5 0.9857, MRR@10 0.8911, p95 214.4 ms. |
| Historical SDK strict replay and synthetic provider path | VERIFIED OFFLINE (historical M10B revision) | Retained `microbench.json`; zero live provider calls. |
| New visual builder node render readiness at 10/50/100/256 | VERIFIED LOCAL INTEGRATION | Headless Edge 156; 1,258 / 2,086 / 2,614 / 4,165 ms; includes reload, coordinator allowlist request, hydration and node DOM appearance. Raw browser JSON retained. Not a pan/zoom or 60 fps measure. |
| New BYOK credential lookup/decryption/routing | NOT MEASURED | No comparable current-revision benchmark executed; do not infer values from the fake-provider probe. |
| Current PostgreSQL query / Redis wakeup / worker pickup / cancellation latency | NOT MEASURED in this task | Historical M10B measurements are available; no current revision regression benchmark could be run here. |
| Paid provider / live inference load | NOT RUN | No live inference or provider load was authorized for this implementation task. |

## Bottlenecks and next benchmark window

The retained C=100 result indicates the retry-heavy mixed workload hit the predeclared p95 ceiling. At lower concurrency, the serial per-workflow DAG roots and bounded Python worker slots are significant queue contributors; the full workload-specific breakdown is in `docs/M10B_RESULT_TABLES.md`. The 256-node graph route takes seconds to render and has material run-to-run variance. These are investigation targets, not claims that one component alone caused latency.

After the new builder and credential gateway are integrated, run a new isolated campaign against the tested commit. At minimum, capture a 1/10/25/50/100 deterministic workflow ladder, direct coordinator API latency, browser initial load/navigation, 25/100/256-node graph interactions, validation and serialization latency, long trace render, and mock-provider routing/decryption overhead. Keep the existing Campaign C data untouched, run semantic retrieval separately, and save raw artifacts under a new unique run ID. Do not run stress workloads against the user's current database or include paid inference.
