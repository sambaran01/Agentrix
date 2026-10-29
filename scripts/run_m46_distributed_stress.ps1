[CmdletBinding()]
param(
    [ValidateRange(1, 100000)]
    [int]$Workflows = 100,
    [ValidateRange(1, 1000)]
    [int]$Concurrency = 10,
    [ValidateRange(0, 100)]
    [int]$WarmupsPerWorkload = 1,
    [ValidateRange(0, 900)]
    [int]$DurationSeconds = 0,
    [ValidateRange(0, 1000000)]
    [int]$MaxWorkflows = 0,
    [int]$RustWorkers = 2,
    [int]$PythonWorkers = 2,
    [int]$WorkerConcurrency = 1,
    [ValidateRange(1, 100)]
    [int]$LivenessRuns = 1,
    [ValidateRange(0, 1000)]
    [int]$RestartCoordinatorAfter = 0,
    [ValidateRange(0, 1000)]
    [int]$CrashPythonWorkerAfter = 0,
    [ValidateRange(0, 100000)]
    [int]$RedisOutageAfter = 0,
    [ValidateRange(0, 1000)]
    [int]$LivenessProxyDelayMilliseconds = 0,
    [switch]$LivenessBelowNormalPriority,
    [string]$Output = "target/distributed/m46-stress.json",
    [switch]$Otlp,
    [switch]$RunObservabilityBenchmark,
    [switch]$RunCombinedAcceptance,
    [switch]$RunScalingProfile,
    [switch]$RunCapacityProfile,
    [switch]$RunRustWorkerProcessAcceptance,
    [switch]$RunPostgresRestartTest,
    [switch]$RunM461DatabaseAcceptance,
    [switch]$RunM62RedisAcceptance,
    [switch]$RunM62EffectAcceptance,
    [switch]$RunM7ApprovalEffectAcceptance,
    [switch]$RequireRedis,
    [switch]$RunM51ConsoleApiTests,
    [switch]$RunFullAcceptance,
    [switch]$SkipStress
)

$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$image = "pgvector/pgvector:pg18-trixie"
$runId = [guid]::NewGuid().ToString("N").Substring(0, 12)
$containerName = "agentrix-m46-$runId"
$tempDirectory = Join-Path $env:TEMP "agentrix-m46-$runId"
$credentialFile = Join-Path $tempDirectory "postgres.env"
$containerStarted = $false
$previousEnvironment = @{}

function Set-TaskEnvironment([string]$Name, [string]$Value) {
    if (-not $script:previousEnvironment.ContainsKey($Name)) {
        $script:previousEnvironment[$Name] = [Environment]::GetEnvironmentVariable(
            $Name,
            "Process"
        )
    }
    [Environment]::SetEnvironmentVariable($Name, $Value, "Process")
}

