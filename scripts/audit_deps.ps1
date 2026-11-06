# Run security and licensing audit
$ErrorActionPreference = "Continue"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
Set-Location $projectRoot

$venvPipAudit = Join-Path $projectRoot ".venv\Scripts\pip-audit.exe"
$venvPipLicenses = Join-Path $projectRoot ".venv\Scripts\pip-licenses.exe"

Write-Host "Auditing dependencies for known vulnerabilities..." -ForegroundColor Cyan
& $venvPipAudit

Write-Host "Auditing open source licenses..." -ForegroundColor Cyan
& $venvPipLicenses --format=markdown --order=license
