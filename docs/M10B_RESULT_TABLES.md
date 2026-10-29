# M10 Campaign B — result tables

Run: `fa66757871df4b9b99a369eaaa31913d`. Generated from retained JSON/JSONL reports on 2026-10-29. This is a consolidation of recorded values, not a rerun.

## Concurrency matrix

Throughput is completed workflows / measured seconds. Latency is the highest per-workload p95 in the profile; the named workload and its n are shown. Per-workload p50/p95/p99 and sample counts for every matrix profile are in `summary-tables.json`. Resource values are per-profile guard samples.

| C | Trial | Result | Accepted / completed | Failed / unknown ID | Measured s | Completed/s | Worst workload p95 ms (n) | Peak tree RSS MiB | Min RAM MiB | Min disk MiB | Max CPU % |
|---:|---:|---|---:|---:|---:|---:|---|---:|---:|---:|---:|
| 1 | 1 | PASS | 12 / 12 | 0 / 0 | 12.388 | 0.969 | retry 4295.2 (2) | 211.3 | 826.2 | 3005.9 | 73.9 |
| 1 | 2 | PASS | 12 / 12 | 0 / 0 | 13.051 | 0.919 | retry 4315.5 (2) | 210.7 | 803.1 | 3002.7 | 54.5 |
| 10 | 1 | PASS | 20 / 20 | 0 / 0 | 13.621 | 1.468 | retry 8416.6 (3) | 215.0 | 682.8 | 2884.1 | 84.6 |
| 10 | 2 | PASS | 20 / 20 | 0 / 0 | 14.510 | 1.378 | retry 8210.8 (3) | 215.4 | 597.3 | 2882.8 | 73.9 |
| 25 | 1 | PASS | 50 / 50 | 0 / 0 | 33.905 | 1.475 | retry 16966.5 (8) | 219.2 | 457.1 | 2961.2 | 97.2 |
| 25 | 2 | PASS | 50 / 50 | 0 / 0 | 28.883 | 1.731 | retry 14441.9 (8) | 217.7 | 495.7 | 2956.9 | 70.1 |
| 50 | 1 | PASS | 100 / 100 | 0 / 0 | 56.655 | 1.765 | retry 28236.7 (16) | 221.4 | 464.4 | 2948.9 | 78.1 |
| 50 | 2 | PASS | 100 / 100 | 0 / 0 | 56.522 | 1.769 | retry 28134.3 (16) | 221.8 | 776.2 | 2940.4 | 70.2 |
| 100 | 1 | PASS | 200 / 200 | 0 / 0 | 123.013 | 1.626 | retry 61375.7 (33) | 224.2 | 611.0 | 2865.0 | 95.4 |

C100 is a per-profile PASS with 200/200 completed; its worst p95 exceeds the configured 30 s escalation threshold, so no higher C was run. It is not a capacity/latency acceptance. C matrix workload cohorts are small and closed-loop.

## Soak first/last minute: per-workload latency, active backlog, and RSS

Minute buckets come from observer DB cohorts grouped on `completed_at`, filtered to measured sample indexes. The observer periodically re-reads the whole schema, so final retained values are used per bucket. First/last refer to first and last populated UTC minute, not exact soak boundaries. Active workflows (PENDING+RUNNING) and oldest pending age are from guard DB snapshots in the matching UTC minute; RSS is maximum sampled owned process-tree RSS in that minute.

