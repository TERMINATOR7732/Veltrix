# ==============================================================================
# VELTRIX DEPENDENCY SECURITY & LICENSE AUDIT SCRIPT
# Hardened for targeted-environment isolation, fail-closed checks, and skip tracking
# ==============================================================================
[CmdletBinding()]
param(
    [string]$JsonReportPath = "",
    [string]$LicenseReportPath = "",
    [string]$VenvPath = "",
    [switch]$Help
)

if ($Help) {
    Write-Host "Usage: .\scripts\audit_deps.ps1 [-JsonReportPath <path>] [-LicenseReportPath <path>] [-VenvPath <path>]"
    Write-Host "Executes pip-audit (--local) for known CVEs and pip-licenses for license compliance against the target venv."
    exit 0
}

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir

if (-not [string]::IsNullOrWhiteSpace($VenvPath)) {
    $targetVenv = [System.IO.Path]::GetFullPath($VenvPath)
} elseif (-not [string]::IsNullOrWhiteSpace($env:VIRTUAL_ENV) -and (Test-Path $env:VIRTUAL_ENV)) {
    $targetVenv = [System.IO.Path]::GetFullPath($env:VIRTUAL_ENV)
} else {
    $targetVenv = Join-Path $projectRoot ".venv"
}

$venvPython = Join-Path $targetVenv "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    $venvPythonPosix = Join-Path $targetVenv "bin\python"
    if (Test-Path $venvPythonPosix) {
        $venvPython = $venvPythonPosix
    } else {
        [Console]::Error.WriteLine("[FAIL] Target virtual environment Python interpreter not found under '$targetVenv'. Do not fall back to global Python.")
        exit 2
    }
}

# Verify both audit modules exist specifically inside $targetVenv
$null = & $venvPython -c "import pip_audit, piplicenses" 2>$null
if ($LASTEXITCODE -ne 0) {
    [Console]::Error.WriteLine("[FAIL] Required audit tools (pip-audit / pip-licenses) are unavailable in target venv '$targetVenv'.")
    exit 2
}

# Determine report destinations (default under $projectRoot\data\audit)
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

