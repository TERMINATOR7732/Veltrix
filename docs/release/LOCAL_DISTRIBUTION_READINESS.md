# Veltrix — Post-Roadmap Local Distribution Readiness

**Workstream:** Post-Roadmap Local Distribution Readiness (Release Engineering)  
**Product:** Veltrix — Engineer Efficiency.  
**Repository Baseline:** Branch `master` at `c8e4d7933f9c5a4647ed54e87fdfcbb3e9d4591a`  
**Readiness Classification:** **CONDITIONALLY READY**  

---

## 1. Local Distribution Contract

### Supported Target & Runtime Requirements
- **Primary Verified Target:** Windows 10 / Windows 11 (x86_64)
- **Python Runtime:** Python `>=3.12` (verified on Python `3.12.0`)
- **Frontend Build Toolchain (for source/wheel builders only):** Node.js + `npm` (`npm.cmd` on Windows; verified on Node.js `24.21.0`) — end users installing the pre-built `.whl` do **not** require Node.js
- **Distribution Format:** Self-contained PEP 517 Python wheel (`veltrix-0.1.0-py3-none-any.whl`) and source distribution (`veltrix-0.1.0.tar.gz`) exposing the `veltrix` console script (`veltrix_daemon.cli.main:main`)
- **Database Default:** Local embedded SQLite (`<data_dir>/veltrix.db`) + DuckDB/Parquet analytical lakehouse (`<data_dir>/lakehouse/`) at strictly **₹0** local operating cost; optional external PostgreSQL runtime via `VELTRIX_DATABASE_URL` + `VELTRIX_AUTH_DATABASE_URL`
- **Cross-Platform Status:** Because Veltrix ships as `py3-none-any` and depends solely on pure-Python packages plus standard cross-platform wheels (`duckdb`, `pyarrow`, `cryptography`, `argon2-cffi`, `psycopg`), Linux/macOS wheel installation is architecturally supported, though clean-machine execution in this workstream was verified only on Windows 11.

### Persistent Data & Upgrade/Removal Boundary
- **Default relative paths (development/legacy compatibility):** `data/`, `data/veltrix.db`, `data/lakehouse/`, `daemon.pid`
- **Recommended clean-install isolation:** Always configure `VELTRIX_DATA_DIR` or pass `--data-dir <persistent_path>` (and optional `--sqlite-path`, `--backup-dir`) so persistent state lives outside any temporary or working directory. Passing `--data-dir` overrides `data_dir`, `sqlite_path`, `lakehouse_dir`, and `pid_file` coherently while preserving all other `Settings` fields.
- **Uninstall guarantee:** Uninstalling the Python package (`pip uninstall -y veltrix`) removes only installed package binaries/entry points in `site-packages`/`Scripts/` and leaves `<data_dir>` (SQLite database, Parquet lakehouse, raw vault, backups, and restored directories) intact.

---

## 2. Verified Defects Fixed

1. **Missing SQLite & PostgreSQL migrations and frontend assets in wheel (`pyproject.toml`):**
   - Added `[tool.setuptools] include-package-data = true` and `[tool.setuptools.package-data]` for `veltrix_daemon`: `storage/migrations/*.sql`, `storage/migrations/postgres/*.sql`, `frontend_dist/*`, and `frontend_dist/**/*`.
2. **Monorepo-only SPA asset resolution (`packages/daemon/src/veltrix_daemon/app.py`):**
   - Added `_resolve_frontend_dist(settings)` with precedence: `settings.frontend_dist_dir` override → packaged `veltrix_daemon/frontend_dist` inside the installed wheel → monorepo `packages/frontend/dist` fallback, plus resolved-path containment checking (`is_relative_to`) in `spa_404_fallback`.
   - Added optional `frontend_dist_dir` field to `Settings` in `packages/daemon/src/veltrix_daemon/config.py`.
3. **CLI `--data-dir` / `--sqlite-path` override dropping settings and forcing reload (`cli/main.py`, `cli/handlers.py`):**
   - Replaced partial `Settings(...)` reconstruction in `cli/main.py` with `settings.model_copy(update={...})` so `lakehouse_dir`, `host`, `port`, `allowed_ingress_hosts`, database URLs, and security config stay intact.
   - Changed `handle_serve` so `reload` defaults to `False` even when `VELTRIX_ENV=development` (enabled only via explicit `--reload`); passes `create_app(settings)` directly to `uvicorn.run` when `reload=False`, and syncs `VELTRIX_*` env vars + clears `get_settings` cache when `--reload` is explicitly requested.
   - Added explicit `Configuration error:` handling for `get_settings()` in `cli/main.py` while letting `--version` succeed cleanly even before production secrets are configured.
