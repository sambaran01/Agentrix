[CmdletBinding()]
param(
    [switch]$WithRedis,
    [switch]$RunPythonVectorIntegrationTests,
    [switch]$KeepServicesForBrowser,
    [switch]$OnlyExecutionIntegration,
    [switch]$OnlyPythonVectorIntegration,
    [switch]$WithRustWorker
)

$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runId = [guid]::NewGuid().ToString("N")
$postgresImage = $null
$redisImage = "redis:7-alpine"
$postgresName = "agentrix-m8-pg-$($runId.Substring(0, 12))"
$redisName = "agentrix-m8-redis-$($runId.Substring(0, 12))"
$tempDirectory = Join-Path $env:TEMP "agentrix-m8-$runId"
$postgresEnvFile = Join-Path $tempDirectory "postgres.env"
$postgresContainerId = $null
$redisContainerId = $null
$coordinatorProcess = $null
$workerProcess = $null
$workerToken = $null
$workerId = $null
$postgresRunAttempted = $false
$redisRunAttempted = $false
$previousEnvironment = @{}

function Set-TaskEnvironment([string]$Name, [AllowNull()][string]$Value) {
    if (-not $script:previousEnvironment.ContainsKey($Name)) {
        $script:previousEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, "Process")
    }
    [Environment]::SetEnvironmentVariable($Name, $Value, "Process")
}

function Restore-TaskEnvironment {
    foreach ($name in $script:previousEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $script:previousEnvironment[$name], "Process")
    }
}

