# AWS Bedrock M9 acceptance

**Current continuation:** 2026-10-28 (Asia/Calcutta).
**Status:** Local stack and mocked Bedrock acceptance verified; live AWS acceptance
remains pending by the user's explicit choice. M9 is open, with no live Bedrock
request, IAM/account verification, or embedding acceptance claimed.

## Revision, scope, and safety

- Baseline HEAD: `25d1b031e45238ebd5297d0273ac4ac907765809`.
- The worktree began with only pre-existing untracked `.agentrix/` data. This
  continuation changes acceptance documentation, adds a bounded smoke harness and
  offline tests, and repairs one timing-sensitive Rust integration test.
- No production provider or M7 policy/approval semantics changed. No commit, push,
  AWS infrastructure deployment, credential disclosure, or model download occurred.
- Existing PostgreSQL on 5432 and unrelated local resources were left untouched.
  Task-owned services and containers have explicit cleanup boundaries.

## Local infrastructure diagnosis and recovery

| Component | Fresh evidence |
|---|---|
| Windows sandbox/loopback | Sandboxed Python initialization can hang in `socket.socketpair()` fallback `accept()` while creating asyncio's self-pipe. Approved local execution outside the restricted sandbox supports loopback; real browser/backend requests then succeed. No firewall, sandbox, or security restriction was disabled. |
| Docker Desktop/Engine | CLI context `desktop-linux` initially failed on absent `npipe:////./pipe/dockerDesktopLinuxEngine`. The installed launcher was found under `C:/Users/Lenovo/AppData/Local/Programs/DockerDesktop/Docker Desktop.exe`; starting it normally restored Engine 29.9.2. The standard Program Files path was misleading. |
| WSL2 | Default distro `docker-desktop`, version 2. Docker startup recovered its existing engine; no distro reset or installation. |
| Native PostgreSQL | Existing PostgreSQL 18 on 5432 accepts connections. Reused only the task-owned stopped cluster under `target/fullstack-acceptance-pg-20261028`, bound to `127.0.0.1:55439`. |
| pgvector | Native extension absent, but cached Docker `pgvector/pgvector:pg18-trixie` supplied extension 0.8.7. Existing M8 runner verified its disposable server on loopback port 15698 and vector integration tests. |
| Redis | No native redis-server/CLI/Memurai or 6379 listener. Cached `redis:7-alpine` supplied the runner-owned Redis on loopback port 4181; PING/streams and three Redis security cases passed. |
| Coordinator | Real process on `127.0.0.1:8080`, separate acceptance database; direct and Vite-proxied readiness returned HTTP 200. |
| Rust/Python workers | Both registered ACTIVE, generation 1, with fresh heartbeat/lease rows. A Python worker executed the inspected durable workflow. |
| Studio API | Real loopback service on 8765, live provider calls disabled; direct and Vite-proxied health returned HTTP 200. |
| Vite | Real service on 5173; health proxies and browser workflows verified. Startup output alone was not used as acceptance. |

The existing M8 runner requires PowerShell 7: Windows PowerShell 5.1 stopped before
container startup because `RandomNumberGenerator.Fill` is unavailable. Retrying
under the installed PowerShell 7.6.5 succeeded. This was a runtime prerequisite,
not a container/database failure.

## Real workflow and browser acceptance

Workflow `m9-acceptance-python-810d37e4`, ID
`cce41816-21ed-49c1-af3f-5a3183f9e33e`, executed `python.agent.echo` and completed.
Database inspection confirmed one SUCCEEDED attempt from the registered Python
worker, seven persisted workflow events, and one `ok` diagnostic span. The browser
debugger showed ten timeline entries with the attempt and complete span. Refresh
preserved COMPLETED status, the attempt, all ten entries, and diagnostic evidence.

Overview, Workflows/debugger, worker status and provider metadata were inspected
through actual local services. Both workers were ACTIVE with fresh heartbeats
before cleanup. No live provider test action was triggered. This verifies a
supported local workflow, not every model, dashboard action, or production load.

## Fresh regression and integration evidence

- Frontend: **248 passed across 30 files**, `--maxWorkers=1`; typecheck, lint and
  production build passed. The build transformed 2,621 modules.