| Profile | Edge | UTC minute | Workload | n | p50 ms | p95 ms | p99 ms | max active workflows sampled | max oldest pending s | peak tree RSS MiB | min RAM MiB |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| soak-600s | first | 2026-10-28 19:29 | diagnostic | 5 | 911.5 | 918.9 | 920.1 | 1 | 0.0 | 212.1 | 619.2 |
| soak-600s | first | 2026-10-28 19:29 | langgraph | 6 | 88.1 | 114.5 | 115.7 | 1 | 0.0 | 212.1 | 619.2 |
| soak-600s | first | 2026-10-28 19:29 | mixed | 6 | 166.8 | 193.5 | 194.4 | 1 | 0.0 | 212.1 | 619.2 |
| soak-600s | first | 2026-10-28 19:29 | pure | 6 | 245.3 | 282.0 | 285.2 | 1 | 0.0 | 212.1 | 619.2 |
| soak-600s | first | 2026-10-28 19:29 | rag | 6 | 67.9 | 122.1 | 122.6 | 1 | 0.0 | 212.1 | 619.2 |
| soak-600s | first | 2026-10-28 19:29 | retry | 6 | 4191.6 | 4271.4 | 4286.3 | 1 | 0.0 | 212.1 | 619.2 |
| soak-600s | last | 2026-10-28 19:38 | diagnostic | 10 | 912.9 | 1164.5 | 1298.3 | 1 | 0.0 | 167.0 | 1043.1 |
| soak-600s | last | 2026-10-28 19:38 | langgraph | 10 | 92.0 | 126.6 | 131.0 | 1 | 0.0 | 167.0 | 1043.1 |
| soak-600s | last | 2026-10-28 19:38 | mixed | 10 | 135.0 | 203.1 | 207.7 | 1 | 0.0 | 167.0 | 1043.1 |
| soak-600s | last | 2026-10-28 19:38 | pure | 10 | 247.2 | 294.9 | 303.2 | 1 | 0.0 | 167.0 | 1043.1 |
| soak-600s | last | 2026-10-28 19:38 | rag | 10 | 92.4 | 139.7 | 141.7 | 1 | 0.0 | 167.0 | 1043.1 |
| soak-600s | last | 2026-10-28 19:38 | retry | 10 | 4192.5 | 4273.6 | 4276.5 | 1 | 0.0 | 167.0 | 1043.1 |
| soak-1800s | first | 2026-10-28 19:39 | diagnostic | 4 | 1072.1 | 1170.5 | 1176.4 | 1 | 0.0 | 213.7 | 1015.5 |
| soak-1800s | first | 2026-10-28 19:39 | langgraph | 5 | 130.9 | 995.7 | 1069.6 | 1 | 0.0 | 213.7 | 1015.5 |
| soak-1800s | first | 2026-10-28 19:39 | mixed | 5 | 273.9 | 1066.5 | 1130.7 | 1 | 0.0 | 213.7 | 1015.5 |
| soak-1800s | first | 2026-10-28 19:39 | pure | 5 | 368.7 | 1154.6 | 1179.7 | 1 | 0.0 | 213.7 | 1015.5 |
| soak-1800s | first | 2026-10-28 19:39 | rag | 5 | 240.7 | 497.7 | 507.8 | 1 | 0.0 | 213.7 | 1015.5 |
| soak-1800s | first | 2026-10-28 19:39 | retry | 4 | 4343.5 | 4489.6 | 4502.4 | 1 | 0.0 | 213.7 | 1015.5 |
| soak-1800s | last | 2026-10-28 20:09 | diagnostic | 5 | 1035.1 | 1208.4 | 1227.2 | 5 | 0.618 | 150.1 | 861.1 |
| soak-1800s | last | 2026-10-28 20:09 | langgraph | 4 | 112.8 | 603.3 | 671.7 | 5 | 0.618 | 150.1 | 861.1 |
| soak-1800s | last | 2026-10-28 20:09 | mixed | 4 | 397.2 | 1184.7 | 1268.6 | 5 | 0.618 | 150.1 | 861.1 |
| soak-1800s | last | 2026-10-28 20:09 | pure | 4 | 826.3 | 1212.1 | 1220.1 | 5 | 0.618 | 150.1 | 861.1 |
| soak-1800s | last | 2026-10-28 20:09 | rag | 4 | 149.2 | 212.4 | 217.7 | 5 | 0.618 | 150.1 | 861.1 |
| soak-1800s | last | 2026-10-28 20:09 | retry | 4 | 4238.0 | 4386.2 | 4404.8 | 5 | 0.618 | 150.1 | 861.1 |

### Whole-soak summaries

| Profile | Result | Completed | Measured s | Completed/s | Accepted failure rate | Guard peak tree RSS MiB | Guard min RAM MiB | DB growth MiB | Connections peak / max |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| soak-600s | PASS | 597/597 | 600.067 | 0.995 | 0.000% | 213.7 | 517.0 | 14.62 | 7/64 |
| soak-1800s | PASS | 2340/2340 | 1804.332 | 1.297 | 0.000% | 214.6 | 664.2 | 55.21 | 9/64 |

The guard-level peaks cover the full wrapper observation period; per-minute RSS shown above is a sampled minute slice. Database growth includes retained run data.

## Matched post-profile comparisons

