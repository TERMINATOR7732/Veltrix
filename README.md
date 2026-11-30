# Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform

> **Release:** `0.1.0` (`veltrix` CLI & Local Daemon)  
> **Python Support:** `>=3.12` (Verified on Windows 11 / Python 3.12.0)  
> **Operating Budget:** Strictly ₹0 (Local-First Open-Source Architecture; Zero Paid SaaS Dependencies)  

---

## 1. Overview

Veltrix (**Engineer Efficiency.**) is a local-first FinOps and infrastructure optimization platform built around deterministic Python + DuckDB/Parquet analytics, local SQLite transactional storage (with optional PostgreSQL multi-tenant backend), a unified `veltrix` operator CLI, and an embedded React SPA workstation:

1. **Billing Ingestion & Financial Intelligence:** Streamed FOCUS 1.2 normalization, Parquet lakehouse storage, multi-dimensional spend slicing, anomaly detection, and damped-trend forecasting.
2. **Resource Intelligence & Simulation:** Topology mapping, percentile utilization profiling (`p95`/`p99`), orphan detection, conservative rightsizing recommendations (with peak-headroom safety margins), and counterfactual cluster bin-packing simulation.
3. **Savings Verification & Ledger:** Causal savings attribution (Synthetic Control Method and Difference-in-Differences), guardrail checks, and an append-only SHA-256 hash-chained verification ledger.
4. **Operator Distribution:** Single-package FastAPI daemon serving REST APIs and compiled SPA static assets, plus local backup creation, integrity verification, and isolated restore.

---

## 2. Installation Profiles (`pyproject.toml`)

Veltrix separates default SQLite runtime dependencies from optional PostgreSQL and development dependencies:

### 2.1 Default Local Appliance (SQLite + DuckDB + Parquet)
Installs only the pure-Python and columnar local runtime dependencies (does **not** install PostgreSQL drivers or `LGPL` packages):
```powershell
pip install .\dist\veltrix-0.1.0-py3-none-any.whl
# Or from source distribution:
pip install .\dist\veltrix-0.1.0.tar.gz
```

### 2.2 Optional PostgreSQL Backend (`[postgres]`)
Adds `psycopg[binary,pool]` for external PostgreSQL control-plane connectivity, connection pooling, and TLS enforcement:
```powershell
pip install ".\dist\veltrix-0.1.0-py3-none-any.whl[postgres]"
# Or in a local source checkout:
pip install ".[postgres]"
```
> **Fail-Closed Guarantee:** Selecting `VELTRIX_DATABASE_URL` without installing the `postgres` extra fails closed with an actionable `DatabaseConfigurationError` rather than silently falling back to SQLite.

### 2.3 Development & Quality Toolchain (`[dev]`)
Installs test, lint, static-typing, packaging, security-audit, and PostgreSQL test dependencies:
```powershell
pip install -e ".[dev]"
```

### 2.4 Reproducible Lockfile Setup (Windows Development)
Three SHA-256 hash-pinned lockfiles generated via `pip-compile` are provided:
- `requirements-prod.lock` — Default SQLite runtime dependencies (`--require-hashes`)
- `requirements-postgres.lock` — Default runtime + `[postgres]` optional dependencies
- `requirements.lock` — Full `[dev]` development & CI toolchain (includes PostgreSQL test dependencies)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install --require-hashes -r requirements.lock
pip install --no-deps -e .
```

To regenerate lockfiles after editing `pyproject.toml`:
```powershell
pip-compile --allow-unsafe --generate-hashes --output-file=requirements-prod.lock pyproject.toml
pip-compile --allow-unsafe --extra=postgres --generate-hashes --output-file=requirements-postgres.lock pyproject.toml
pip-compile --allow-unsafe --extra=dev --generate-hashes --output-file=requirements.lock pyproject.toml
```

---

## 3. Quick Start & Local Operations

```powershell
# Inspect version and active paths (read-only; does not create a database prematurely)
veltrix --version
veltrix info --data-dir C:\veltrix-data

# Initialize local SQLite schema and bootstrap default organization/admin
veltrix db init --data-dir C:\veltrix-data
veltrix db status --data-dir C:\veltrix-data