function Invoke-Checked([string]$Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Executable $($Arguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

function Select-VerifiedLocalDockerContext {
    $contextOutput = @(& docker context show 2>$null)
    $contextExitCode = $LASTEXITCODE
    $context = if ($contextOutput.Count -gt 0) { ([string]$contextOutput[0]).Trim() } else { "" }
    if ($contextExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($context)) {
        throw "Could not determine the selected Docker context."
    }

    $endpointOutput = @(& docker context inspect --format '{{.Endpoints.docker.Host}}' $context 2>$null)
    $endpointExitCode = $LASTEXITCODE
    $endpoint = if ($endpointOutput.Count -gt 0) { ([string]$endpointOutput[0]).Trim() } else { "" }
    $localEndpoint = $endpoint -match '^npipe:////\./pipe/docker(DesktopLinuxEngine|_engine)$' -or
        $endpoint -match '^unix:///var/run/docker\.sock$' -or
        $endpoint -match '^tcp://(127\.0\.0\.1|localhost|\[::1\]):\d+$'
    if ($endpointExitCode -ne 0 -or -not $localEndpoint) {
        throw "Refusing Docker context '$context' because its endpoint is not a recognized local engine."
    }
    if (-not [string]::IsNullOrWhiteSpace($env:DOCKER_HOST) -and
        $env:DOCKER_HOST -notmatch '^npipe:////\./pipe/docker(DesktopLinuxEngine|_engine)$' -and
        $env:DOCKER_HOST -notmatch '^unix:///var/run/docker\.sock$' -and
        $env:DOCKER_HOST -notmatch '^tcp://(127\.0\.0\.1|localhost|\[::1\]):\d+$') {
        throw "Refusing a non-local DOCKER_HOST override."
    }
    Set-TaskEnvironment "DOCKER_HOST" $null
    Set-TaskEnvironment "DOCKER_CONTEXT" $context
}

function Get-LoopbackPort {
    $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        return [int]$listener.LocalEndpoint.Port
    }
    finally {
        $listener.Stop()
    }
}

function Test-CoordinatorReady([string]$Url) {
    $request = [System.Net.HttpWebRequest]::Create($Url)
    $request.Proxy = $null
    $request.Timeout = 750
    try {
        $response = [System.Net.HttpWebResponse]$request.GetResponse()
        try { return $response.StatusCode -eq [System.Net.HttpStatusCode]::OK }
        finally { $response.Dispose() }
    }
    catch {
        return $false
    }
}

function Start-BrowserCoordinator {
    $binaryName = if ($env:OS -eq "Windows_NT") { "agentrix-coordinator.exe" } else { "agentrix-coordinator" }
    $binaryPath = Join-Path $repositoryRoot "target/debug/$binaryName"
    if (-not (Test-Path -LiteralPath $binaryPath -PathType Leaf)) {
        throw "Browser hold mode requires a built coordinator at target/debug/$binaryName. Build it first with cargo build --locked -p agentrix-coordinator."
    }

    $script:coordinatorPort = Get-LoopbackPort
    $script:coordinatorUrl = "http://127.0.0.1:$script:coordinatorPort"
    Set-TaskEnvironment "AGENTRIX_HTTP_ADDR" "127.0.0.1:$script:coordinatorPort"
    Set-TaskEnvironment "AGENTRIX_PERSISTENCE_MODE" "postgres"
    Set-TaskEnvironment "AGENTRIX_DATABASE_MIGRATION_MODE" "apply"
    Set-TaskEnvironment "AGENTRIX_EXECUTION_MODE" $(if ($WithRustWorker) { "remote" } else { "enabled" })
    Set-TaskEnvironment "AGENTRIX_WORKER_CONTROL_PLANE" $(if ($WithRustWorker) { "enabled" } else { "disabled" })
    Set-TaskEnvironment "AGENTRIX_WORKER_AUTH_TOKEN" $null
    Set-TaskEnvironment "AGENTRIX_PYTHON_WORKER_HANDLER_ALLOWLIST" $null
    Set-TaskEnvironment "AGENTRIX_LOG_LEVEL" "info"
    Set-TaskEnvironment "AGENTRIX_LOG_FORMAT" "json"
    # Browser hold runs without Redis; remove any inherited developer endpoint
    # from the child process environment after recording it for restoration.
    Remove-Item Env:AGENTRIX_REDIS_URL -ErrorAction SilentlyContinue
    if ($WithRustWorker) {
        $tokenBytes = [byte[]]::new(32)
        [System.Security.Cryptography.RandomNumberGenerator]::Fill($tokenBytes)
        $script:workerToken = [Convert]::ToHexString($tokenBytes)
        $script:workerId = [guid]::NewGuid().ToString().ToLowerInvariant()
        Set-TaskEnvironment "AGENTRIX_WORKER_AUTH_TOKEN" $script:workerToken
        Set-TaskEnvironment "AGENTRIX_WORKER_HEARTBEAT_SECS" "1"
        Set-TaskEnvironment "AGENTRIX_WORKER_LEASE_SECS" "6"
        Set-TaskEnvironment "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS" "1"
    } else {
        Set-TaskEnvironment "AGENTRIX_WORKER_HEARTBEAT_SECS" $null
        Set-TaskEnvironment "AGENTRIX_WORKER_LEASE_SECS" $null
        Set-TaskEnvironment "AGENTRIX_WORKER_EXPIRATION_SCAN_SECS" $null
    }
    $stdoutPath = Join-Path $tempDirectory "coordinator.stdout.log"
    $stderrPath = Join-Path $tempDirectory "coordinator.stderr.log"
    $script:coordinatorProcess = Start-Process -FilePath $binaryPath -PassThru `
        -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath

    $deadline = [DateTime]::UtcNow.AddSeconds(45)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($script:coordinatorProcess.HasExited) {
            throw "Coordinator exited before its readiness endpoint responded. Its private logs will be removed during cleanup."
        }
        if (Test-CoordinatorReady "$script:coordinatorUrl/health/ready") {
            return
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Coordinator did not become ready within 45 seconds. Its private logs will be removed during cleanup."
}

function Start-BrowserRustWorker {
    if (-not $WithRustWorker) { return }
    $binaryName = if ($env:OS -eq "Windows_NT") { "agentrix-worker.exe" } else { "agentrix-worker" }
    $binaryPath = Join-Path $repositoryRoot "target/debug/$binaryName"
    if (-not (Test-Path -LiteralPath $binaryPath -PathType Leaf)) {
        throw "Browser worker mode requires a built Rust worker at target/debug/$binaryName. Build it first with cargo build --locked -p agentrix-worker."
    }

    Set-TaskEnvironment "AGENTRIX_WORKER_ID" $workerId
    Set-TaskEnvironment "AGENTRIX_COORDINATOR_URL" $coordinatorUrl
    Set-TaskEnvironment "AGENTRIX_WORKER_EXECUTION_ENABLED" "true"
    Set-TaskEnvironment "AGENTRIX_WORKER_HANDLER_IDS" "json.identity"
    Set-TaskEnvironment "AGENTRIX_WORKER_MAX_CONCURRENCY" "1"
    $stdoutPath = Join-Path $tempDirectory "worker.stdout.log"
    $stderrPath = Join-Path $tempDirectory "worker.stderr.log"
    $script:workerProcess = Start-Process -FilePath $binaryPath -PassThru `
        -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath

    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($script:workerProcess.HasExited) {
            throw "Rust worker exited before registration. Its private logs will be removed during cleanup."
        }
        try {
            $headers = @{ Authorization = "Bearer $workerToken" }
            $page = Invoke-RestMethod -Method Get -Uri "$coordinatorUrl/v1/workers?limit=20&offset=0" `
                -Headers $headers -TimeoutSec 2 -Proxy $null
            $registered = @($page.items | Where-Object { $_.worker_id -eq $workerId -and $_.status -eq "ACTIVE" -and $_.available })
            if ($registered.Count -eq 1) {
                Write-Output "Rust worker registered and healthy: $workerId."
                return
            }
        } catch { }
        Start-Sleep -Milliseconds 250
    }
    throw "Rust worker did not register as ACTIVE within 30 seconds. Its private logs will be removed during cleanup."
}

function Stop-OwnedWorker {
    if ($null -eq $script:workerProcess) { return }
    try {
        if (-not $script:workerProcess.HasExited) {
            $script:workerProcess.Kill()
            $script:workerProcess.WaitForExit(5000) | Out-Null
        }
    }
    catch {
        Write-Warning "Could not stop the Rust worker child process started by this runner."
    }
    finally {
        $script:workerProcess.Dispose()
        $script:workerProcess = $null
    }
}

function Stop-OwnedCoordinator {
    if ($null -eq $script:coordinatorProcess) { return }
    try {
        if (-not $script:coordinatorProcess.HasExited) {
            $script:coordinatorProcess.Kill()
            $script:coordinatorProcess.WaitForExit(5000) | Out-Null
        }
    }
    catch {
        Write-Warning "Could not stop the coordinator child process started by this runner."
    }
    finally {
        $script:coordinatorProcess.Dispose()
        $script:coordinatorProcess = $null
    }
}

function Start-VerifiedContainer(
    [string]$Name,
    [string]$Image,
    [string]$PublishedPort,
    [string[]]$ExtraArguments
) {
    $arguments = @(
        "run", "--detach", "--name", $Name,
        "--label", "com.agentrix.m8-run=$runId",
        "--publish", $PublishedPort
    ) + $ExtraArguments + @($Image)
    $output = @(& docker @arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "Could not start task-owned container '$Name': $($output -join ' ')"
    }
    $containerId = ($output | Select-Object -Last 1).ToString().Trim()
    if ($containerId -notmatch '^[a-fA-F0-9]{12,64}$') {
        throw "Docker did not return a recognizable ID for task-owned container '$Name'."
    }
    return $containerId
}

function Assert-LoopbackMapping([string]$Name, [string]$ContainerPort, [int]$ExpectedPort) {
    $mapping = @(& docker port $Name $ContainerPort 2>$null)
    if ($LASTEXITCODE -ne 0 -or $mapping.Count -ne 1 -or
        $mapping[0] -notmatch '^127\.0\.0\.1:(\d+)$' -or
        [int]$Matches[1] -ne $ExpectedPort) {
        throw "Container '$Name' is not published solely on the expected IPv4 loopback port."
    }
}

function Remove-VerifiedOwnedContainer(
    [string]$Name,
    [string]$KnownId,
    [bool]$RunAttempted
) {
    if (-not $RunAttempted) { return }
    $inspectTarget = if (-not [string]::IsNullOrWhiteSpace($KnownId)) { $KnownId } else { $Name }
    $details = @(& docker inspect --format '{{.Id}}|{{index .Config.Labels "com.agentrix.m8-run"}}|{{.Name}}' $inspectTarget 2>$null)
    if ($LASTEXITCODE -ne 0 -or $details.Count -ne 1) { return }
    $parts = $details[0].ToString().Split('|', 3)
    if ($parts.Count -ne 3 -or $parts[1] -ne $runId -or $parts[2].TrimStart('/') -ne $Name) {
        Write-Warning "Leaving '$Name' untouched because its ownership could not be verified."
        return
    }
    $null = & docker rm --force $parts[0] 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "Could not remove task-owned container '$Name'."
    }
}

try {
    if ($WithRustWorker -and -not $KeepServicesForBrowser) {
        throw "-WithRustWorker requires -KeepServicesForBrowser."
    }
    if ($OnlyExecutionIntegration -and
        ($WithRedis -or $RunPythonVectorIntegrationTests -or $KeepServicesForBrowser -or $OnlyPythonVectorIntegration -or $WithRustWorker)) {
        throw "-OnlyExecutionIntegration cannot be combined with Redis, vector, or browser-hold options."
    }
    if ($OnlyPythonVectorIntegration -and
        ($WithRedis -or $RunPythonVectorIntegrationTests -or $KeepServicesForBrowser -or $OnlyExecutionIntegration -or $WithRustWorker)) {
        throw "-OnlyPythonVectorIntegration cannot be combined with Redis, vector, execution, or browser-hold options."
    }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker is required for M8 local acceptance."
    }
    if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
        throw "Cargo is required for M8 local acceptance."
    }
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv is required for Python-to-Rust process acceptance."
    }

    Select-VerifiedLocalDockerContext
    $postgresImages = @("pgvector/pgvector:pg18-trixie", "pgvector/pgvector:pg16")
    foreach ($candidateImage in $postgresImages) {
        $null = & docker image inspect $candidateImage 2>$null
        if ($LASTEXITCODE -eq 0) {
            $postgresImage = $candidateImage
            break
        }
    }
    if ($null -eq $postgresImage) {
        throw "Neither preferred pgvector/pgvector:pg18-trixie nor fallback pgvector/pgvector:pg16 is present locally. This runner does not pull images."
    }
    foreach ($image in @($postgresImage) + $(if ($WithRedis) { @($redisImage) } else { @() })) {
        $null = & docker image inspect $image 2>$null
        if ($LASTEXITCODE -ne 0) {
            throw "Required local image is unavailable: $image. This runner does not pull images."
        }
    }

    New-Item -ItemType Directory -Path $tempDirectory | Out-Null
    $passwordBytes = [byte[]]::new(32)
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($passwordBytes)
    $password = [Convert]::ToHexString($passwordBytes)
    $environmentContents = @(
        "POSTGRES_USER=agentrix_m8",
        "POSTGRES_PASSWORD=$password",
        "POSTGRES_DB=agentrix_test_m8"
    ) -join [Environment]::NewLine
    Set-Content -LiteralPath $postgresEnvFile -Encoding ascii -NoNewline -Value $environmentContents

    $postgresPort = Get-LoopbackPort
    $postgresRunAttempted = $true
    $postgresContainerId = Start-VerifiedContainer $postgresName $postgresImage `
        "127.0.0.1:${postgresPort}:5432" @("--env-file", $postgresEnvFile)
    Assert-LoopbackMapping $postgresName "5432/tcp" $postgresPort

    $databaseUrl = "postgresql://agentrix_m8:${password}@127.0.0.1:${postgresPort}/agentrix_test_m8"
    foreach ($variable in @(
        "AGENTRIX_DATABASE_URL",
        "AGENTRIX_TEST_DATABASE_URL",
        "AGENTRIX_DURABLE_TEST_DATABASE_URL",
        "AGENTRIX_PGVECTOR_TEST_DSN"
    )) {
        Set-TaskEnvironment $variable $databaseUrl
    }
    Set-TaskEnvironment "AGENTRIX_M8_PG_CONTAINER" $postgresName
    Set-TaskEnvironment "AGENTRIX_M8_ACCEPTANCE_REQUIRED" "1"
    if ($WithRedis) {
        $redisPort = Get-LoopbackPort
        $redisRunAttempted = $true
        $redisContainerId = Start-VerifiedContainer $redisName $redisImage `
            "127.0.0.1:${redisPort}:6379" @()
        Assert-LoopbackMapping $redisName "6379/tcp" $redisPort
        Set-TaskEnvironment "AGENTRIX_REDIS_URL" "redis://127.0.0.1:${redisPort}/"
        Set-TaskEnvironment "AGENTRIX_M8_REDIS_CONTAINER" $redisName
    } else {
        Set-TaskEnvironment "AGENTRIX_REDIS_URL" $null
        Set-TaskEnvironment "AGENTRIX_M8_REDIS_CONTAINER" $null
    }

    $postgresReady = $false
    $readinessDeadline = [DateTime]::UtcNow.AddSeconds(60)
    while ([DateTime]::UtcNow -lt $readinessDeadline -and -not $postgresReady) {
        $probe = @(& docker exec -e "PGPASSWORD=$password" $postgresContainerId `
            psql -U agentrix_m8 -d agentrix_test_m8 -v ON_ERROR_STOP=1 -tAc `
            "CREATE EXTENSION IF NOT EXISTS vector; SELECT extversion FROM pg_extension WHERE extname = 'vector';" 2>&1)
        if ($LASTEXITCODE -eq 0 -and ($probe -join "`n") -match '\d+\.\d+') {
            Write-Output "Disposable pgvector PostgreSQL ready on 127.0.0.1:$postgresPort (extension $($probe[-1].ToString().Trim()))."
            $postgresReady = $true
        } else {
            Start-Sleep -Milliseconds 300
        }
    }
    if (-not $postgresReady) {
        throw "Task-owned PostgreSQL did not pass pgvector readiness within 60 seconds."
    }
    if ($WithRedis) {
        $redisReady = $false
        $redisDeadline = [DateTime]::UtcNow.AddSeconds(30)
        while ([DateTime]::UtcNow -lt $redisDeadline -and -not $redisReady) {
            $probe = @(& docker exec $redisContainerId redis-cli ping 2>$null)
            $redisReady = $LASTEXITCODE -eq 0 -and $probe -contains "PONG"
            if (-not $redisReady) { Start-Sleep -Milliseconds 250 }
        }
        if (-not $redisReady) { throw "Task-owned Redis did not pass PING readiness within 30 seconds." }
        Write-Output "Optional task-owned Redis ready on 127.0.0.1:$redisPort."
    }

    if ($OnlyPythonVectorIntegration) {
        $dependencyProbe = @'
import importlib.util
modules = ("psycopg", "pgvector", "qdrant_client")
print("\n".join(name for name in modules if importlib.util.find_spec(name) is not None))
'@
        $availableOptional = @(& uv run --no-sync python -c $dependencyProbe 2>$null)
        if ($LASTEXITCODE -ne 0) {
            throw "Could not inspect installed optional vector clients without syncing or installing dependencies."
        }
        $vectorTests = @()
        if ($availableOptional -contains "psycopg" -and $availableOptional -contains "pgvector") {
            $vectorTests += @(
                "tests/test_vectordb_integrations.py::test_vector_adapter_rejects_unsafe_pgvector_identifiers",
                "tests/test_vectordb_integrations.py::test_pgvector_rejects_unknown_metric_and_unbounded_query_timeout",
                "tests/test_vectordb_integrations.py::test_pgvector_read_only_query_against_disposable_database"
            )
        } else {
            Write-Output "pgvector adapter tests skipped: psycopg and pgvector must already be installed."
        }
        if ($availableOptional -contains "qdrant_client") {
            $vectorTests += @(
                "tests/test_vectordb_integrations.py::test_qdrant_memory_collection_preserves_cosine_score_contract",
                "tests/test_vectordb_integrations.py::test_qdrant_euclidean_scores_remain_distances_not_similarities"
            )
        } else {
            Write-Output "Qdrant adapter tests skipped: qdrant_client must already be installed."
        }
        if ($vectorTests.Count -gt 0) {
            Push-Location $repositoryRoot
            try { Invoke-Checked "uv" (@("run", "--no-sync", "pytest", "-q") + $vectorTests + @("-ra")) }
            finally { Pop-Location }
        }
        Write-Output "Chroma-backed tests intentionally excluded from M8 optional vector acceptance."
    } elseif ($OnlyExecutionIntegration) {
        Push-Location $repositoryRoot
        try {
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "execution_integration", "worker_pool_executes_steps_and_process_restart_resumes_expired_work", "--", "--exact", "--test-threads=1")
        }
        finally {
            Pop-Location
        }
    } elseif ($KeepServicesForBrowser) {
        Start-BrowserCoordinator
        Start-BrowserRustWorker
        Write-Output "Coordinator browser endpoint: $coordinatorUrl"
        Write-Output "Vite UI URL to open after starting Vite separately: http://127.0.0.1:5173"
        Write-Output "Set AGENTRIX_CONSOLE_COORDINATOR_URL='$coordinatorUrl' in the Vite shell before running 'npm run dev' from web/."
        Write-Output "Studio API is not started by this mode; if needed, run 'uv run agentrix studio serve' separately (default URL http://127.0.0.1:8765)."
        if ($WithRustWorker) { Write-Output "Authenticated Rust worker is registered and will remain available until Ctrl+C." }
        Write-Output "Services remain available until Ctrl+C; this mode skips the acceptance test commands."
        while (-not $coordinatorProcess.HasExited) { Start-Sleep -Seconds 1 }
        throw "Coordinator exited while browser hold mode was active."
    } else {
        Push-Location $repositoryRoot
        try {
        Invoke-Checked "cargo" @("fmt", "--all", "--", "--check")
        Invoke-Checked "cargo" @("clippy", "--locked", "--workspace", "--all-targets", "--", "-D", "warnings")
        Invoke-Checked "cargo" @("test", "--locked", "--workspace")
        Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
        Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker")
        Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "worker_process_acceptance", "--features", "test-support", "--", "--ignored", "--test-threads=1")
        Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "postgres_integration", "--", "--test-threads=1")
        Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "execution_integration", "--", "--test-threads=1")
        # Cargo integration-test builds can replace the shared executable with the
        # non-test-support variant. Restore the fixture-capable binary immediately
        # before Python acceptance starts its real coordinator process.
        Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
        Invoke-Checked "uv" @("run", "--no-sync", "pytest", "-q", `
            "tests/test_durable_e2e.py::test_python_rust_postgres_durable_acceptance", `
            "tests/test_durable_e2e.py::test_independent_python_worker_executes_registered_handler", "-ra", "--tb=short")

        if ($WithRedis) {
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--features", "test-support", "--test", "redis_hint_security", "--", "--ignored", "--test-threads=1")
            Write-Output "Redis outage/restart acceptance uses the existing M6-owned runner: scripts/run_m62_acceptance.ps1 -Suite redis."
        }

        if ($RunPythonVectorIntegrationTests) {
            $dependencyProbe = @'
import importlib.util
modules = ("psycopg", "pgvector", "qdrant_client")
available = [name for name in modules if importlib.util.find_spec(name) is not None]
print("\n".join(available))
'@
            $availableOptional = @(& uv run --no-sync python -c $dependencyProbe 2>$null)
            if ($LASTEXITCODE -ne 0) {
                Write-Output "Python vector integration skipped: the existing uv environment could not be inspected without syncing or installing dependencies."
            } else {
                $vectorTests = @()
                if ($availableOptional -contains "psycopg" -and $availableOptional -contains "pgvector") {
                    $vectorTests += @(
                        "tests/test_vectordb_integrations.py::test_vector_adapter_rejects_unsafe_pgvector_identifiers",
                        "tests/test_vectordb_integrations.py::test_pgvector_rejects_unknown_metric_and_unbounded_query_timeout",
                        "tests/test_vectordb_integrations.py::test_pgvector_read_only_query_against_disposable_database"
                    )
                } else {
                    Write-Output "pgvector adapter tests skipped: psycopg and pgvector must already be installed."
                }
                if ($availableOptional -contains "qdrant_client") {
                    $vectorTests += @(
                        "tests/test_vectordb_integrations.py::test_qdrant_memory_collection_preserves_cosine_score_contract",
                        "tests/test_vectordb_integrations.py::test_qdrant_euclidean_scores_remain_distances_not_similarities"
                    )
                } else {
                    Write-Output "Qdrant adapter tests skipped: qdrant_client is not already installed."
                }
                if ($vectorTests.Count -gt 0) {
                    Invoke-Checked "uv" (@("run", "--no-sync", "pytest", "-q") + $vectorTests + @("-ra"))
                }
                Write-Output "Chroma-backed tests intentionally excluded from M8 optional vector acceptance."
            }
        } else {
            Write-Output "Python vector integration not requested; no optional packages were installed."
        }
        }
        finally {
            Pop-Location
        }
    }
}
catch {
    $failureMessage = $_.Exception.Message
    $stderrPath = Join-Path $tempDirectory "coordinator.stderr.log"
    if (-not [string]::IsNullOrWhiteSpace($stderrPath) -and
        (Test-Path -LiteralPath $stderrPath -PathType Leaf)) {
        $stderr = Get-Content -LiteralPath $stderrPath -Raw
        if (-not [string]::IsNullOrWhiteSpace($databaseUrl)) {
            $stderr = $stderr.Replace($databaseUrl, "[REDACTED_DATABASE_URL]")
        }
        if (-not [string]::IsNullOrWhiteSpace($stderr)) {
            $failureMessage = "$failureMessage Coordinator stderr: $stderr"
        }
    }
    Write-Error $failureMessage -ErrorAction Continue
    throw
}
finally {
    Stop-OwnedWorker
    Stop-OwnedCoordinator
    Restore-TaskEnvironment
    Remove-VerifiedOwnedContainer $redisName $redisContainerId $redisRunAttempted
    Remove-VerifiedOwnedContainer $postgresName $postgresContainerId $postgresRunAttempted
    if (Test-Path -LiteralPath $postgresEnvFile -PathType Leaf) {
        Remove-Item -LiteralPath $postgresEnvFile -Force
    }
    if (-not [string]::IsNullOrWhiteSpace($tempDirectory) -and
        (Test-Path -LiteralPath $tempDirectory -PathType Container)) {
        $resolvedTempDirectory = (Resolve-Path -LiteralPath $tempDirectory).Path
        $expectedTempRoot = [IO.Path]::GetFullPath((Join-Path $env:TEMP "agentrix-m8-$runId"))
        if ($resolvedTempDirectory -eq $expectedTempRoot -and
            $resolvedTempDirectory.StartsWith([IO.Path]::GetFullPath($env:TEMP), [StringComparison]::OrdinalIgnoreCase)) {
            Remove-Item -LiteralPath $resolvedTempDirectory -Recurse -Force
        } else {
            Write-Warning "Leaving temporary M8 files because their resolved path did not match this run's unique temp directory."
        }
    }
}
