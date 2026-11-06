# Run Veltrix local daemon on localhost:8000
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir

Set-Location $projectRoot

$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Error "Virtual environment not found at $venvPython. Please run development setup first."
    exit 1
}

Write-Host "Starting Veltrix Local Daemon..." -ForegroundColor Cyan
& $venvPython -m veltrix_daemon.main
