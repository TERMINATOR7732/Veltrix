# Run all quality checks: Ruff, Mypy, and Pytest
$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$projectRoot = Split-Path -Parent $scriptDir
Set-Location $projectRoot

$venvRuff = Join-Path $projectRoot ".venv\Scripts\ruff.exe"
$venvMypy = Join-Path $projectRoot ".venv\Scripts\mypy.exe"
$venvPytest = Join-Path $projectRoot ".venv\Scripts\pytest.exe"

Write-Host "Running Ruff linter..." -ForegroundColor Cyan
& $venvRuff check .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Running Ruff formatter check..." -ForegroundColor Cyan
& $venvRuff format --check .
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Running Mypy strict type checks..." -ForegroundColor Cyan
& $venvMypy packages/daemon/src scripts/build_distribution.py scripts/verify_cross_platform_dist.py tests/unit/test_packaging_distribution.py tests/unit/test_release_candidate_qualification.py tests/unit/test_rc02_remediation.py tests/unit/test_rc03_ci_workflows.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Running Pytest test suite..." -ForegroundColor Cyan
& $venvPytest -v
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
