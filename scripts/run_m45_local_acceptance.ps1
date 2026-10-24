param(
    [ValidateRange(3, 10000)]
    [int]$Samples = 30,
    [ValidateRange(1, 1000)]
    [int]$Warmups = 3,
    [ValidateRange(1, 64)]
    [int]$Concurrency = 2
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $repoRoot

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Executable,
        [Parameter(Mandatory = $true)][string[]]$CommandArguments
    )

    & $Executable @CommandArguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Executable $($CommandArguments -join ' ') failed with exit code $LASTEXITCODE"
    }
}

$databaseUrl = $env:AGENTRIX_DURABLE_TEST_DATABASE_URL
if ([string]::IsNullOrWhiteSpace($databaseUrl)) {
    throw "Set AGENTRIX_DURABLE_TEST_DATABASE_URL to an isolated loopback agentrix_test[_suffix] PostgreSQL database."
}

try {
    $databaseUri = [System.Uri]$databaseUrl
    $databaseName = [System.Uri]::UnescapeDataString($databaseUri.AbsolutePath.TrimStart('/'))
}
catch {
    throw "AGENTRIX_DURABLE_TEST_DATABASE_URL must be a valid PostgreSQL URL."
}

if ($databaseUri.Scheme -notin @("postgres", "postgresql") -or
    $databaseUri.Host -notin @("127.0.0.1", "localhost", "::1") -or
    $databaseName -notmatch '^agentrix_test(_[A-Za-z0-9-]+)?$') {
    throw "The acceptance runner only permits a loopback database named agentrix_test[_suffix]."
}

$env:AGENTRIX_TEST_DATABASE_URL = $databaseUrl
$env:AGENTRIX_M45_ACCEPTANCE_REQUIRED = "1"

Invoke-Checked "uv" @("sync", "--locked", "--all-packages", "--all-extras")
Invoke-Checked "cargo" @("fmt", "--all", "--", "--check")
Invoke-Checked "cargo" @("clippy", "--locked", "--workspace", "--all-targets", "--", "-D", "warnings")
Invoke-Checked "cargo" @("test", "--locked", "--workspace")
Invoke-Checked "cargo" @("build", "--locked", "--workspace")
Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support")

$previousTargetDir = $env:CARGO_TARGET_DIR
try {
    $env:CARGO_TARGET_DIR = Join-Path $repoRoot "target\observability-otel"
    Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-coordinator", "--features", "test-support,otel")
    Invoke-Checked "cargo" @("build", "--locked", "-p", "agentrix-worker", "--features", "otel")
    Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--features", "otel", "logging::tests::otlp_batch_resources_are_bounded", "--", "--exact")
    Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-worker", "--features", "otel", "otlp_batch_resources_are_bounded")
}
finally {
    if ($null -eq $previousTargetDir) {
        Remove-Item Env:CARGO_TARGET_DIR -ErrorAction SilentlyContinue
    }
    else {
        $env:CARGO_TARGET_DIR = $previousTargetDir
    }
}

Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "worker_process_acceptance", "--features", "test-support", "--", "--ignored", "--test-threads=1")
Invoke-Checked "cargo" @("test", "--locked", "-p", "agentrix-coordinator", "--test", "remote_execution_integration", "--features", "test-support", "diagnostic_retention_deletes_only_expired_spans", "--", "--exact", "--test-threads=1")

Invoke-Checked "uv" @("run", "ruff", "check", ".")
Invoke-Checked "uv" @("run", "ruff", "format", "--check", ".")
Invoke-Checked "uv" @("run", "mypy", "packages/python-sdk/src")
Invoke-Checked "uv" @("run", "agentrix", "--help")
Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py::test_python_rust_postgres_durable_acceptance", "-q")
Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py", "-q")
Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py::test_m45_combined_multi_worker_acceptance", "-q")
Invoke-Checked "uv" @("run", "pytest", "tests/test_durable_e2e.py::test_m45_otlp_failure_isolation", "-q")
Invoke-Checked "uv" @("run", "python", "benchmarks/observability/run_baseline.py", "--samples", "$Samples", "--warmups", "$Warmups", "--concurrency", "$Concurrency", "--output", "target/observability-baseline.json")
Invoke-Checked "uv" @("run", "pytest")
Invoke-Checked "git" @("diff", "--check")

uv audit --locked
$auditExitCode = $LASTEXITCODE
if ($auditExitCode -notin @(0, 1)) {
    throw "uv audit --locked failed unexpectedly with exit code $auditExitCode"
}
if ($auditExitCode -eq 1) {
    Write-Host "uv audit --locked reported advisories (exit 1); this runner does not accept or suppress them."
}
