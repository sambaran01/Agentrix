[CmdletBinding()]
param(
    [ValidateSet("full", "redis", "effect", "stress", "polling")]
    [string]$Suite = "stress",
    [ValidateRange(1, 100000)]
    [int]$Workflows = 1000,
    [ValidateRange(1, 1000)]
    [int]$Concurrency = 50,
    [string]$Output = "target/distributed/m62-stress.json",
    [ValidateRange(0, 1000)]
    [int]$RestartCoordinatorAfter = 0,
    [ValidateRange(0, 1000)]
    [int]$CrashPythonWorkerAfter = 0,
    [ValidateRange(0, 100000)]
    [int]$RedisOutageAfter = 0
)

$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$runnerPath = Join-Path $PSScriptRoot "run_m46_distributed_stress.ps1"
$runId = [guid]::NewGuid().ToString("N")
$containerName = "agentrix-m62-redis-$runId"
$containerId = $null
$dockerRunAttempted = $false
$dockerAvailable = $false
$redisImage = "redis:7-alpine"
$redisEnabled = $Suite -ne "polling"
$previousRedisUrl = [Environment]::GetEnvironmentVariable("AGENTRIX_REDIS_URL", "Process")
$previousRedisContainer = [Environment]::GetEnvironmentVariable("AGENTRIX_M62_REDIS_CONTAINER", "Process")
$previousUvCache = [Environment]::GetEnvironmentVariable("UV_CACHE_DIR", "Process")
$previousDockerHost = [Environment]::GetEnvironmentVariable("DOCKER_HOST", "Process")
$previousDockerContext = [Environment]::GetEnvironmentVariable("DOCKER_CONTEXT", "Process")
$environmentChanged = $false

function Get-VerifiedLocalDockerContext {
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
    [Environment]::SetEnvironmentVariable("DOCKER_HOST", $null, "Process")
    [Environment]::SetEnvironmentVariable("DOCKER_CONTEXT", $context, "Process")
    return $context
}

function Read-RespLine([System.IO.BinaryReader]$Reader) {
    $bytes = [System.Collections.Generic.List[byte]]::new()
    while ($true) {
        $value = $Reader.ReadByte()
        if ($value -eq 13) {
            if ($Reader.ReadByte() -ne 10) {
                throw "Redis returned an invalid RESP line terminator."
            }
            return [System.Text.Encoding]::UTF8.GetString($bytes.ToArray())
        }
        $bytes.Add($value)
        if ($bytes.Count -gt 4096) {
            throw "Redis returned an oversized RESP line."
        }
    }
}

function Read-RespValue([System.IO.BinaryReader]$Reader, [int]$Depth = 0) {
    if ($Depth -gt 8) {
        throw "Redis returned an excessively nested RESP response."
    }
    $prefix = [char]$Reader.ReadByte()
    switch ($prefix) {
        "+" { return [pscustomobject]@{ Type = "simple"; Value = (Read-RespLine $Reader) } }
        "-" { return [pscustomobject]@{ Type = "error"; Value = (Read-RespLine $Reader) } }
        ":" { return [pscustomobject]@{ Type = "integer"; Value = [long](Read-RespLine $Reader) } }
        "$" {
            $length = [int](Read-RespLine $Reader)
            if ($length -eq -1) {
                return [pscustomobject]@{ Type = "bulk"; Value = $null }
            }
            if ($length -lt 0 -or $length -gt 65536) {
                throw "Redis returned an invalid or oversized bulk response."
            }
            $bytes = $Reader.ReadBytes($length)
            if ($bytes.Length -ne $length -or $Reader.ReadByte() -ne 13 -or $Reader.ReadByte() -ne 10) {
                throw "Redis returned a truncated RESP bulk response."
            }
            return [pscustomobject]@{ Type = "bulk"; Value = [System.Text.Encoding]::UTF8.GetString($bytes) }
        }
        "*" {
            $count = [int](Read-RespLine $Reader)
            if ($count -eq -1) {
                return [pscustomobject]@{ Type = "array"; Value = $null }
            }
            if ($count -lt 0 -or $count -gt 128) {
                throw "Redis returned an invalid or oversized RESP array."
            }
            $items = [System.Collections.Generic.List[object]]::new()
            for ($index = 0; $index -lt $count; $index++) {
                $items.Add((Read-RespValue $Reader ($Depth + 1)))
            }
            return [pscustomobject]@{ Type = "array"; Value = $items.ToArray() }
        }
        default { throw "Redis returned an unsupported RESP response type." }
    }
}

