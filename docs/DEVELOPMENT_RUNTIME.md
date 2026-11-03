# Agentrix Development Runtime

**Status (2026-11-02):** an isolated PostgreSQL/pgvector runtime and the M11 development coordinator and Python worker were verified locally. The native PostgreSQL PL/pgSQL loader issue remains unexplained; the isolated container below avoids modifying that installation. See [M11.4.3 execution environment acceptance](M11_4_3_EXECUTION_ENVIRONMENT_ACCEPTANCE.md) and the historical [M11.4.2 report](M11_4_2_POSTGRES_RUNTIME_RECOVERY_ACCEPTANCE.md).

## Isolation map

| Purpose | Identity | Safety boundary |
|---|---|---|
| Shared PostgreSQL service | `C:\Program Files\PostgreSQL\18\data`, port `5432` | Never restart, reconfigure, or use for Agentrix acceptance |
| Existing M11 test cluster | `C:\Users\Lenovo\Agentrix-test-postgres-m11`, port `55432` | Preserve as historical/test infrastructure |
| Isolated M11 development PostgreSQL | Container `agentrix-m1143-postgres`, image `pgvector/pgvector:0.8.7-pg18`, host `127.0.0.1:5433`, database `agentrix_dev`, role `agentrix_app` | Separate task-created Docker volume; do not point it at native data directories |
| Existing M6 Redis | Container `agentrix-m62-redis-9e48f1dff24444e0b2a04d0463ba8ccf`, host `127.0.0.1:60007` | Reused loopback-only instance; do not delete or prune it as part of M11 work |
| Historical coordinator and Studio | ports `8080`, `8765`, and `5173` | Leave running; do not repoint or restart |
| M11 development coordinator | `target/release/agentrix-coordinator.exe`, `127.0.0.1:8081` | Development-only environment and worker-token map |
| M11 development worker | Trusted Python registry `fixtures.m11_byok_worker:build_registry` | Connects only to the loopback coordinator and local provider fixture |

The PostgreSQL container used the immutable image digest `sha256:c29f30688a9ad961691bdf0ec1650717cc132a5814619d80f80463d6e4c42e47` and a dedicated Docker volume. The existing native cluster and its data directory were preserved. The Redis container predates this M11 run and was not recreated or removed.

Private development configuration remains in ignored files under `target/agentrix-dev/`. The values must not be printed, copied into command arguments, checked in, or pasted into logs. The files used by this setup are `agentrix-dev.env`, `worker.env`, `m11-provider.env`, `operator.token`, and `pgpass`.

## Start and verify PostgreSQL

Run Docker commands from the authorized Windows user session that can access Docker Desktop's named pipe. Do not change pipe ACLs or use an unauthenticated TCP Docker endpoint.

```powershell
$container = 'agentrix-m1143-postgres'
if ((docker inspect --format '{{.State.Running}}' $container) -ne 'true') {
    docker start $container
}
docker exec $container pg_isready -h 127.0.0.1 -p 5432 -d agentrix_dev -U agentrix_app

$env:PGPASSFILE = (Resolve-Path .\target\agentrix-dev\pgpass).Path
& 'C:\Program Files\PostgreSQL\18\bin\psql.exe' `
  -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 5433 `
  -d agentrix_dev -U agentrix_app -At `
  -c "SELECT current_database(), current_user, current_setting('server_version'); SELECT extname, extversion FROM pg_extension WHERE extname IN ('plpgsql','vector') ORDER BY extname;"
