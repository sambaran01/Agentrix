# M10 Campaign B plan

Preserve Campaign A/RC1 dirty tree. Root controls one measurement at a time.
Luna streams: deterministic workload fixtures; DB/Redis profiling; Studio/API
probe; worker/concurrency harness; independent acceptance audit after handoff.

1. Hardware/topology baseline, explicit stop limits and owned loopback services.
2. Bounded pilot, then two trials per offered concurrency1/10/25/50/100 and only
higher if prior latency/error/resource conditions permit. Warmups excluded.
3. Ten-minute baseline soak, then30-minute sustained soak if safety holds; no
concurrent builds/tests/browser loads during measured intervals. Monitor1s,
flush trends, stop early with evidence if unsafe. No24h extrapolation.
4. Serialized failure, polling-vs-Redis, topology/fairness, standalone SDK replay,
local pgvector and fake-provider measurements. Avoid falsely labeling fixture
retrieval as semantic generation or DAG roots as parallel execution.
5. Profile actual SQL/plans/polling; apply only measured narrowly justified fixes,
red/green regression and same-config before/after; otherwise document nofix.
6. Actual Studio/API/browser under workflow activity. Independent review.
7. Full Python/Rust/frontend/M7/process/replay regression, exact result statuses,
ownedcleanup, source/evidence manifest, docs/M10_CAMPAIGN_B_ACCEPTANCE.md.

Safety: availableRAM floor384MiB (preflight878.9MB); aggregate childRSS cap1GiB;
free disk floor2GiB; hostCPU>=90% for30consecutive1s samples abort; two consecutive
RAM/disk/RSS breaches abort; terminate only captured owned child process trees.
Stop concurrency escalation at any invariant error, measured failure>1%, p95E2E
>30s or >3x prior p95, or guard stop. Container PG384MiB/Redis64MiB, loopbackonly.
No cloud/model/paidcalls, hostedCI, commits/push, disablingdurability/M7/logging.
