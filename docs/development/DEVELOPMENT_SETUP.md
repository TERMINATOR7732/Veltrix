# Milestone 01: Windows Development Setup & Verification Guide

**Document ID:** `DEVELOPMENT_SETUP`  
**Milestone:** MS-01  
**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  

---

## 1. System Requirements

- **Operating System:** Windows 10/11 (64-bit) or Windows Server 2022.
- **Python Version:** Python 3.12.0+ (64-bit).
- **Shell:** Windows PowerShell 5.1+ or PowerShell Core 7+.
- **Git:** Git for Windows 2.40+.
- **Hardware Profile:** Standard (4+ vCPU, 8 GB RAM) or Constrained (2 vCPU, 4 GB RAM).
- **Cost:** Strictly ₹0 (Zero commercial tools or paid subscriptions required).

---

## 2. Step-by-Step Installation

### Step 2.1: Clone and Inspect Repository
```powershell
# Navigate to project location
Set-Location "E:\MHT CET REGISTRATION\BE\Task\Veltrix"

# Verify repository status
git status
```

### Step 2.2: Create and Activate Virtual Environment
```powershell
# Create Python 3.12 virtual environment
python -m venv .venv

# Activate in PowerShell
.\.venv\Scripts\Activate.ps1
```

### Step 2.3: Upgrade Build Tools & Install Dependencies
```powershell
# Upgrade build utilities
python -m pip install --upgrade pip setuptools wheel

# Install Veltrix in editable mode with development tooling
pip install -e ".[dev]"
```

### Step 2.4: Configure Environment Variables
```powershell
# Copy configuration template
Copy-Item .env.example .env
```

---

## 3. Development Workflow & Verification Commands

All quality and verification tasks are automated via PowerShell scripts in `scripts/`:

### 3.1 Run All Quality Gates (Lint, Format, Typecheck, Tests)
```powershell
.\scripts\run_tests.ps1
```
*Equivalent manual commands:*
```powershell
# Ruff Linter
ruff check .

# Ruff Formatting Check
ruff format --check .

# Mypy Strict Type Checking
mypy packages tests

# Pytest Test Execution
pytest -v
```

### 3.2 Run Security & Licensing Audits
```powershell
.\scripts\audit_deps.ps1
```
*Equivalent manual commands:*
```powershell
# Scan for known vulnerabilities
pip-audit

# Inspect licenses for copyleft violations
pip-licenses --format=markdown --order=license
```

### 3.3 Launch Local Daemon
```powershell
.\scripts\run_dev.ps1
```
The FastAPI daemon boots on `http://127.0.0.1:8000` with hot-reload enabled in development mode.

---

## 4. Verification Endpoints

Test daemon responsiveness using PowerShell:
```powershell
# Test Process Liveness
Invoke-RestMethod -Uri "http://127.0.0.1:8000/healthz" -Method Get

# Test Application Readiness
Invoke-RestMethod -Uri "http://127.0.0.1:8000/readyz" -Method Get
```
Expected output:
```json
{
  "status": "ok",
  "app": "veltrix",
  "version": "0.1.0",
  "timestamp": "2026-11-06T15:30:00Z"
}
```