- Focused Bedrock provider/embedding/recording/replay/Studio/harness tests:
  **103 passed**, no skips, using mocked transports. The final standalone smoke
  harness was also checked independently: **9 offline tests passed** and dry run
  made zero AWS requests.
- Full SDK mypy: **120 modules passed**. Ruff lint and formatting passed.
- Initial Rust workspace run: one retry integration test failed because a 50 ms
  future retry deadline elapsed across several database calls under load. The
  test now schedules five minutes in the future and retains its existing explicit
  SQL transition into the past before concurrent claims. No assertion, retry
  decision, runtime behavior, or M7 rule was removed. Focused regression passed.
- Full Rust workspace rerun with `--test-threads=1`: **passed** against the owned
  database. `cargo fmt --all -- --check` passed.
- Existing M8 runner: **exit 0**, including Clippy/workspace tests, four worker
  process tests, 27 PostgreSQL cases, 20 execution cases, two Python durable/worker
  cases, three Redis hint-security cases and five Qdrant/pgvector adapter cases.
  Vector-adapter acceptance uses deterministic/local vectors; it is not live
  Bedrock embedding generation or semantic quality evidence.
- Existing M6 Redis runner (`-Suite redis`): **exit 0**, including three Redis
  security tests and the previously ignored Redis outage/restart + process-restart
  persistence case (1/1, 17.64s). The wrapper verified PING/XADD/XREAD/DEL on its
  task-owned Redis at loopback port 60146 and PostgreSQL 18.6 + pgvector 0.8.7.
- Initial full Python run: **1,025 passed, 1 failed, 4 skipped, 9 deselected**.
  The failure used `test.ambiguous` against a coordinator built without the required
  `test-support` feature. The documented feature build fixed that prerequisite;
  M8 durable/independent-worker rerun passed. A fresh complete run uses copied
  stable binaries via `AGENTRIX_COORDINATOR_BINARY` and `AGENTRIX_WORKER_BINARY`
  so concurrent Cargo profiles cannot replace them. Final result: **1,035 passed,
  4 skipped, 9 live tests deselected in 187.81s**. The four skips were the two
  Docker-owned PostgreSQL restart/security profiles, excluded Chroma, and the
  unset pgvector DSN in this particular run; pgvector adapter acceptance passed
  separately in the M8 runner. No failed initial run was counted as a pass.

## Bounded Bedrock smoke preparation — AWS remains pending

Only local files/environment were inspected. Shared credentials have the default
static credential fields; the shared default region is `ap-south-2`. There is no
configured Bedrock model, environment/profile override, or Bedrock `.env` setting.
This is credential configuration presence, not credential validity or IAM proof.
No STS, Bedrock, IAM, credential-process/SSO or metadata-service request was made.

The prepared candidate is `amazon.nova-micro-v1:0` using Converse in `us-east-1`.
AWS's [model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-micro.html)
lists that in-region target; this differs from the locally configured region and
requires explicit authorization. Account entitlement and `bedrock:InvokeModel`
permission remain unknown; local configuration cannot establish them.