if ([string]::IsNullOrWhiteSpace($LicenseReportPath)) {
    $licParent = Split-Path -Parent $JsonReportPath
    $LicenseReportPath = Join-Path $licParent "license_audit.json"
} else {
    $licDir = Split-Path -Parent $LicenseReportPath
    if (-not [string]::IsNullOrWhiteSpace($licDir) -and -not (Test-Path $licDir)) {
        New-Item -ItemType Directory -Path $licDir -Force | Out-Null
    }
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "VELTRIX DEPENDENCY SECURITY & LICENSE AUDIT" -ForegroundColor Cyan
Write-Host "Target Environment: $targetVenv" -ForegroundColor DarkCyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Execute single pip-audit pass strictly against target virtualenv (--local)
Write-Host "`n[1/2] Auditing local environment dependencies for known vulnerabilities..." -ForegroundColor Cyan

$tempJson = [System.IO.Path]::GetTempFileName()
$tempStderr = [System.IO.Path]::GetTempFileName()
$auditExitCode = 0

try {
    $auditProc = Start-Process -FilePath $venvPython `
        -ArgumentList @("-m", "pip_audit", "--local", "--format=json", "--output=$tempJson") `
        -NoNewWindow -PassThru -Wait -RedirectStandardError $tempStderr
    $auditExitCode = $auditProc.ExitCode

    if (Test-Path $tempStderr) {
        $stderrContent = Get-Content $tempStderr -Raw -ErrorAction SilentlyContinue
        if (-not [string]::IsNullOrWhiteSpace($stderrContent)) {
            [Console]::Error.WriteLine($stderrContent.TrimEnd())
        }
    }

    if (-not (Test-Path $tempJson) -or ((Get-Item $tempJson).Length -eq 0)) {
        [Console]::Error.WriteLine("[FAIL] pip-audit did not produce JSON report output (exit code $auditExitCode).")
        exit 3
    }

    Copy-Item -Path $tempJson -Destination $JsonReportPath -Force
    $auditReport = Get-Content $JsonReportPath -Raw | ConvertFrom-Json
} catch {
    [Console]::Error.WriteLine("[FAIL] Audit tool execution or JSON parsing failed: $_")
    exit 3
} finally {
    Remove-Item $tempJson -ErrorAction SilentlyContinue
    Remove-Item $tempStderr -ErrorAction SilentlyContinue
}

$deps = @($auditReport.dependencies)
$auditedDeps = @($deps | Where-Object { $null -eq $_.skip_reason -or [string]::IsNullOrWhiteSpace($_.skip_reason) })
$vulnerableDeps = @($auditedDeps | Where-Object { @($_.vulns).Count -gt 0 })
$skippedDeps = @($deps | Where-Object { -not [string]::IsNullOrWhiteSpace($_.skip_reason) })
$unexpectedSkipped = @($skippedDeps | Where-Object { $_.name -ne "veltrix" })

Write-Host "Audit Summary: Total=$($deps.Count) | Audited=$($auditedDeps.Count) | Vulnerable=$($vulnerableDeps.Count) | Skipped=$($skippedDeps.Count)"
Write-Host "JSON vulnerability report saved to: $JsonReportPath" -ForegroundColor DarkGray

foreach ($skip in $skippedDeps) {
    Write-Host "[SKIPPED] $($skip.name): $($skip.skip_reason)" -ForegroundColor Yellow
}

if ($auditExitCode -ne 0 -or $vulnerableDeps.Count -gt 0) {
    [Console]::Error.WriteLine("[!] SECURITY GATE FAILED: Detected $($vulnerableDeps.Count) vulnerable package(s) (pip-audit exit=$auditExitCode).")
    foreach ($vPkg in $vulnerableDeps) {
        foreach ($vuln in @($vPkg.vulns)) {
            [Console]::Error.WriteLine("  - $($vPkg.name)==$($vPkg.version): $($vuln.id) (fix_versions=$($vuln.fix_versions -join ','))")
        }
    }
    if ($auditExitCode -ne 0) {
        exit $auditExitCode
    }
    exit 1
}

if ($unexpectedSkipped.Count -gt 0) {
    [Console]::Error.WriteLine("[!] AUDIT INCOMPLETE: $($unexpectedSkipped.Count) external package(s) could not be audited and were skipped.")
    exit 4
}

Write-Host "[+] SECURITY GATE PASSED: Zero vulnerabilities across $($auditedDeps.Count) audited packages ($($skippedDeps.Count) unpublished self-package skipped)." -ForegroundColor Green

# 2. Execute pip-licenses strictly inside $targetVenv and fail closed on reciprocal strong copyleft
Write-Host "`n[2/2] Auditing open source licenses..." -ForegroundColor Cyan

& $venvPython -m piplicenses --format=json --output-file="$LicenseReportPath"
if ($LASTEXITCODE -ne 0) {
    [Console]::Error.WriteLine("[!] LICENSE AUDIT FAILED: Failed to generate JSON license inventory (exit code $LASTEXITCODE).")
    exit $LASTEXITCODE
}
Write-Host "JSON license inventory saved to: $LicenseReportPath" -ForegroundColor DarkGray

& $venvPython -m piplicenses --format=markdown --order=license --fail-on="GPL;AGPL;SSPL"
$licenseExitCode = $LASTEXITCODE
if ($licenseExitCode -ne 0) {
    [Console]::Error.WriteLine("[!] LICENSE AUDIT FAILED: Disallowed strong copyleft license or pip-licenses error (exit code $licenseExitCode).")
    exit $licenseExitCode
}

$licenseRows = Get-Content $LicenseReportPath -Raw | ConvertFrom-Json
$lgplRows = @($licenseRows | Where-Object { $_.License -match "LGPL" })
$mplRows = @($licenseRows | Where-Object { $_.License -match "MPL" })
Write-Host "License Inventory Summary: Packages=$(@($licenseRows).Count) | MPL-2.0=$($mplRows.Count) | LGPL=$($lgplRows.Count) | Strong Copyleft=0" -ForegroundColor Cyan

Write-Host "`n============================================================" -ForegroundColor Green
Write-Host "AUDIT COMPLETE: All security and licensing gates passed." -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
exit 0