4. **Schema mismatches & empty-DB side effects in CLI commands (`cli/handlers.py`, `lifecycle.py`):**
   - Fixed `handle_db` (`status`) to query `SELECT version, name FROM schema_migrations ORDER BY version ASC` instead of nonexistent column `filename`.
   - Extracted shared idempotent `ensure_sqlite_bootstrap(db_provider, settings)` in `lifecycle.py` and called it during both `veltrix db init` and daemon startup so CLI workflows (`veltrix ingest run`, `spend`, etc.) succeed immediately after `db init`.
   - Fixed `handle_ingest` (`list`) to query `row_count, raw_byte_size` (matching `002_ms03_storage_and_ingestion.sql` instead of nonexistent `total_records, file_size_bytes`).
   - Guarded read-only `info`, `status`/`health`, and `db status` commands against creating empty SQLite files before `veltrix db init`; added `db.close()` cleanup across handlers; suppressed ANSI headers when `--json` is requested in `handle_ingest` and `handle_spend`.
5. **Exposed isolated backup restore command (`cli/parser.py`, `cli/handlers.py`):**
   - Added `restore` subaction and `--restore-dir` flag to `veltrix backup` wrapping `BackupManager.restore_backup(...)`, including live-data overwrite protection (`BackupRestoreError`).
6. **Reproducible wheel build pipeline (`scripts/build_distribution.py`, `.gitignore`):**
   - Added `scripts/build_distribution.py` to build `packages/frontend`, mirror `packages/frontend/dist` into `packages/daemon/src/veltrix_daemon/frontend_dist` (gitignored cleanly alongside `packages/frontend/dist/`), build wheel + sdist, and verify all `.sql` migrations and SPA assets inside the produced `.whl`.

---

## 3. Clean-Machine Build, Install & Operations Runbook

### A. Build Distribution Artifacts (Build Machine)
```powershell
python scripts/build_distribution.py --output-dir .\dist
```
Produces:
- `dist\veltrix-0.1.0-py3-none-any.whl`
- `dist\veltrix-0.1.0.tar.gz`

### B. Clean Installation (Target Windows 10/11 Machine with Python 3.12+)
```powershell
mkdir C:\veltrix-runtime
cd C:\veltrix-runtime
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install <path-to>\veltrix-0.1.0-py3-none-any.whl
```

### C. Initialization & Verification
```powershell
$env:VELTRIX_DATA_DIR = "C:\veltrix-data"
.\.venv\Scripts\veltrix.exe --version
.\.venv\Scripts\veltrix.exe info
.\.venv\Scripts\veltrix.exe db init
.\.venv\Scripts\veltrix.exe db status
.\.venv\Scripts\veltrix.exe status
```

### D. Running in Production Mode (`VELTRIX_ENV=production`)
When setting `VELTRIX_ENV=production`, strong non-default secrets (`>= 32` characters for `VELTRIX_MASTER_KEY_SECRET`, non-default `VELTRIX_JWT_SECRET`) are mandatory and enforced fail-closed by `Settings`:
```powershell
$env:VELTRIX_ENV = "production"
$env:VELTRIX_MASTER_KEY_SECRET = [System.Guid]::NewGuid().ToString("N")
$env:VELTRIX_JWT_SECRET = [System.Guid]::NewGuid().ToString("N")
.\.venv\Scripts\veltrix.exe serve --data-dir C:\veltrix-data --host 127.0.0.1 --port 8000
```
Access the UI at `http://127.0.0.1:8000/`, health probe at `/healthz`, readiness probe at `/readyz`.

### E. Ingestion, Backup, Verify, and Isolated Restore
```powershell
.\.venv\Scripts\veltrix.exe ingest run --data-dir C:\veltrix-data --file .\usage.csv
.\.venv\Scripts\veltrix.exe ingest list --data-dir C:\veltrix-data
.\.venv\Scripts\veltrix.exe spend summary --data-dir C:\veltrix-data

.\.venv\Scripts\veltrix.exe backup create --data-dir C:\veltrix-data --backup-dir C:\veltrix-backups
.\.venv\Scripts\veltrix.exe backup verify --target C:\veltrix-backups\<snapshot_dir>
.\.venv\Scripts\veltrix.exe backup restore --data-dir C:\veltrix-data --target C:\veltrix-backups\<snapshot_dir> --restore-dir C:\veltrix-restored
```

