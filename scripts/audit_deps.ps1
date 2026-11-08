# ==============================================================================
# VELTRIX DEPENDENCY SECURITY & LICENSE AUDIT SCRIPT
# Milestone: MS-01.2
# ==============================================================================
[CmdletBinding()]
param(
    [string]$JsonReportPath = "",
    [switch]$Help
)

if ($Help) {
    Write-Host "Usage: .\scripts\audit_deps.ps1 [-JsonReportPath <path>]"
    Write-Host "Executes pip-audit for known CVEs and pip-licenses for license compliance."
    exit 0
}

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
Set-Location $projectRoot

$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
$venvPipAudit = Join-Path $projectRoot ".venv\Scripts\pip-audit.exe"
$venvPipLicenses = Join-Path $projectRoot ".venv\Scripts\pip-licenses.exe"

# Gate 1: Check environment and tooling existence
if (-not (Test-Path $venvPython) -or -not (Test-Path $venvPipAudit)) {
    Write-Error "Invalid configuration or environment: Python or pip-audit not found at '$venvPipAudit'. Please initialize .venv first."
    exit 2
}

if (-not (Test-Path $venvPipLicenses)) {
    Write-Error "Invalid configuration or environment: pip-licenses not found at '$venvPipLicenses'."
    exit 2
}

# Determine JSON report destination (default: data/audit/dependency_audit.json)
if ([string]::IsNullOrWhiteSpace($JsonReportPath)) {
    $auditDir = Join-Path $projectRoot "data\audit"
    if (-not (Test-Path $auditDir)) {
        New-Item -ItemType Directory -Path $auditDir -Force | Out-Null
    }
    $JsonReportPath = Join-Path $auditDir "dependency_audit.json"
} else {
    $targetDir = Split-Path -Parent $JsonReportPath
    if (-not [string]::IsNullOrWhiteSpace($targetDir) -and -not (Test-Path $targetDir)) {
        New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
    }
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "VELTRIX DEPENDENCY SECURITY & LICENSE AUDIT" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Execute pip-audit for machine-readable JSON output
Write-Host "`n[1/2] Auditing dependencies for known vulnerabilities..." -ForegroundColor Cyan

$tempJson = [System.IO.Path]::GetTempFileName()
$tempStderr = [System.IO.Path]::GetTempFileName()
$auditExitCode = 0

try {
    # Run pip-audit with JSON formatting
    $auditProc = Start-Process -FilePath $venvPipAudit -ArgumentList @("--format=json", "--output=$tempJson") -NoNewWindow -PassThru -Wait -RedirectStandardError $tempStderr
    $auditExitCode = $auditProc.ExitCode

    # Forward any standard error produced by pip-audit
    if (Test-Path $tempStderr) {
        $stderrContent = (Get-Content $tempStderr -Raw -ErrorAction SilentlyContinue)
        if (-not [string]::IsNullOrWhiteSpace($stderrContent)) {
            [Console]::Error.WriteLine($stderrContent)
        }
    }

    if (Test-Path $tempJson) {
        Copy-Item -Path $tempJson -Destination $JsonReportPath -Force
        Write-Host "Machine-readable JSON audit report saved to: $JsonReportPath" -ForegroundColor DarkGray
    }
} catch {
    Write-Error "Audit tool failed to execute: $_"
    exit 3
} finally {
    Remove-Item $tempJson -ErrorAction SilentlyContinue
    Remove-Item $tempStderr -ErrorAction SilentlyContinue
}

# Also run human-readable pip-audit summary to stdout
& $venvPipAudit

# Gate 2: Enforce security gate failure propagation
if ($auditExitCode -ne 0) {
    Write-Host "`n[!] SECURITY GATE FAILED: pip-audit detected vulnerabilities (exit code $auditExitCode)." -ForegroundColor Red
    Write-Host "Advisory details recorded in: $JsonReportPath" -ForegroundColor Yellow
    exit $auditExitCode
} else {
    Write-Host "`n[+] SECURITY GATE PASSED: Zero known vulnerabilities detected." -ForegroundColor Green
}

# 2. Execute pip-licenses audit
Write-Host "`n[2/2] Auditing open source licenses..." -ForegroundColor Cyan
& $venvPipLicenses --format=markdown --order=license
$licenseExitCode = $LASTEXITCODE

if ($licenseExitCode -ne 0) {
    Write-Host "`n[!] LICENSE AUDIT FAILED: pip-licenses exited with code $licenseExitCode." -ForegroundColor Red
    exit $licenseExitCode
}

Write-Host "`n============================================================" -ForegroundColor Green
Write-Host "AUDIT COMPLETE: All security and licensing gates passed." -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
exit 0
