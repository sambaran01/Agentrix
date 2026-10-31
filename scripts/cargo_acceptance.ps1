[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet("check", "test", "build", "clippy")]
    [string]$Operation,

    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$CargoArguments = @()
)

$ErrorActionPreference = "Stop"
$repositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$targetDirectory = Join-Path $repositoryRoot "target"
$env:CARGO_INCREMENTAL = "0"

Push-Location $repositoryRoot
try {
    & cargo $Operation --target-dir $targetDirectory @CargoArguments
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