function Invoke-RedisCommand([int]$Port, [string[]]$Arguments) {
    $client = [System.Net.Sockets.TcpClient]::new()
    $client.ReceiveTimeout = 2000
    $client.SendTimeout = 2000
    try {
        $client.Connect([System.Net.IPAddress]::Loopback, $Port)
        $stream = $client.GetStream()
        $reader = [System.IO.BinaryReader]::new($stream, [System.Text.Encoding]::UTF8, $true)
        try {
            $request = "*$($Arguments.Count)`r`n"
            foreach ($argument in $Arguments) {
                $bytes = [System.Text.Encoding]::UTF8.GetBytes($argument)
                $request += "`$$($bytes.Length)`r`n$argument`r`n"
            }
            $requestBytes = [System.Text.Encoding]::UTF8.GetBytes($request)
            $stream.Write($requestBytes, 0, $requestBytes.Length)
            return Read-RespValue $reader
        } finally {
            $reader.Dispose()
        }
    } finally {
        $client.Dispose()
    }
}

function Test-RedisEndpoint([int]$Port) {
    $ping = Invoke-RedisCommand $Port @("PING")
    if ($ping.Type -ne "simple" -or $ping.Value -ne "PONG") {
        throw "Redis PING returned an unexpected response."
    }

    $key = "agentrix:m62:probe:$runId"
    $probeValue = "probe-$runId"
    $null = Invoke-RedisCommand $Port @("DEL", $key)
    $added = Invoke-RedisCommand $Port @("XADD", $key, "*", "probe", $probeValue)
    if ($added.Type -ne "bulk" -or [string]::IsNullOrWhiteSpace($added.Value)) {
        throw "Redis XADD did not return a stream entry ID."
    }

    $read = Invoke-RedisCommand $Port @("XREAD", "COUNT", "1", "STREAMS", $key, "0")
    if ($read.Type -ne "array" -or $read.Value.Count -ne 1) {
        throw "Redis XREAD did not return the acceptance probe entry."
    }
    $stream = $read.Value[0]
    if ($stream.Type -ne "array" -or $stream.Value.Count -ne 2) {
        throw "Redis XREAD returned an invalid stream response."
    }
    $entries = $stream.Value[1]
    if ($entries.Type -ne "array" -or $entries.Value.Count -ne 1) {
        throw "Redis XREAD did not return exactly one stream entry."
    }
    $fields = $entries.Value[0].Value[1].Value
    $probeFound = $false
    for ($index = 0; $index -lt $fields.Count; $index += 2) {
        if ($fields[$index].Value -eq "probe" -and $fields[$index + 1].Value -eq $probeValue) {
            $probeFound = $true
            break
        }
    }
    if (-not $probeFound) {
        throw "Redis XREAD did not return the written acceptance probe."
    }

    $deleted = Invoke-RedisCommand $Port @("DEL", $key)
    if ($deleted.Type -ne "integer" -or $deleted.Value -ne 1) {
        throw "Redis DEL did not remove the acceptance probe stream."
    }
}

function Restore-ProcessEnvironment {
    if ($environmentChanged) {
        foreach ($variable in @(
            @{ Name = "AGENTRIX_REDIS_URL"; Value = $previousRedisUrl },
            @{ Name = "AGENTRIX_M62_REDIS_CONTAINER"; Value = $previousRedisContainer },
            @{ Name = "UV_CACHE_DIR"; Value = $previousUvCache },
            @{ Name = "DOCKER_HOST"; Value = $previousDockerHost },
            @{ Name = "DOCKER_CONTEXT"; Value = $previousDockerContext }
        )) {
            $environmentPath = "Env:$($variable.Name)"
            if ($null -eq $variable.Value) {
                Remove-Item -LiteralPath $environmentPath -ErrorAction SilentlyContinue
            } else {
                [Environment]::SetEnvironmentVariable($variable.Name, $variable.Value, "Process")
            }
        }
    }
}

