# Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform

> **Milestone Status:** MS-01 (Repository Initialization, Core Toolchain & Daemon Runtime)  
> **Operating Budget:** Strictly ₹0 (Perpetual Open-Source / Local-First)  
> **Target OS:** Native Windows (PowerShell) / Appliance-ready Docker Compose

---

## 1. Overview

Veltrix is an intelligent, self-hosted FinOps and cloud infrastructure optimization platform designed for IBM Cloud environments. Operating locally without external SaaS dependencies or recurring cloud subscription fees, Veltrix delivers:
1. **Financial Intelligence:** Granular cost allocation, hierarchical tagging, CUSUM spend drift detection, and multi-model forecasting (Gardner–McKenzie damped trend + STL 7-day seasonality).
2. **Resource Intelligence:** Continuous metric profiling, 99th percentile utilization analysis, and conservative rightsizing recommendations with stability hysteresis.
3. **Scientific Savings Verification:** Causal econometrics (Synthetic Control Method and Difference-in-Differences) with donor pool sufficiency checks ($J \ge 19$) and an append-only SHA-256 Merkle tree ledger with Ed25519 digital signatures.

---

## 2. Milestone 01 Scope & Status

Milestone 01 establishes the foundational runtime:
- Monorepo package boundaries and Python 3.12 development toolchain.
- Edge ingress configuration via Caddy 2 reverse proxy (`127.0.0.1` binding, 100 MB request ceiling).
- Minimal FastAPI ASGI daemon runtime with structured JSON logging and process liveness/readiness probes (`/healthz`, `/readyz`).
- Strict verification quality gates (`ruff`, `mypy --strict`, `pytest`, `pip-audit`, `pip-licenses`).

*Note: Future milestone engines (FOCUS lakehouse, IBM Cloud SDK, rightsizing, causal verification, frontend UI) are cleanly isolated as architectural boundaries and are not active in MS-01.*

---

## 3. Quick Start (Windows Development)

### 3.1 Prerequisites
- Python 3.12+ (64-bit)
- Git 2.40+
- Windows PowerShell 5.1+ or PowerShell 7+

### 3.2 Environment Setup
```powershell
# Create virtual environment
python -m venv .venv

# Activate in PowerShell
.\.venv\Scripts\Activate.ps1

# Upgrade pip & build tools
python -m pip install --upgrade pip setuptools wheel

# Install dependencies in editable mode
pip install -e ".[dev]"
```

### 3.3 Running Development Daemon
```powershell
# Start FastAPI daemon on localhost:8000
.\.venv\Scripts\uvicorn veltrix_daemon.main:app --host 127.0.0.1 --port 8000 --reload
```

### 3.4 Running Verification & Quality Tooling
```powershell
# Lint and format checks
ruff check .
ruff format --check .

# Strict type checking
mypy packages/daemon/src tests

# Execute test suite
pytest -q

# Security and licensing audits
pip-audit
pip-licenses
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
└── scripts/          # PowerShell automation scripts
```

---

## 5. Licensing

Licensed under the permissive **MIT License**. See [LICENSE](LICENSE) for details.