The public [AWS pricing page](https://aws.amazon.com/bedrock/pricing/) was inspected
in the browser with Amazon Nova, Geo/in-region, US East (N. Virginia), Standard
Tier selected: USD $0.035 per million input and $0.14 per million output tokens.
At 128 input tokens and one output token, the estimated maximum is $0.00000462.
The harness refuses a configured-rate estimate at or above $0.001; this is a
preflight threshold, not an AWS-enforced spending limit.

The exact proposed bundle is at most one each of:

1. STS `GetCallerIdentity`, suppressing identity values from artifacts/output.
2. Bedrock `GetFoundationModelAvailability` for the specified model/region.
3. Runtime `CountTokens` for fixed prompt `Reply with OK.`, requiring <=128 inputs.
4. Runtime `Converse` for that same prompt/model/region, `maxTokens=1`.

Every SDK client uses one total attempt (zero retries). Failure at any preflight
stops generation; unsupported Nova token counting is a stop, not fallback. There
is no IAM simulation, embedding, streaming, fallback region/model, or provisioning.

The user selected **Keep AWS testing pending** when asked to approve that bundle.
**No AWS call is authorized or executed.** Actual AWS request count and cost remain
zero; live generation, recording/replay of a live response, IAM access, and live
provider dashboard success remain unverified.

Preparation artifacts:

- [Exact proposal and references](M9_BEDROCK_SMOKE_PROPOSAL.md).
- `scripts/run_m9_bedrock_smoke.py`: dry run by default, explicit execution gate,
  one-generation guard, static default credential-source check, no endpoint
  overrides, safe artifact directory under `target/`, strict offline replay, and
  sanitized evidence summary. Mocked tests verify no duplicate provider call.
- Optional `--serve-evidence` exposes the **same** successful Studio runtime on
  loopback after an approved invocation for browser inspection. Its used-once
  provider refuses subsequent generation requests before reaching AWS.
- ASGI API evidence is explicitly distinct from real browser/live AWS evidence.

## Reproduction commands

Run these only against task-owned databases and the approved local environment:

```powershell
# Existing Docker runner (PowerShell 7, cached local pgvector/Redis images)
pwsh -File scripts/run_m8_local_acceptance.ps1 -WithRedis -RunPythonVectorIntegrationTests
# Existing Redis lifecycle runner, when its guarded PostgreSQL prerequisites hold
pwsh -File scripts/run_m62_acceptance.ps1 -Suite redis -Workflows 3 -Concurrency 2 -Output target/distributed/m9-redis-acceptance-20261028.json

$env:AGENTRIX_TEST_DATABASE_URL = "postgres://agentrix_acceptance@127.0.0.1:55439/agentrix_test_fullstack"
cargo test --workspace --quiet -- --test-threads=1
cargo fmt --all -- --check
cargo clippy --workspace --all-targets -- -D warnings
cargo build --workspace

# Build documented test handlers before Python durable acceptance; use stable copies
cargo build --locked -p agentrix-coordinator -p agentrix-worker --features test-support
New-Item -ItemType Directory -Path target/m9-stable-20261028 -Force
Copy-Item target/debug/agentrix-coordinator.exe target/m9-stable-20261028/agentrix-coordinator.exe
Copy-Item target/debug/agentrix-worker.exe target/m9-stable-20261028/agentrix-worker.exe
$env:AGENTRIX_COORDINATOR_BINARY = (Resolve-Path target/m9-stable-20261028/agentrix-coordinator.exe).Path
$env:AGENTRIX_WORKER_BINARY = (Resolve-Path target/m9-stable-20261028/agentrix-worker.exe).Path
$env:AGENTRIX_DURABLE_TEST_DATABASE_URL = "postgres://agentrix_acceptance@127.0.0.1:55439/agentrix_test_python_e2e"
.\.venv\Scripts\pytest.exe -q -ra
.\.venv\Scripts\mypy.exe packages/python-sdk/src
# Safe preparation only: does not contact AWS, even with --serve-evidence
.\.venv\Scripts\python.exe scripts/run_m9_bedrock_smoke.py
```

See [local startup instructions](BEDROCK_CONFIGURATION.md) for loopback ports and
[previous full-system evidence](FULL_SYSTEM_ACCEPTANCE.md) for the prior run.
Known Chroma advisories remain a separate release security blocker; Chroma was
not enabled. Hosted CI was not run. M9 remains open for user-authorized live AWS
acceptance, independent of successful local infrastructure verification.

## Cleanup and retained evidence

Owned coordinator, Rust/Python workers, Studio and Vite processes were stopped.
Both Docker runners cleaned their own containers; `docker ps -a` was empty.
Root stopped only `target/fullstack-acceptance-pg-20261028`: port 55439 then returned
no response while the unrelated 5432 server still accepted connections. Docker
Desktop remains available as a normal local application; no global engine reset
or unrelated resource deletion occurred.

The M6 `-Suite redis` command did not emit the requested JSON output file; test
output is the evidence, not a nonexistent artifact. Root regression logs are in
ignored `target/m9-rust-acceptance-final-20261028.log` and
`target/m9-python-acceptance-final-20261028.log`. Generated database/binary files
remain under ignored `target/`; pre-existing `.agentrix/` was not removed.