# Ingest FOCUS 1.2 CSV data and inspect spend
veltrix ingest run --data-dir C:\veltrix-data --file .\usage.csv
veltrix spend summary --data-dir C:\veltrix-data

# Start local daemon (serves API + packaged frontend SPA on http://127.0.0.1:8000)
veltrix serve --data-dir C:\veltrix-data --host 127.0.0.1 --port 8000

# Create, verify, and test-restore a point-in-time backup into an isolated directory
veltrix backup create --data-dir C:\veltrix-data --backup-dir C:\veltrix-backups
veltrix backup verify --target C:\veltrix-backups\<snapshot_dir>
veltrix backup restore --data-dir C:\veltrix-data --target C:\veltrix-backups\<snapshot_dir> --restore-dir C:\veltrix-restored
```

When running with `VELTRIX_ENV=production`, strong non-default `VELTRIX_MASTER_KEY_SECRET` (`>= 32` chars), `VELTRIX_JWT_SECRET` (`>= 32` chars), and `VELTRIX_BOOTSTRAP_ADMIN_PASSWORD` (`>= 12` chars) are mandatory and enforced fail-closed at startup.

---

## 4. Building & Verifying Distribution Artifacts

Build self-contained wheel and source distributions (requires Node.js `npm` for building the frontend SPA bundle and Python `3.12+`):
```powershell
python scripts/build_distribution.py --output-dir .\dist
```
The build script:
1. Builds `packages/frontend` (`tsc && vite build`).
2. Stages static SPA assets into `packages/daemon/src/veltrix_daemon/frontend_dist/`.
3. Uses deterministic archive timestamps (`SOURCE_DATE_EPOCH`) and normalizes wheel/sdist metadata and file ordering for reproducible builds.
4. Verifies all SQLite/PostgreSQL SQL migrations and frontend SPA assets inside the generated `.whl`, outputting artifact SHA-256 digests.

Run quality and supply-chain verification scripts:
```powershell
.\scripts\run_tests.ps1
.\scripts\audit_deps.ps1
```

---

## 5. Repository Structure

```text
Veltrix/
├── packages/
│   ├── daemon/                 # Installable Python package (veltrix_daemon: CLI, API, analytics, storage, migrations, staged SPA)
│   └── frontend/               # React 18 / TypeScript / Tailwind CSS operator workstation SPA
├── deploy/                     # Caddy reverse proxy config and multi-stage Dockerfile
├── docs/                       # Architecture, security, milestone closure, and release qualification reports
├── scripts/                    # Build, dependency/license audit, test runner, and synthetic data utilities
├── tests/                      # Unit and integration test suites
├── pyproject.toml              # PEP 621 project metadata, dependency bounds, extras, and tool configuration
├── requirements-prod.lock      # Hash-pinned default SQLite runtime lockfile
├── requirements-postgres.lock  # Hash-pinned PostgreSQL runtime lockfile
└── requirements.lock           # Hash-pinned development & CI toolchain lockfile
```

---

## 6. Licensing Classification

Veltrix itself is licensed under the **MIT License** (see [LICENSE](LICENSE)).

- **Default SQLite Runtime (`pip install veltrix`):** Contains permissive open-source packages (`MIT`, `BSD`, `Apache-2.0`, `ISC`, `PSF-2.0`), `The Unlicense`, and file-level weak copyleft `MPL-2.0` (`certifi`); **0 strong copyleft (`GPL`/`AGPL`/`SSPL`) and 0 `LGPL` packages**.
- **Optional PostgreSQL Extra (`pip install "veltrix[postgres]"`):** Adds `psycopg`, `psycopg-binary`, and `psycopg-pool` under **`LGPL-3.0-only`**.
- **Development Toolchain (`pip install "veltrix[dev]"`):** Additionally includes `pathspec` (`MPL-2.0`) and `psycopg*` (`LGPL-3.0-only`) for running the PostgreSQL unit/integration suites; **0 strong copyleft packages (`GPL`/`AGPL`/`SSPL`)**.
- **Operating Cost:** **₹0.00**.