### F. Clean Removal (Preserving User Data)
```powershell
.\.venv\Scripts\python.exe -m pip uninstall -y veltrix
```
`C:\veltrix-data`, `C:\veltrix-backups`, and `C:\veltrix-restored` remain intact until deleted explicitly by the administrator.

---

## 4. Verification Summary & Conditions

### Automated Quality & Regression Gates (Post-Final Edit)
- **Ruff lint:** `.venv\Scripts\ruff check packages/daemon/src scripts/build_distribution.py tests/unit/test_packaging_distribution.py` → `All checks passed!`
- **Ruff format:** `.venv\Scripts\ruff format --check packages/daemon/src scripts/build_distribution.py tests/unit/test_packaging_distribution.py` → `90 files already formatted`
- **MyPy (`strict = true`):** `.venv\Scripts\mypy packages/daemon/src scripts/build_distribution.py tests/unit/test_packaging_distribution.py` → `Success: no issues found in 90 source files`
- **Frontend tests (`vitest run`):** `Test Files 4 passed (4)`, `Tests 19 passed (19)`
- **Frontend production build (`tsc && vite build`):** Passed (`dist/index.html`, `dist/assets/index-DpC9a3UN.css`, `dist/assets/index-9u7EHymU.js`)
- **Backend tests (`.venv\Scripts\pytest -o pythonpath=. -rs`):** `792 passed, 12 skipped` (all 12 skipped cases require an external live PostgreSQL server / `VELTRIX_TEST_POSTGRES_URL`)

### Clean-Environment Isolated Validation (Post-Final Edit)
Executed inside a brand-new `C:\Python312\python.exe -m venv` outside the repository (`%TEMP%\veltrix_clean_dist_test`) with `PYTHONPATH` unset and `cwd` outside the repo:
1. Built wheel (`457,998 bytes`) and sdist (`409,434 bytes`) via `scripts/build_distribution.py`, verifying all 9 SQLite migrations, 10 PostgreSQL migrations, and `frontend_dist` SPA assets.
2. Installed `veltrix-0.1.0-py3-none-any.whl` and verified `veltrix_daemon` imported strictly from isolated `site-packages`.
3. Verified `--help`, `version --json`, `info --json`, and pre-init `db status --json` (zero premature DB file creation).
4. Ran `db init` (9 migrations + bootstrap org) and `db status`.
5. Executed CLI `ingest run`, `ingest list`, `spend summary`, `status` (`HEALTHY`), and `tui --once`.
6. Started daemon (`veltrix serve`), verified `veltrix.pid`, `/healthz`, `/readyz`, `/`, built `/assets/index-9u7EHymU.js`, SPA fallback route `/verification`, session login, `GET /api/v1/analytics/spend/daily`, and `GET /api/v1/organizations/{org_id}/savings/verifications`.
7. Stopped daemon cleanly (`CTRL_BREAK_EVENT`) and confirmed `veltrix.pid` cleanup.
8. Executed `backup create`, `backup verify`, and `backup restore` into an isolated directory (`sqlite_integrity == "ok"`).
9. Restarted daemon and verified persisted SQLite + DuckDB Lakehouse state across restart.
10. Executed `pip uninstall -y veltrix` and confirmed `veltrix.exe` removal with full preservation of persistent `appdata` and `restored` directories.

### Why Classification Is `CONDITIONALLY READY`
1. **Frontend staging required at wheel-build time:** Because `packages/daemon/src/veltrix_daemon/frontend_dist/` is gitignored as a generated artifact, maintainers must build wheels using `scripts/build_distribution.py` rather than running `python -m build` directly before staging frontend assets.
2. **OS & DB scope boundaries:** Clean-environment end-to-end validation was executed on Windows 11 with SQLite + DuckDB/Parquet; live Linux/macOS hosts and live PostgreSQL instances (`VELTRIX_TEST_POSTGRES_URL`) were not executed in this environment.
3. **Installer format:** Distribution is a standard Python wheel/sdist requiring Python 3.12+ (no standalone Windows `.msi`/`.exe` wrapper).