All repeated comparisons use the same six-workload mix and requested C=10, except post-recovery (C=5). `slots2`/`slots4` vary per-worker concurrency; `workers2` doubles worker processes; `polling` disables Redis wake hints.

| Profile | Trial | Topology | Result | Workflows | Measured s | Completed/s | Worst workload p95 ms (n) | Peak tree RSS MiB | Min RAM MiB | Redis |
|---|---:|---|---|---:|---:|---:|---|---:|---:|---|
| slots2 | 1 | 1R+1P; 2 slots/worker | PASS | 60 | 35.983 | 1.667 | retry 6988.3 (10) | 217.2 | 530.0 | measured |
| slots2 | 2 | 1R+1P; 2 slots/worker | PASS | 60 | 36.783 | 1.631 | retry 7244.5 (10) | 215.2 | 502.9 | measured |
| slots4 | 1 | 1R+1P; 4 slots/worker | PASS | 60 | 31.833 | 1.885 | retry 5960.3 (10) | 217.3 | 555.2 | measured |
| slots4 | 2 | 1R+1P; 4 slots/worker | PASS | 60 | 30.185 | 1.988 | retry 5585.3 (10) | 217.6 | 443.9 | measured |
| workers2 | 1 | 2R+2P; 2 slots/worker | PASS | 60 | 28.541 | 2.102 | retry 5146.6 (10) | 331.3 | 548.4 | measured |
| workers2 | 2 | 2R+2P; 2 slots/worker | PASS | 60 | 28.635 | 2.095 | retry 5263.1 (10) | 330.0 | 637.8 | measured |
| polling | 1 | 1R+1P; 2 slots/worker | PASS | 60 | 34.611 | 1.734 | retry 6480.6 (10) | 215.0 | 746.2 | not_configured |
| polling | 2 | 1R+1P; 2 slots/worker | PASS | 60 | 34.943 | 1.717 | retry 6605.1 (10) | 215.2 | 234.9 | not_configured |
| fault-coordinator-9ef042e982f4 | — | 1R+1P; 2 slots/worker | PASS | 40 | 35.566 | 1.125 | mixed 20397.6 (7) | 216.8 | 705.9 | measured |
| fault-worker-verified-2e539d4d049a | — | 1R+2P; 2 slots/worker | PASS | 40 | 34.548 | 1.158 | langgraph 14708.3 (7) | 317.9 | 734.8 | measured |
| fault-redis-deecfb79eff2 | — | 1R+1P; 2 slots/worker | PASS | 40 | 21.625 | 1.850 | retry 6513.6 (6) | 238.2 | 707.6 | partial |
| post-recovery-cc08ec0a2218 | — | 1R+1P; 2 slots/worker | PASS | 24 | 18.713 | 1.283 | retry 4560.3 (4) | 213.7 | 719.4 | measured |

Per-workload p50/p95 are retained in the adjacent JSON summary under `post_profile_comparisons`; no percentile is averaged across heterogeneous workloads. Load reports explicitly leave queue depth, claim request latency, and worker result submission latency unavailable.

## Recovery profiles and explicitly unmeasured boundaries

| Fault/profile | Outcome | Workflows / rate | Measured event | Recovery / unknown |
|---|---|---:|---|---|
| coordinator_crash_restart / fault-coordinator-9ef042e982f4 | PASS | 40 / 1.125/s | coordinator ready 239.45789999561384 ms | not_measured_by_this_hook; queue depth/result-send latency unknown |
| python_worker_crash / fault-worker-verified-2e539d4d049a | PASS | 40 / 1.158/s | captured processes exited=True | not_measured_by_this_hook; queue depth/result-send latency unknown |
| redis_outage / fault-redis-deecfb79eff2 | PASS | 40 / 1.850/s | Redis unavailable verified; PG claim observed in 1025.7 ms | end-to-end workflow recovery latency not measured; queue depth/result-send latency unknown |
| post-recovery baseline / post-recovery-cc08ec0a2218 | PASS | 24 / 1.283/s | post-fault 24-workflow profile; no fault injected | paired causal delta not established; queue depth/result-send latency unknown |

The coordinator fault event includes a null workflow-recovery latency with status `not_measured_by_this_hook`; the worker crash event likewise has null recovery latency despite confirming captured process termination. The Redis outage event records a PostgreSQL claim while Redis was verified unavailable, but no end-to-end workflow recovery latency. The post-recovery profile reports successful completions but is not a paired before/after intervention measurement.

