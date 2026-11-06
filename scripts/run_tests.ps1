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

Write-Host "Running Ruff formatter check..." -ForegroundColor Cyan
& $venvRuff format --check .

Write-Host "Running Mypy strict type checks..." -ForegroundColor Cyan
& $venvMypy packages tests

Write-Host "Running Pytest test suite..." -ForegroundColor Cyan
& $venvPytest -v