try {
    if ($RedisOutageAfter -gt 0 -and ($Suite -eq "polling" -or $RedisOutageAfter -ge $Workflows)) {
        throw "-RedisOutageAfter requires a Redis-enabled suite and a threshold below -Workflows."
    }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker CLI is required to start disposable Redis."
    }
    $null = Get-VerifiedLocalDockerContext
    $environmentChanged = $true
    $dockerAvailable = $true
    if (-not (Test-Path -LiteralPath $runnerPath -PathType Leaf)) {
        throw "Existing M6 acceptance runner was not found: $runnerPath"
    }

    $normalizedOutput = $Output -replace "/", "\"
    if ([System.IO.Path]::IsPathRooted($normalizedOutput) -or
        [System.IO.Path]::GetExtension($normalizedOutput) -ne ".json" -or
        $normalizedOutput -notmatch "^target\\" -or
        ($normalizedOutput -split "\\" | Where-Object { $_ -eq ".." -or $_ -eq "." }).Count -gt 0) {
        throw "-Output must be a JSON path contained under the repository target directory."
    }
    $targetRoot = [System.IO.Path]::GetFullPath((Join-Path $repositoryRoot "target")) + [System.IO.Path]::DirectorySeparatorChar
    $outputFullPath = [System.IO.Path]::GetFullPath((Join-Path $repositoryRoot $normalizedOutput))
    if (-not $outputFullPath.StartsWith($targetRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "-Output must remain inside the repository target directory."
    }
    if (($RestartCoordinatorAfter -gt 0 -or $CrashPythonWorkerAfter -gt 0) -and $Suite -notin @("stress", "full")) {
        throw "Restart/crash thresholds apply only to the stress and full suites."
    }
    foreach ($threshold in @($RestartCoordinatorAfter, $CrashPythonWorkerAfter)) {
        if ($threshold -gt 0 -and $threshold -ge $Workflows) {
            throw "Restart/crash thresholds must be lower than -Workflows."
        }
    }

    $cacheDirectory = Join-Path $repositoryRoot "target\m62\uv-cache"
    New-Item -ItemType Directory -Path $cacheDirectory -Force | Out-Null
    [Environment]::SetEnvironmentVariable("UV_CACHE_DIR", $cacheDirectory, "Process")
    $environmentChanged = $true

    $redisPort = 0
    if ($redisEnabled) {
        $portReservation = [System.Net.Sockets.TcpListener]::new(
            [System.Net.IPAddress]::Loopback,
            0
        )
        $portReservation.Start()
        $reservedRedisPort = $portReservation.LocalEndpoint.Port
        $portReservation.Stop()

        $dockerRunAttempted = $true
        $dockerOutput = @(& docker run --detach --name $containerName `
            --label "com.agentrix.m62-run=$runId" `
            --publish "127.0.0.1:${reservedRedisPort}:6379" $redisImage 2>&1)
        $dockerExitCode = $LASTEXITCODE
        if ($dockerExitCode -ne 0) {
            throw "Could not start disposable $redisImage container (docker exit $dockerExitCode): $($dockerOutput -join ' ')"
        }
        $containerId = ($dockerOutput | Select-Object -Last 1).ToString().Trim()
        if ($containerId -notmatch "^[a-fA-F0-9]{12,64}$") {
            throw "Docker started Redis but did not return a recognizable container ID."
        }

        $deadline = [DateTime]::UtcNow.AddSeconds(60)
        $lastReadinessError = "Redis has not published its loopback port."
        while ([DateTime]::UtcNow -lt $deadline -and $redisPort -eq 0) {
            $mapping = @(& docker port $containerId "6379/tcp" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $mapping.Count -eq 1 -and $mapping[0] -match "^127\.0\.0\.1:(\d+)$") {
                $mappedRedisPort = [int]$Matches[1]
                if ($mappedRedisPort -ne $reservedRedisPort) {
                    throw "Docker published Redis on an unexpected host port."
                }
                $redisPort = $mappedRedisPort
                try {
                    Test-RedisEndpoint $redisPort
                } catch {
                    $redisPort = 0
                    $lastReadinessError = $_.Exception.Message
                }
            } elseif ($LASTEXITCODE -eq 0 -and $mapping.Count -gt 0) {
                throw "Docker published Redis outside IPv4 loopback: $($mapping -join ', ')."
            }
            if ($redisPort -eq 0) {
                $state = @(& docker inspect --format '{{.State.Status}}' $containerId 2>$null)
                if ($LASTEXITCODE -eq 0 -and $state -contains "exited") {
                    break
                }
                Start-Sleep -Milliseconds 200
            }
        }
        if ($redisPort -eq 0) {
            $logs = @(& docker logs --tail 20 $containerId 2>$null)
            throw "Redis did not pass loopback PING/XADD/XREAD/DEL readiness within 60 seconds. Last probe: $lastReadinessError. Logs: $($logs -join ' ')"
        }
    }

    if ($redisEnabled) {
        $redisUrl = "redis://127.0.0.1:$redisPort/"
        [Environment]::SetEnvironmentVariable("AGENTRIX_REDIS_URL", $redisUrl, "Process")
        [Environment]::SetEnvironmentVariable("AGENTRIX_M62_REDIS_CONTAINER", $containerName, "Process")
        Write-Output "Disposable Redis ready: $redisUrl ($redisImage, loopback-only; stream commands verified)."
    } else {
        Remove-Item Env:AGENTRIX_REDIS_URL -ErrorAction SilentlyContinue
        Remove-Item Env:AGENTRIX_M62_REDIS_CONTAINER -ErrorAction SilentlyContinue
        Write-Output "Polling-only profile: Redis wake hints disabled."
    }
    Write-Output "UV cache: $cacheDirectory"

    $runnerParameters = @{
        Workflows    = $Workflows
        Concurrency  = $Concurrency
        Output       = $normalizedOutput
    }
    if ($redisEnabled) {
        $runnerParameters.RequireRedis = $true
    }
    if ($RestartCoordinatorAfter -gt 0) {
        $runnerParameters["RestartCoordinatorAfter"] = $RestartCoordinatorAfter
    }
    if ($CrashPythonWorkerAfter -gt 0) {
        $runnerParameters["CrashPythonWorkerAfter"] = $CrashPythonWorkerAfter
    }
    if ($RedisOutageAfter -gt 0) {
        $runnerParameters["RedisOutageAfter"] = $RedisOutageAfter
    }

    switch ($Suite) {
        "full" {
            $runnerParameters["RunFullAcceptance"] = $true
            $runnerParameters["RunM62RedisAcceptance"] = $true
            $runnerParameters["RunM62EffectAcceptance"] = $true
        }
        "redis" {
            $runnerParameters["RunM62RedisAcceptance"] = $true
            $runnerParameters["SkipStress"] = $true
        }
        "effect" {
            $runnerParameters["RunM62EffectAcceptance"] = $true
            $runnerParameters["SkipStress"] = $true
        }
        "stress" { }
        "polling" { }
    }

    & $runnerPath @runnerParameters
    if ($LASTEXITCODE -ne 0) {
        throw "Existing M6 acceptance runner exited with code $LASTEXITCODE."
    }
} finally {
    Restore-ProcessEnvironment
    $cleanupContainerId = $containerId
    if (-not $cleanupContainerId -and $dockerRunAttempted -and $dockerAvailable) {
        $ownedContainer = @(& docker inspect --format '{{.Id}}|{{index .Config.Labels "com.agentrix.m62-run"}}' $containerName 2>$null)
        if ($LASTEXITCODE -eq 0 -and $ownedContainer.Count -eq 1) {
            $ownership = $ownedContainer[0].ToString().Split("|", 2)
            if ($ownership.Count -eq 2 -and $ownership[1] -eq $runId) {
                $cleanupContainerId = $ownership[0]
            }
        }
    }
    if ($cleanupContainerId) {
        try {
            $null = & docker rm --force --volumes $cleanupContainerId 2>&1
            if ($LASTEXITCODE -ne 0) {
                Write-Warning "Could not remove disposable Redis container $cleanupContainerId (docker exit $LASTEXITCODE)."
            }
        } catch {
            Write-Warning "Could not remove disposable Redis container ${cleanupContainerId}: $($_.Exception.Message)"
        }
    }
}