## Worker fairness: 1+1 versus 2+2

Four long (1,000 ms) and four short (50 ms) pure Python delay workflows were submitted together. Latency is measured from the first submission to each workflow completion, so short jobs include queueing behind long jobs; this is a two-cohort local observation, not a scheduler fairness guarantee.

| Topology | Class | n | p50 ms | p95 ms | p99 ms |
|---|---|---:|---:|---:|---:|
| 1+1 | long | 4 | 1793.6 | 2344.3 | 2346.3 |
| 1+1 | short | 4 | 2634.4 | 2739.6 | 2743.4 |
| 2+2 | long | 4 | 1219.5 | 1248.1 | 1250.7 |
| 2+2 | short | 4 | 1391.9 | 1440.3 | 1442.5 |


## Latest console/browser report

Latest retained report: `target\benchmark-results\m10b\console\m10b-console-da5e34b754fb\report.json`; result `passed`. Earlier attempts are retained with their own statuses in the JSON summary.

### Studio APIs during active 256-node workflow

| Endpoint | n | p50 ms | p95 ms | p99 ms | max response bytes |
|---|---:|---:|---:|---:|---:|
| workflow_list | 20 | 7.76 | 9.81 | 9.88 | 18492 |
| workflow_detail | 20 | 3.96 | 6.43 | 6.86 | 215 |
| graph | 20 | 11.09 | 14.14 | 15.01 | 34878 |
| steps_page | 20 | 13.68 | 15.86 | 17.14 | 51435 |
| trace_page | 20 | 13.50 | 16.06 | 16.70 | 2714 |
| attempts | 20 | 10.77 | 14.89 | 16.12 | 604 |
| workers | 20 | 8.31 | 10.56 | 11.48 | 4704 |
| evaluations | 20 | 6.19 | 9.70 | 9.80 | 42 |
| approvals | 20 | 19.83 | 23.02 | 23.40 | 34 |
| simulation_artifacts | 20 | 6.12 | 7.07 | 7.14 | 405 |

Browser probe: passed; 20.02 s on one isolated loopback Edge page; 256 nodes rendered; route render 2223.8 ms; trace click→API response 460.3 ms (next frame 686.9 ms; not INP). During the interval it observed 19 successful API requests (200: 19), p50/p95/p99 16.77/148.14/148.14 ms, 0 blocked external requests and 0 page errors.

### Recorded unknowns and scope limits

- Across load profiles, reports explicitly leave global service rate, queue depth, claim request latency, worker result-submission latency, per-step DAG readiness, and Rust handler-only duration unavailable. Use only first-step queue wait and persisted attempt boundaries where reported.
- Minute-level backlog/RSS are sampled and aligned to completed-workflow UTC buckets, not exact load window edges.
- The console/browser values are local actual-stack probe measurements; they do not describe hosted users or production concurrency.

## Final pagination-verified Studio repeat

The earlier console table remains the first successful observation. This follow-up used corrected strict API-envelope assertions; timings vary with the shared host.

Report: `target\benchmark-results\m10b\console\m10b-console-9ffe669ac41f\report.json`; status **passed**.

| Endpoint | n | p50 ms | p95 ms | p99 ms | max bytes |
|---|---:|---:|---:|---:|---:|
| workflow_list | 20 | 7.98 | 11.50 | 12.24 | 18528 |
| workflow_detail | 20 | 3.31 | 4.35 | 4.82 | 215 |
| graph | 20 | 8.60 | 9.99 | 11.03 | 34878 |
| steps_page | 20 | 13.68 | 16.31 | 17.34 | 51435 |
| trace_page | 20 | 9.94 | 17.63 | 22.72 | 2714 |
| attempts | 20 | 7.16 | 9.05 | 9.72 | 604 |
| workers | 20 | 4.63 | 5.74 | 6.75 | 6262 |
| evaluations | 20 | 4.31 | 6.00 | 6.07 | 42 |
| approvals | 20 | 12.57 | 16.62 | 19.06 | 34 |
| simulation_artifacts | 20 | 4.45 | 5.68 | 6.17 | 405 |

PostgreSQL interruption: 12/12 completed, 2 active attempts and 10 pending workflows before fault; pause/control 3469.85 ms; unpause-to-drain 5756.63 ms. Zero lost workflows, duplicate successful steps or invalid terminal transitions. Single three-second process pause, separate from the soak.