```

The role used for this runtime is `agentrix_app`; the container does not define a `postgres` login role. Use the configured app role for checks instead of assuming a default administrative role. At acceptance, PostgreSQL reported 18.6, `plpgsql` 1.0, and `vector` 0.8.7. A transaction-only function and trigger probe returned `42` for both results and was rolled back.

Before applying migrations to a newly provisioned runtime, run the PL/pgSQL function and trigger check first. The container already has migrations 1–19 applied. Never manually edit `_sqlx_migrations`.

## Load private process configuration

The following helper loads a private key/value file into the current PowerShell process environment without echoing its contents. Keep the terminal private and do not enable command tracing.

```powershell
function Import-PrivateEnvironment([string]$Path) {
    foreach ($line in Get-Content -LiteralPath $Path) {
        if ($line -match '^\s*([^#=]+)=(.*)$') {
            [Environment]::SetEnvironmentVariable(
                $Matches[1].Trim(), $Matches[2], 'Process'
            )
        }
    }
}
```

## Start the M11 coordinator and local fixtures

First verify that port `8081` is not owned by another process. Load only the development file and clear any legacy shared worker-token variable before starting the coordinator:

```powershell
Import-PrivateEnvironment '.\target\agentrix-dev\agentrix-dev.env'
Remove-Item Env:AGENTRIX_WORKER_AUTH_TOKEN -ErrorAction SilentlyContinue
$coordinator = Start-Process `
  -FilePath (Resolve-Path '.\target\release\agentrix-coordinator.exe') `
  -WorkingDirectory (Get-Location).Path `
  -RedirectStandardOutput '.\target\agentrix-dev\coordinator-1143.stdout.log' `
  -RedirectStandardError '.\target\agentrix-dev\coordinator-1143.stderr.log' `
  -WindowStyle Hidden -PassThru
$coordinator.Id
Invoke-RestMethod 'http://127.0.0.1:8081/health/live'
Invoke-RestMethod 'http://127.0.0.1:8081/health/ready'
Invoke-RestMethod 'http://127.0.0.1:8081/v1/console/health'
```

The configuration selects PostgreSQL persistence, the database migration mode, loopback binding, worker authentication-token mapping, and the development vault key. Keep the coordinator on `127.0.0.1:8081`; do not copy a historical worker token.

Start the deterministic provider in its own terminal after loading only its private fixture configuration:

```powershell
Import-PrivateEnvironment '.\target\agentrix-dev\m11-provider.env'
uv run python tests/fixtures/m11_local_openai_server.py
```

Start the trusted acceptance worker in another terminal. It validates that the provider URL is an explicit loopback `/v1` endpoint before constructing its managed adapter:

```powershell
Import-PrivateEnvironment '.\target\agentrix-dev\worker.env'
Import-PrivateEnvironment '.\target\agentrix-dev\m11-provider.env'
$env:PYTHONPATH = 'tests'
uv run agentrix worker start --app fixtures.m11_byok_worker:build_registry
```

Confirm the worker through the coordinator health and worker-inspection APIs. An expired lease or heartbeat is not proof that the process is dead. The acceptance run observed worker generation 6 and one healthy Python worker; the coordinator reported no Rust workers registered.

## Reproduce the local BYOK workflow and benchmark

The four-node workflow uses a development BYOK credential and the loopback OpenAI-compatible fixture. It does not call a paid provider. Run the benchmark only after coordinator readiness, worker registration, and provider readiness have been checked:

```powershell
uv run python benchmarks/performance/run_m11_byok.py `
  --operator-token-file target/agentrix-dev/operator.token `
  --credential-id bf2c7511-e49f-44bc-89e5-88b544502605 `
  --provider-counter-file target/agentrix-dev/m11-provider-count.txt `
  --provider-request-log target/agentrix-dev/m11-provider-requests.jsonl `
  --coordinator-pid <verified-coordinator-pid> `
  --worker-pid <verified-python-worker-pid> `
  --samples 30 --warmups 3 --concurrency 1 5 10 `
  --output target/distributed/m1143-byok-benchmark.json
```

For Redis mode, start or verify the existing loopback Redis container and configure the coordinator with its loopback Redis URL before startup. For PostgreSQL-polling mode, leave the Redis URL unset. Use separate output filenames. The benchmark output and detailed logs are under ignored `target/`; the acceptance document records summarized evidence without including tokens or fixture secrets.

## Restart and shutdown

Restart only a process or container whose current identity you have just verified. Capture the PID returned by `Start-Process`; before stopping it, verify that PID still owns `127.0.0.1:8081` and still resolves to `target/release/agentrix-coordinator.exe`. Stop only that coordinator PID. Stop the Python worker with its terminal's Ctrl+C, allowing it to unregister and shut down; do not kill a reused PID. Do not stop the Windows PostgreSQL service, native test cluster, historical coordinator, or pre-existing Redis container.

To stop the task-created development PostgreSQL container after saving any needed evidence, verify its exact name and container ID, then run `docker stop agentrix-m1143-postgres`. Do not remove its volume. This M11.4.3 acceptance left the database, Redis, coordinator, and worker running for development use.

After a coordinator restart, verify readiness and PostgreSQL identity before restarting the worker. Recheck the active registration generation and inspect the persisted workflow before making any retry decision. The development vault key must remain the same across coordinator restarts so existing encrypted credentials remain readable.