function Restore-TaskEnvironment {
    foreach ($name in $script:previousEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable(
            $name,
            $script:previousEnvironment[$name],
            "Process"
        )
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
    $context = if ($contextOutput.Count -gt 0) { [string]$contextOutput[0] } else { "" }
    $context = $context.Trim()
    if ($contextExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($context)) {
        throw "Could not determine the selected Docker context."
    }
    $endpointOutput = @(& docker context inspect --format '{{.Endpoints.docker.Host}}' $context 2>$null)
    $endpointExitCode = $LASTEXITCODE
    $endpoint = if ($endpointOutput.Count -gt 0) { [string]$endpointOutput[0] } else { "" }
    $endpoint = $endpoint.Trim()
    if ($endpointExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($endpoint)) {
        throw "Could not inspect the selected Docker context endpoint."
    }
    $localEndpoint = $endpoint -match '^npipe:////\./pipe/docker(DesktopLinuxEngine|_engine)$' -or
        $endpoint -match '^unix:///var/run/docker\.sock$' -or
        $endpoint -match '^tcp://(127\.0\.0\.1|localhost|\[::1\]):\d+$'
    if (-not $localEndpoint) {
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
    return $context
}

try {
    if ($RustWorkers -lt 2 -or $PythonWorkers -lt 2) {
        throw "M4.6 acceptance requires at least two Rust and two Python workers."
    }
    if ($DurationSeconds -ne 0 -and $DurationSeconds -lt 600) {
        throw "Sustained profiles must run for at least 600 seconds."
    }
    if ($MaxWorkflows -ne 0 -and $DurationSeconds -eq 0) {
        throw "-MaxWorkflows requires -DurationSeconds."
    }
    if (($LivenessProxyDelayMilliseconds -gt 0 -or $LivenessBelowNormalPriority) -and -not $RunCombinedAcceptance) {
        throw "Liveness delay and priority perturbation require -RunCombinedAcceptance."
    }
    if (($RestartCoordinatorAfter -gt 0 -or $CrashPythonWorkerAfter -gt 0) -and $SkipStress) {
        throw "M6 stress fault thresholds cannot be used with -SkipStress."
    }
    if ($RedisOutageAfter -gt 0 -and ($SkipStress -or $RedisOutageAfter -ge $Workflows)) {
        throw "-RedisOutageAfter requires stress execution and a threshold below -Workflows."
    }
    if (($RequireRedis -or $RunM62RedisAcceptance -or $RedisOutageAfter -gt 0) -and [string]::IsNullOrWhiteSpace($env:AGENTRIX_REDIS_URL)) {
        throw "AGENTRIX_REDIS_URL is required for the requested M6 Redis acceptance."
    }
    if ($RunM62RedisAcceptance -and [string]::IsNullOrWhiteSpace($env:AGENTRIX_M62_REDIS_CONTAINER)) {
        throw "AGENTRIX_M62_REDIS_CONTAINER must identify the wrapper-owned disposable Redis container."
    }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker is required for the disposable PostgreSQL acceptance database."
    }
    $null = Select-VerifiedLocalDockerContext
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv is required to run the repository Python environment."
    }
    $null = docker image inspect $image 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "Required local pgvector image is unavailable: $image"
    }

    $portReservation = [System.Net.Sockets.TcpListener]::new(
        [System.Net.IPAddress]::Loopback,
        0
    )
    $portReservation.Start()
    $publishedPort = $portReservation.LocalEndpoint.Port
    $portReservation.Stop()

    New-Item -ItemType Directory -Path $tempDirectory | Out-Null
    $secretBytes = [byte[]]::new(24)
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($secretBytes)
    $password = [Convert]::ToHexString($secretBytes)
    $environmentFileContents = @(
        "POSTGRES_USER=agentrix",
        "POSTGRES_PASSWORD=$password",
        "POSTGRES_DB=agentrix_test_m46"
    ) -join [Environment]::NewLine
    Set-Content -LiteralPath $credentialFile -NoNewline -Value $environmentFileContents

    $null = docker run --detach --name $containerName `
        --env-file $credentialFile `
        --publish "127.0.0.1:${publishedPort}:5432" $image
    if ($LASTEXITCODE -ne 0) {
        throw "Disposable PostgreSQL container failed to start."
    }
    $containerStarted = $true

    $startupDeadline = [DateTime]::UtcNow.AddSeconds(60)
    $portPublished = $false
    while ([DateTime]::UtcNow -lt $startupDeadline -and -not $portPublished) {
        $mapping = @(docker port $containerName "5432/tcp" 2>$null)
        if ($LASTEXITCODE -eq 0 -and $mapping.Count -gt 0) {
            $portPublished = [int](($mapping[0] -split ":")[-1]) -eq $publishedPort
        } else {
            $containerStatus = docker inspect --format '{{.State.Status}}' $containerName 2>$null
            if ($containerStatus -eq "exited") {
                break
            }
            Start-Sleep -Milliseconds 200
        }
    }
    if (-not $portPublished) {
        $state = docker inspect --format '{{.State.Status}} exit={{.State.ExitCode}} error={{json .State.Error}} oom={{.State.OOMKilled}} path={{.Path}} args={{json .Args}} ports={{json .NetworkSettings.Ports}}' $containerName 2>$null
        $logs = docker logs --tail 30 $containerName 2>$null
        $safeLogs = ($logs -join "`n").Replace($password, "[REDACTED]")
        throw "Disposable PostgreSQL did not publish loopback port within 60 seconds. State: $state. Container log: $safeLogs"
    }

    $databaseUrl = "postgresql://agentrix:$password@127.0.0.1:$publishedPort/agentrix_test_m46"
    Set-TaskEnvironment "AGENTRIX_TEST_DATABASE_URL" $databaseUrl
    Set-TaskEnvironment "AGENTRIX_DURABLE_TEST_DATABASE_URL" $databaseUrl
    Set-TaskEnvironment "AGENTRIX_PGVECTOR_TEST_DSN" $databaseUrl
    Set-TaskEnvironment "AGENTRIX_M46_PG_CONTAINER" $containerName
    Set-TaskEnvironment "AGENTRIX_M46_ACCEPTANCE_REQUIRED" "1"
    Set-TaskEnvironment "AGENTRIX_M46_TEST_PROXY_DELAY_MS" "$LivenessProxyDelayMilliseconds"
    $livenessPriorityClass = if ($LivenessBelowNormalPriority) { "below_normal" } else { "normal" }
    Set-TaskEnvironment "AGENTRIX_M46_TEST_PRIORITY_CLASS" $livenessPriorityClass

    $databaseReady = $false
    $lastReadinessFailure = ""
    $readinessDeadline = [DateTime]::UtcNow.AddSeconds(60)
    while ([DateTime]::UtcNow -lt $readinessDeadline -and -not $databaseReady) {
        $readinessProbe = @'
import os
import psycopg

with psycopg.connect(os.environ["AGENTRIX_DURABLE_TEST_DATABASE_URL"], connect_timeout=2) as connection:
    connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
    print(connection.execute("SELECT version()").fetchone()[0].split()[1])
    print(connection.execute("SELECT extversion FROM pg_extension WHERE extname = %s", ("vector",)).fetchone()[0])
'@
        $probeOutput = @(& uv run python -c $readinessProbe 2>&1)
        $probeExitCode = $LASTEXITCODE
        if ($probeExitCode -ne 0) {
            $lastReadinessFailure = ($probeOutput -join "`n").Replace($password, "[REDACTED]")
        } else {
            $probeOutput | Write-Output
        }
        $databaseReady = ($probeExitCode -eq 0)
        if (-not $databaseReady) {
            Start-Sleep -Milliseconds 250
        }
    }
    if (-not $databaseReady) {
        $logs = docker logs --tail 30 $containerName 2>$null
        $safeLogs = ($logs -join "`n").Replace($password, "[REDACTED]")
        throw "Disposable PostgreSQL with pgvector did not become ready within 60 seconds. Probe: $lastReadinessFailure. Container log: $safeLogs"
    }

    Push-Location $repositoryRoot
    try {
        if ($RunFullAcceptance) {
            Invoke-Checked "uv" @("sync", "--locked", "--all-packages", "--all-extras")
            Invoke-Checked "cargo" @("fmt", "--all", "--", "--check")
            Invoke-Checked "cargo" @("clippy", "--locked", "--workspace", "--all-targets", "--", "-D", "warnings")
            Invoke-Checked "cargo" @("test", "--locked", "--workspace")
            Invoke-Checked "cargo" @("build", "--locked", "--workspace", "--release")
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")

            $previousTargetDir = $env:CARGO_TARGET_DIR
            try {
                $env:CARGO_TARGET_DIR = Join-Path $repositoryRoot "target\observability-otel"
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support,otel")
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker", "--features", "otel")
                Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--features", "otel", "logging::tests::otlp_batch_resources_are_bounded", "--", "--exact")
                Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-worker", "--features", "otel", "otlp_batch_resources_are_bounded")
            } finally {
                if ($null -eq $previousTargetDir) {
                    Remove-Item Env:CARGO_TARGET_DIR -ErrorAction SilentlyContinue
                } else {
                    $env:CARGO_TARGET_DIR = $previousTargetDir
                }
            }

            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "worker_process_acceptance", "--features", "test-support", "--", "--ignored", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "remote_execution_integration", "diagnostic_retention_deletes_only_expired_spans", "--", "--exact", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "worker_http", "--", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "remote_execution_integration", "--", "--test-threads=1")

            # Default-feature cargo test invocations above may replace the top-level
            # coordinator executable. Restore test-only handlers before Python E2E.
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
            Invoke-Checked "uv" @("run", "ruff", "check", ".")
            Invoke-Checked "uv" @("run", "ruff", "format", "--check", ".")
            Invoke-Checked "uv" @("run", "mypy", "packages/python-sdk/src")
            Invoke-Checked "uv" @("run", "agentrix", "--help")
            Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py::test_python_rust_postgres_durable_acceptance", "-q")
            Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py::test_m45_combined_multi_worker_acceptance", "-q")
            Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py::test_m45_otlp_failure_isolation", "-q")
            Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py::test_disposable_postgres_restart_recovers_active_python_workflow", "-q")
            Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py", "-q")
            Invoke-Checked "uv" @("run", "python", "benchmarks/observability/run_baseline.py", "--samples", "30", "--warmups", "3", "--concurrency", "2", "--output", "target/observability-baseline.json")
            Invoke-Checked "uv" @("run", "pytest")
            Invoke-Checked "git" @("diff", "--check")
        }
        if ($RunCombinedAcceptance) {
            $previousTargetDir = $env:CARGO_TARGET_DIR
            try {
                $env:CARGO_TARGET_DIR = Join-Path $repositoryRoot "target\observability-otel"
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support,otel")
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker", "--features", "otel")
            } finally {
                if ($null -eq $previousTargetDir) {
                    Remove-Item Env:CARGO_TARGET_DIR -ErrorAction SilentlyContinue
                } else {
                    $env:CARGO_TARGET_DIR = $previousTargetDir
                }
            }
            for ($run = 1; $run -le $LivenessRuns; $run++) {
                Write-Output "Combined-process liveness run $run/$LivenessRuns (priority=$livenessPriorityClass, proxied task delay=${LivenessProxyDelayMilliseconds}ms; fixed scenario order; OS-generated identities)."
                $livenessDirectory = Join-Path $repositoryRoot "target\distributed\m46-liveness"
                New-Item -ItemType Directory -Path $livenessDirectory -Force | Out-Null
                $livenessLog = Join-Path $livenessDirectory "run-$run-$runId.log"
                $livenessOutput = @(& uv run pytest tests/test_durable_e2e.py::test_m45_combined_multi_worker_acceptance -s -q -ra --tb=short 2>&1)
                $livenessExitCode = $LASTEXITCODE
                $safeLivenessOutput = ($livenessOutput -join [Environment]::NewLine).Replace($password, "[REDACTED]")
                Set-Content -LiteralPath $livenessLog -NoNewline -Value ($safeLivenessOutput + [Environment]::NewLine)
                $livenessOutput | Write-Output
                Write-Output "Liveness run log: $livenessLog"
                if ($livenessExitCode -ne 0) {
                    throw "Combined-process liveness run $run failed with exit code $livenessExitCode."
                }
            }
        }
        if ($RunScalingProfile) {
            foreach ($profileConcurrency in @(10, 50, 100)) {
                $profileOutput = "target/distributed/m46-profile-concurrency-$profileConcurrency.json"
                Invoke-Checked "uv" @(
                    "run", "python", "benchmarks/distributed/run_stress.py",
                    "--workflows", "300",
                    "--warmups-per-workload", "3",
                    "--concurrency", "$profileConcurrency",
                    "--rust-workers", "2",
                    "--python-workers", "2",
                    "--worker-concurrency", "1",
                    "--output", $profileOutput
                )
                $profileReport = Get-Content -LiteralPath (Join-Path $repositoryRoot $profileOutput) -Raw | ConvertFrom-Json
                if ($profileReport.status -ne "passed") {
                    throw "Matched scaling profile did not pass at concurrency $profileConcurrency."
                }
                Write-Output "Scaling profile $profileConcurrency`: $($profileReport.profile.measured_workflows) measured workflows; $([math]::Round($profileReport.metrics.completed_workflows_per_second, 4)) completed workflows/s; output $profileOutput."
            }
        }
        if ($RunCapacityProfile) {
            foreach ($pythonWorkerCount in @(3, 4)) {
                $profileOutput = "target/distributed/m46-profile-python-workers-$pythonWorkerCount.json"
                Invoke-Checked "uv" @(
                    "run", "python", "benchmarks/distributed/run_stress.py",
                    "--workflows", "300",
                    "--warmups-per-workload", "3",
                    "--concurrency", "50",
                    "--rust-workers", "2",
                    "--python-workers", "$pythonWorkerCount",
                    "--worker-concurrency", "1",
                    "--output", $profileOutput
                )
                $profileReport = Get-Content -LiteralPath (Join-Path $repositoryRoot $profileOutput) -Raw | ConvertFrom-Json
                if ($profileReport.status -ne "passed") {
                    throw "Python worker scaling profile did not pass at $pythonWorkerCount processes."
                }
                Write-Output "Python worker profile $pythonWorkerCount`: 300 measured workflows; $([math]::Round($profileReport.metrics.completed_workflows_per_second, 4)) completed workflows/s; output $profileOutput."
            }
            foreach ($workerConcurrency in @(2, 4)) {
                $profileOutput = "target/distributed/m46-profile-worker-concurrency-$workerConcurrency.json"
                Invoke-Checked "uv" @(
                    "run", "python", "benchmarks/distributed/run_stress.py",
                    "--workflows", "300",
                    "--warmups-per-workload", "3",
                    "--concurrency", "50",
                    "--rust-workers", "2",
                    "--python-workers", "2",
                    "--worker-concurrency", "$workerConcurrency",
                    "--output", $profileOutput
                )
                $profileReport = Get-Content -LiteralPath (Join-Path $repositoryRoot $profileOutput) -Raw | ConvertFrom-Json
                if ($profileReport.status -ne "passed") {
                    throw "Worker task-concurrency profile did not pass at concurrency $workerConcurrency."
                }
                Write-Output "Per-worker task-concurrency profile $workerConcurrency`: 300 measured workflows; $([math]::Round($profileReport.metrics.completed_workflows_per_second, 4)) completed workflows/s; output $profileOutput."
            }
        }
        if ($RunObservabilityBenchmark) {
            $previousTargetDir = $env:CARGO_TARGET_DIR
            try {
                $env:CARGO_TARGET_DIR = Join-Path $repositoryRoot "target\observability-otel"
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support,otel")
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker", "--features", "otel")
            } finally {
                if ($null -eq $previousTargetDir) {
                    Remove-Item Env:CARGO_TARGET_DIR -ErrorAction SilentlyContinue
                } else {
                    $env:CARGO_TARGET_DIR = $previousTargetDir
                }
            }
            Invoke-Checked "uv" @("run", "python", "benchmarks/observability/run_baseline.py", "--samples", "30", "--warmups", "3", "--concurrency", "2", "--output", "target/observability-baseline.json")
        }
        if (-not $SkipStress) {
            $arguments = @(
                "python",
                "benchmarks/distributed/run_stress.py",
                "--warmups-per-workload", $WarmupsPerWorkload,
                "--concurrency", $Concurrency,
                "--rust-workers", $RustWorkers,
                "--python-workers", $PythonWorkers,
                "--worker-concurrency", $WorkerConcurrency,
                "--output", $Output
            )
            if ($DurationSeconds -gt 0) {
                $arguments += @("--duration-seconds", $DurationSeconds)
                if ($MaxWorkflows -gt 0) {
                    $arguments += @("--max-workflows", $MaxWorkflows)
                }
            } else {
                $arguments += @("--workflows", $Workflows)
            }
            if ($Otlp) {
                $arguments += "--otlp"
            }
            if ($RequireRedis) {
                $arguments += "--require-redis"
            }
            if ($RestartCoordinatorAfter -gt 0) {
                $arguments += @("--restart-coordinator-after", "$RestartCoordinatorAfter")
            }
            if ($CrashPythonWorkerAfter -gt 0) {
                $arguments += @("--crash-python-worker-after", "$CrashPythonWorkerAfter")
            }
            if ($RedisOutageAfter -gt 0) {
                $arguments += @("--redis-outage-after", "$RedisOutageAfter")
            }
            uv run @arguments
            if ($LASTEXITCODE -ne 0) {
                throw "M4.6 distributed stress harness exited with $LASTEXITCODE."
            }
            $reportPath = Join-Path $repositoryRoot $Output
            $report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json
            if ($report.status -ne "passed") {
                throw "M4.6 distributed stress report did not pass."
            }
            Write-Output "M4.6 stress passed: $($report.profile.measured_workflows) workflows; $($report.topology.rust_worker_processes) Rust and $($report.topology.python_worker_processes) Python worker processes; $($report.environment.postgresql); pgvector $($report.environment.pgvector_version)."
        }
        if ($RunPostgresRestartTest) {
            uv run pytest -q tests/test_durable_e2e.py::test_disposable_postgres_restart_recovers_active_python_workflow -ra --tb=short
            if ($LASTEXITCODE -ne 0) {
                throw "PostgreSQL restart/recovery process test exited with $LASTEXITCODE."
            }
        }
        if ($RunRustWorkerProcessAcceptance) {
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "worker_process_acceptance", "--features", "test-support", "--", "--ignored", "--test-threads=1")
        }
        if ($RunM461DatabaseAcceptance) {
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "postgres_resilience", "--features", "test-support", "--", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "fault_injection_process", "--features", "test-support", "--", "--ignored", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "worker_process_acceptance", "--features", "test-support", "--", "--ignored", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "remote_execution_integration", "diagnostic_retention_deletes_only_expired_spans", "--", "--exact", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "worker_http", "--", "--test-threads=1")
            # Default-feature cargo test targets can replace the coordinator executable.
            # Restore the test-only handler binary before the durable local E2E case.
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
            Invoke-Checked "uv" @("run", "pytest", "-q", "tests/test_m46_security_regression.py", "-ra", "--tb=short")
            $previousTargetDir = $env:CARGO_TARGET_DIR
            try {
                $env:CARGO_TARGET_DIR = Join-Path $repositoryRoot "target\observability-otel"
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support,otel")
                Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker", "--features", "otel")
            } finally {
                if ($null -eq $previousTargetDir) {
                    Remove-Item Env:CARGO_TARGET_DIR -ErrorAction SilentlyContinue
                } else {
                    $env:CARGO_TARGET_DIR = $previousTargetDir
                }
            }
            Invoke-Checked "uv" @("run", "pytest", "-q", "tests/test_durable_e2e.py::test_python_rust_postgres_durable_acceptance", "tests/test_durable_e2e.py::test_m45_combined_multi_worker_acceptance", "tests/test_durable_e2e.py::test_m45_otlp_failure_isolation", "tests/test_durable_e2e.py::test_disposable_postgres_restart_recovers_active_python_workflow", "-ra", "--tb=short")
        }
        if ($RunM51ConsoleApiTests) {
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "console_api", "--", "--test-threads=1")
        }
        if ($RunM62RedisAcceptance) {
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "redis_hint_security", "--features", "test-support", "--", "--ignored", "--test-threads=1")
            Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "redis_lifecycle_acceptance", "--features", "test-support", "--", "--ignored", "--test-threads=1")
        }
        if ($RunM62EffectAcceptance) {
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
            Invoke-Checked "uv" @("run", "python", "benchmarks/distributed/run_effect_cohort.py", "--workflows", "10", "--warmups", "1", "--concurrency", "2", "--delay-after-commit-ms", "5000", "--restart-after-commits", "1", "--output", "target/distributed/m6-effect-cohort.json")
        }
        if ($RunM7ApprovalEffectAcceptance) {
            Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")
            Invoke-Checked "uv" @("run", "python", "benchmarks/distributed/run_effect_cohort.py", "--m7-protected", "--workflows", "10", "--warmups", "1", "--concurrency", "2", "--delay-after-commit-ms", "5000", "--restart-after-commits", "1", "--output", "target/distributed/m7-approval-effect-cohort.json")
        }
    } finally {
        Pop-Location
    }
} finally {
    Restore-TaskEnvironment
    if ($containerStarted) {
        docker rm --force --volumes $containerName 2>$null | Out-Null
    }
    if (Test-Path -LiteralPath $credentialFile -PathType Leaf) {
        Remove-Item -LiteralPath $credentialFile -Force
    }
    if (Test-Path -LiteralPath $tempDirectory -PathType Container) {
        Remove-Item -LiteralPath $tempDirectory -Force
    }
}
