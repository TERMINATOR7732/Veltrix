# Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform

> **Milestone Status:** MS-01.2 (Dependency Security Remediation, Reproducible Environment & Audit Closure)  
> **Operating Budget:** Strictly ₹0 (Perpetual Open-Source / Local-First)  
> **Target OS:** Native Windows (PowerShell) / Appliance-ready Docker Compose

---

## 1. Overview

Veltrix is an intelligent, self-hosted FinOps and cloud infrastructure optimization platform designed for IBM Cloud environments. Operating locally without external SaaS dependencies or recurring cloud subscription fees, Veltrix delivers:
1. **Financial Intelligence:** Granular cost allocation, hierarchical tagging, CUSUM spend drift detection, and multi-model forecasting (Gardner–McKenzie damped trend + STL 7-day seasonality).
2. **Resource Intelligence:** Continuous metric profiling, 99th percentile utilization analysis, and conservative rightsizing recommendations with stability hysteresis.
3. **Scientific Savings Verification:** Causal econometrics (Synthetic Control Method and Difference-in-Differences) with donor pool sufficiency checks ($J \ge 19$) and an append-only SHA-256 Merkle tree ledger with Ed25519 digital signatures.

---

## 2. Milestone 01 / 01.2 Scope & Status

Milestone MS-01 and remediation milestone MS-01.2 establish the verified, reproducible platform foundation:
- Monorepo package boundaries and Python 3.12 development toolchain.
- Edge ingress configuration via Caddy 2 reverse proxy (`127.0.0.1` loopback binding, 100 MB request ceiling).
- Minimal FastAPI ASGI daemon runtime with structured JSON logging and process liveness/readiness probes (`/healthz`, `/readyz`).
- Deterministic, hash-pinned lockfiles (`requirements.lock` and `requirements-prod.lock`) with clean environment reproducibility.
- Fully remediated dependency vulnerabilities (0 CVEs across all direct and transitive packages via `pip-audit`).
- Automated security and licensing gate scripts with rigorous exit-code propagation (`scripts/audit_deps.ps1`).
- Strict verification quality gates (`ruff`, `mypy --strict`, `pytest`, `pip-audit`, `pip-licenses`).

*Note: Future milestone engines (FOCUS lakehouse, IBM Cloud SDK, rightsizing, causal verification, frontend UI) are cleanly isolated as architectural boundaries and are not active in MS-01.*

---

## 3. Quick Start (Windows Development)

### 3.1 Prerequisites
- Python 3.12+ (64-bit)
- Git 2.40+
- Windows PowerShell 5.1+ or PowerShell 7+

### 3.2 Reproducible Environment Setup (From Pinned Lockfile)
```powershell
# Create virtual environment
python -m venv .venv

# Activate in PowerShell
.\.venv\Scripts\Activate.ps1

# Upgrade pip
python -m pip install --upgrade pip

# Install dependencies deterministically with SHA-256 hash verification
pip install --require-hashes -r requirements.lock

# Install local package in editable mode without altering resolved dependencies
pip install --no-deps -e .
```

### 3.3 Running Development Daemon
```powershell
# Via automation script
.\scripts\run_dev.ps1

# Or directly via Uvicorn on localhost:8000
.\.venv\Scripts\uvicorn veltrix_daemon.main:app --host 127.0.0.1 --port 8000 --reload
```

### 3.4 Running Verification & Quality Tooling
```powershell
# Run all core quality checks (Ruff, Mypy strict, Pytest)
.\scripts\run_tests.ps1

# Run automated vulnerability and licensing audit
.\scripts\audit_deps.ps1
```

### 3.5 Lockfile Regeneration (pip-tools)
When updating dependencies in `pyproject.toml`, regenerate both deterministic lockfiles using `pip-tools`:
```powershell
# Development + Testing Lockfile (with hashes)
pip-compile --generate-hashes --allow-unsafe --extra dev --output-file requirements.lock pyproject.toml

# Production Runtime Lockfile (with hashes)
pip-compile --generate-hashes --allow-unsafe --output-file requirements-prod.lock pyproject.toml
```

---

## 4. Repository Structure

```text
Veltrix/
├── packages/
│   ├── daemon/       # FastAPI runtime, configuration, logging, health routes (MS-01)
│   ├── core/         # Domain primitives & network security policies (MS-02)
│   ├── storage/      # SQLite metadata database & WAL management (MS-03)
│   ├── lakehouse/    # DuckDB columnar engine & FOCUS 1.2 spend views (MS-05)
│   ├── ingest/       # Streaming billing ingestion & legacy adapters (MS-04)
│   ├── analytics/    # Cost attribution, CUSUM drift & forecasting (MS-06)
│   ├── metrics/      # Prometheus metrics ingestion & 15-min rollups (MS-07)
│   ├── optimizer/    # Rightsizing engine, Pareto solver & hysteresis (MS-08)
│   ├── verifier/     # Synthetic Control & DiD econometrics (MS-09)
│   ├── ledger/       # SHA-256 Merkle tree & Ed25519 cryptographic ledger (MS-09)
│   └── frontend/     # React 18 / Tailwind CSS workstation dashboard (MS-10)
├── deploy/           # Caddy reverse proxy, systemd service, and Docker compose
├── docs/             # Architecture, development guides, and milestone reports
├── tests/            # Unit, integration, and platform scenario test suites
├── scripts/          # PowerShell automation scripts (run_dev, run_tests, audit_deps)
├── requirements.lock # Deterministic development & test dependency lockfile (SHA-256 pinned)
├── requirements-prod.lock # Deterministic production runtime lockfile (SHA-256 pinned)
└── pyproject.toml    # PEP 621 project configuration and dependency bounds
```

---

## 5. Licensing & Supply Chain Classification

Veltrix is released under the permissive **MIT License** (see [LICENSE](LICENSE)).

An independent licensing audit of all 74 installed distributions confirms:
- **Strong Copyleft (GPL, AGPL, LGPL, SSPL):** **0 packages (0%)**.
- **Weak / File-Level Copyleft (MPL 2.0):** **2 packages (2.7%)** (`certifi`, `pathspec`). Under MPL 2.0 §3.3, these unmodified external libraries form part of a Larger Work without imposing reciprocal copyleft on Veltrix proprietary or MIT-licensed code.
- **Permissive Open-Source (MIT, BSD, Apache 2.0, ISC, PSF-2.0):** **71 packages (95.9%)**.
- **Public Domain / Dedication (The Unlicense):** **1 package (1.4%)** (`email-validator`).
- **Commercial / Recurring SaaS Fees:** **₹0.00**.