## Historical services

The native PL/pgSQL loader failure remains unresolved. It was bypassed only by using the separate, known-good PostgreSQL container; no DLL, global PATH, service account, ACL, Windows PostgreSQL service, or historical database was modified. See the acceptance report for the exact loader evidence and remaining security/release gates.

## Local Studio API and frontend

The LLM labs use the loopback Python Studio API and same-origin Vite proxy. These
services are separate from the Rust coordinator; durable workflow state remains
in PostgreSQL through the coordinator. The Studio API stores bounded lab
artifacts under `.agentrix/studio` and does not make provider calls at startup.

In a dedicated PowerShell terminal, load only the private fixture/provider
configuration when using the local OpenAI-compatible test server, then start
the current API:

```powershell
Import-PrivateEnvironment '.\target\agentrix-dev\m11-provider.env'
$env:AGENTRIX_CONSOLE_COORDINATOR_URL = 'http://127.0.0.1:8081'
$env:AGENTRIX_STUDIO_ALLOW_LIVE_PROVIDER_CALLS = 'true'
uv run python scripts/dev/run_studio_api.py
```

The `true` setting permits an explicitly submitted Studio operation to call its
registered provider. Keep the local fixture on loopback and never set this for
an external provider without intentionally authorizing the call and its cost.
The browser cannot supply a provider URL, credential, shell command, or worker
token.

The persistent RAG routes require `AGENTRIX_DATABASE_URL` and
`AGENTRIX_CONSOLE_COORDINATOR_URL=http://127.0.0.1:8081`. The Studio API
validates the browser's short-lived HttpOnly operator session with the
coordinator and derives the RAG owner from that authenticated session. Do not
set a static owner ID or accept one from browser input. Mutations also require
the coordinator-issued CSRF token. The Vite `/api/v1/rag` proxy sends these
requests to the Studio API under the same browser cookie path used by the
coordinator session. Apply migrations only after validating them against the
isolated pgvector test database and backing up the development database.

Start the current Studio API with the private development database and provider
fixture settings loaded:

```powershell
Import-PrivateEnvironment '.\target\agentrix-dev\agentrix-dev.env'
Import-PrivateEnvironment '.\target\agentrix-dev\m11-provider.env'
$env:AGENTRIX_CONSOLE_COORDINATOR_URL = 'http://127.0.0.1:8081'
uv run python scripts/dev/run_studio_api.py
```

The RAG lab defaults to deterministic local embeddings for offline use. A RAG
answer generation request is an explicit provider call and requires the
browser's operator session, a registered provider/model, and its explicit
data-sharing acknowledgment. No provider call is made at startup. Persistent
RAG documents, chunks, embeddings, and run evidence are stored in PostgreSQL;
the `.agentrix/studio` directory remains for bounded local lab artifacts.

M11.6.3 local acceptance verified migrations 0020–0021 on the development
database, persistent pgvector retrieval, local fixture generation, and browser
history after an API restart. Interrupted ingestion is marked
`FAILED/SERVICE_RESTARTED` and can be retried from the RAG document list. The
acceptance record is `docs/M11_6_3_RAG_RUNTIME_ACCEPTANCE.md`. The local Redis
container may answer `PING` while remaining unconfigured in the coordinator;
check `/v1/console/health` and expect PostgreSQL polling fallback until Redis is
explicitly configured.

In another terminal, start Vite with explicit loopback targets:

```powershell
$env:AGENTRIX_CONSOLE_COORDINATOR_URL = 'http://127.0.0.1:8081'
$env:AGENTRIX_CONSOLE_STUDIO_URL = 'http://127.0.0.1:8766'
npm run dev -- --host 127.0.0.1 --strictPort --port 5174
```

Open `http://127.0.0.1:5174`. Provider management uses the local operator
credential to create a short-lived HttpOnly session; the credential is not
stored in browser storage. Protected reads use that session. If recovery
evidence reports an expired session, unlock again from **Models & Providers**.
Do not disable authentication. Verify `/api/v1/health`,
`/api/v1/evaluations/rag-lab/capabilities`, coordinator readiness, and worker
registration before manual execution. To stop services, stop only the
task-created Studio API and Vite terminals with Ctrl+C; use the identity and
shutdown guidance above for the coordinator and worker. Do not reset or recreate
the development database or Redis container.
