# Veltrix — Release Candidate Qualification Report

**Product:** Veltrix (`veltrix` v`0.1.0`) — Engineer Efficiency.  
**Workstream:** Release Candidate Qualification (Post-Roadmap Release Engineering)  
**Repository Baseline:** Branch `master`, HEAD `c8e4d7933f9c5a4647ed54e87fdfcbb3e9d4591a`  
**Operating Cost:** Strictly **₹0** (Local-First Architecture; Zero Paid Services/Cloud Resources)  
**Qualification Verdict:** **CONDITIONALLY QUALIFIED**  

> **Summary Verdict:** Core packaging, independent wheel and source distribution (`sdist`) clean-environment installations, representative end-to-end workflows, production security configuration enforcement, extracted package reproducibility, and automated test/type/lint gates all pass on Windows 11 / Python 3.12.0 with embedded SQLite + DuckDB/Parquet. Verdict is **CONDITIONALLY QUALIFIED** rather than **QUALIFIED** because raw compressed archive SHA-256 hashes vary with build header timestamps (`SOURCE_DATE_EPOCH` unset, though extracted contents are 100% identical), clean-machine validation ran only on Windows 11 (Linux/macOS unverified here), and 12 live PostgreSQL tests remain skipped without `VELTRIX_TEST_POSTGRES_URL`.

---

## 1. Wheel Installation Evidence (Previously Established Baseline)

The Windows 11 / Python 3.12 wheel distribution readiness baseline is documented in [LOCAL_DISTRIBUTION_READINESS.md](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/docs/release/LOCAL_DISTRIBUTION_READINESS.md) and covered:
- Clean virtualenv installation of `veltrix-0.1.0-py3-none-any.whl` outside the repository.
- Non-repo CWD execution of CLI lifecycle (`--help`, `version`, `info`, `db init`, `db status`, `ingest run`, `ingest list`, `spend summary`, `status`, `tui --once`).
- Live daemon startup (`/healthz`, `/readyz`, SPA serving at `/` & `/assets/*.js`, cookie session auth, analytics & savings endpoints, graceful `CTRL_BREAK_EVENT` shutdown removing `veltrix.pid`, second startup data persistence, backup `create`/`verify`/`restore`, and clean `pip uninstall -y veltrix` preserving user data).

---

## 2. Independent Source Distribution (`sdist`) Clean-Install Evidence

Validated against `veltrix-0.1.0.tar.gz` (`Build A`) inside a brand-new isolated Python 3.12.0 virtual environment (`%TEMP%\veltrix_sdist_rc_test\venv`) outside the repository, with `PYTHONPATH` unset and `cwd` set outside the workspace (`%TEMP%\veltrix_sdist_rc_test\work`):

1. **Build & PEP 517 Wheel Compilation from `sdist`:**
   ```powershell
   & C:\Python312\python.exe -m venv "$env:TEMP\veltrix_sdist_rc_test\venv"
   & "$env:TEMP\veltrix_sdist_rc_test\venv\Scripts\python.exe" -m pip install --upgrade pip
   & "$env:TEMP\veltrix_sdist_rc_test\venv\Scripts\python.exe" -m pip install "$env:TEMP\veltrix_rc_build_a\veltrix-0.1.0.tar.gz"
   ```
   - `pip` resolved PEP 517 build dependencies cleanly, compiled a `457,995`-byte wheel from `veltrix-0.1.0.tar.gz`, and installed `veltrix-0.1.0` plus all runtime dependencies.
2. **Import Path & Entry Point Isolation:**
   - `veltrix_daemon.__file__` resolved to `C:\Users\Admin\AppData\Local\Temp\veltrix_sdist_rc_test\venv\Lib\site-packages\veltrix_daemon\__init__.py` (no repository fallback).
   - Console entry point verified at `C:\Users\Admin\AppData\Local\Temp\veltrix_sdist_rc_test\venv\Scripts\veltrix.exe`.
3. **CLI Lifecycle & Representative Workflow (`cwd=%TEMP%\veltrix_sdist_rc_test\work`):**
   - `veltrix --help`, `veltrix --version --json`, `veltrix version --json`, and read-only `veltrix info --data-dir ... --json` all passed without creating premature SQLite files.
   - `veltrix db init --data-dir ... --json` applied 9 SQLite migrations and bootstrapped `org_id=d66f367a-85a6-47b6-a06b-d9e272e6d67c`; `veltrix db status` confirmed `applied_migrations_count == 9`.
   - `veltrix ingest run` ingested synthetic FOCUS 1.2 CSV (`1` row, `Virtual Server for VPC`, billed cost `140.000000`, effective cost `126.000000`).
   - `veltrix spend summary --json` returned verified DuckDB spend aggregation (`140.000000`).
4. **Daemon Startup, Packaged Frontend SPA & Clean Shutdown:**
   - `veltrix serve --data-dir ... --host 127.0.0.1 --port 55778` acquired `veltrix.pid`, passed `/healthz` (`200`) and `/readyz` (`200`, `status="ready"`).
   - `GET /` served packaged HTML (`200`) referencing `/assets/index-9u7EHymU.js`, and `GET /assets/index-9u7EHymU.js` returned the compiled JS bundle (`200`).
   - Graceful `CTRL_BREAK_EVENT` termination exited cleanly and removed `veltrix.pid`.

---

## 3. Production Configuration Safety Verification

Verified in [tests/unit/test_release_candidate_qualification.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/tests/unit/test_release_candidate_qualification.py) against existing enforcement in [config.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/config.py#L580-L669) and [cli/main.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/cli/main.py#L35-L58) using disposable test-only values:

| Control Tested | Expected Behavior | Verified Outcome |
|---|---|---|
| Missing `VELTRIX_MASTER_KEY_SECRET` in `production` | Fail closed; reject dev default | Raises `ValueError` & CLI `EXIT_ERROR`; dev default not leaked |
| Weak `VELTRIX_MASTER_KEY_SECRET` (`<32` chars) | Fail closed; never echo value | Raises `ValueError`; secret absent from exception, logs, stdout/stderr |
| Missing/weak `VELTRIX_JWT_SECRET` in `production` | Fail closed; never echo value | Raises `ValueError` & CLI `EXIT_ERROR`; secret absent from logs/CLI output |
| Default/weak `VELTRIX_BOOTSTRAP_ADMIN_PASSWORD` (`<12` chars) | Fail closed; never echo value | Raises `ValueError`; password absent from logs |
| Corrupted config (`VELTRIX_PORT=not_an_integer`) in `production` | Fail closed in `load_settings_safe()` | Raises `ValidationError`; never falls back to development defaults |
| Valid disposable secrets (`>=32` char keys, strong password) | Startup permitted; zero secret leakage | `db init`, `info`, `status`, `/healthz`, `/readyz` (`environment="production"`) succeed; secrets absent from CLI, HTTP probes, and `DEBUG` logs |
| Safe commands without prod secrets (`VELTRIX_ENV=production`) | `--version`, `version`, `--help` usable; runtime commands rejected | `--version --json`, `version --json`, `--help` return `EXIT_SUCCESS`; `info` and `serve` fail with `Configuration error:` (`EXIT_ERROR`) |

---

## 4. Build Reproducibility, Package Contents & Artifact Integrity

Two independent clean builds (`Build A` and `Build B`) were executed sequentially via:
```powershell
.venv\Scripts\python scripts/build_distribution.py --output-dir <temp_dir>
```

### Artifact SHA-256 Hashes (Final Verified Source State)

| Build | Artifact | Size (bytes) | SHA-256 |
|---|---|---|---|
| Build A | `veltrix-0.1.0-py3-none-any.whl` | `457,995` | `055b512ac07b239fa5051fa9d35517db1ee9885a79b29300f0ce9a66404d91ed` |
| Build B | `veltrix-0.1.0-py3-none-any.whl` | `457,995` | `bb5dfc715645a2ff91e2c6e3b4dcb4c6bcda4b44d9ff664fb34795c0d513b7ed` |
| Build A | `veltrix-0.1.0.tar.gz` | `409,461` | `0bfb46cef0246608f010643ec61a48c5b97bccb4298ed72beb0793de4d7a7d41` |
| Build B | `veltrix-0.1.0.tar.gz` | `409,448` | `76ce5f3990d2a7109b9557d962a7d099ce00ab13d41b0a87955c9efb9e81683e` |

### Reproducibility & Integrity Findings
- **Frontend build ordering:** `scripts/build_distribution.py` executes `npm run build` (`tsc && vite build`), mirrors `packages/frontend/dist` into `packages/daemon/src/veltrix_daemon/frontend_dist`, runs `python -m build`, and validates required package data in the resulting wheel.
- **Extracted-content determinism vs. archive header timestamps:**
  - Wheel member comparison: `117` files in Build A vs. `117` files in Build B — **`wheel_extracted_equal = True`** (every extracted file inside both wheels has identical SHA-256 bytes).
  - Source archive member comparison: `122` files in Build A vs. `122` files in Build B — **`sdist_extracted_equal = True`** (every extracted file inside both tarballs has identical SHA-256 bytes).
  - Compressed archive SHA-256 hashes differ solely because ZIP DOS modification timestamps and tar/gzip mtime headers reflect build execution time (`SOURCE_DATE_EPOCH` was not pinned).
- **Required assets verified in both wheel and sdist:**
  - Frontend SPA assets (`4` files): `index.html`, `favicon.svg`, `assets/index-9u7EHymU.js`, `assets/index-DpC9a3UN.css`.
  - SQL migrations (`19` files): `9` SQLite (`001`–`009`) + `10` PostgreSQL (`U001`–`U005`, `V001`–`V005`).
- **Contamination & leakage audit:**
  - Forbidden paths (`.env`, `.pem`, `.key`, `.crt`, `.db`, `.sqlite`, `.sqlite3`, `.parquet`, `.duckdb`, `/backups/`, `/tests/`, `/.venv/`): **0 found**.
  - Developer workspace path strings (`MHT CET`, `C:\Users\Admin`, `C:/Users/Admin`) inside packaged files and metadata: **0 found**.

---

## 5. Package Metadata & Dependencies

Inspected directly from `veltrix-0.1.0.dist-info/METADATA` and `entry_points.txt`:

- **Name / Version:** `veltrix` / `0.1.0` (`Metadata-Version: 2.4`)
- **Python Constraint:** `Requires-Python: >=3.12`
- **License Metadata:** `License-Expression: MIT`, `License-File: LICENSE`
- **Entry Point (`console_scripts`):** `veltrix = veltrix_daemon.cli.main:main`
- **Runtime Dependencies (`11` declared in `Requires-Dist`):**
  - `fastapi>=0.134.0,<1.0.0`
  - `uvicorn[standard]>=0.30.0,<1.0.0`
  - `pydantic>=2.9.0,<3.0.0`
  - `pydantic-settings>=2.4.0,<3.0.0`
  - `httpx>=0.27.0,<1.0.0`
  - `argon2-cffi>=23.1.0`
  - `cryptography>=42.0.0`
  - `pyarrow>=16.0.0`
  - `duckdb>=1.0.0,<2.0.0`
  - `python-multipart>=0.0.9`
  - `psycopg[binary,pool]>=3.2.0,<4.0.0`
- **Optional Dependencies (`Provides-Extra: dev`):**
  - Test/quality/audit tooling only: `pytest>=9.0.3,<10.0.0`, `pytest-asyncio>=1.3.0,<2.0.0`, `ruff>=0.4.0`, `mypy>=1.10.0`, `pip-audit>=2.7.0`, `pip-licenses>=4.4.0`, `pip-tools>=7.4.0`.
- **Observed Metadata / Dependency Gaps:**
  1. Runtime dependencies in `pyproject.toml` use version bounds rather than exact hash-locked pins (4 runtime packages — `argon2-cffi`, `cryptography`, `pyarrow`, `python-multipart` — omit an upper major bound), so standard `pip install` resolves latest compatible PyPI releases unless operators apply `requirements-prod.lock` separately.
  2. `psycopg[binary,pool]` is an unconditional runtime requirement even for SQLite-only local workstation deployments.
  3. `README.md` embedded as `METADATA` long description still summarizes early MS-01/MS-01.2 status notes rather than the full MS-10 operator workstation feature set.
  4. Vulnerability scanning (`pip-audit`) was not re-run in this qualification pass against the newly resolved PyPI transitive versions installed during sdist/wheel tests.

---

## 6. Final Regression Gates

All gates ran after the final edit to `packages/daemon/src/veltrix_daemon/cli/main.py` and `tests/unit/test_release_candidate_qualification.py`:

| Check | Exact Command | Result |
|---|---|---|
| Ruff lint | `.venv\Scripts\ruff check packages/daemon/src scripts/build_distribution.py tests/unit/test_packaging_distribution.py tests/unit/test_release_candidate_qualification.py` | **Passed** (`All checks passed!`) |
| Ruff format | `.venv\Scripts\ruff format --check packages/daemon/src scripts/build_distribution.py tests/unit/test_packaging_distribution.py tests/unit/test_release_candidate_qualification.py` | **Passed** (`91 files already formatted`) |
| MyPy strict | `.venv\Scripts\mypy packages/daemon/src scripts/build_distribution.py tests/unit/test_packaging_distribution.py tests/unit/test_release_candidate_qualification.py` | **Passed** (`Success: no issues found in 91 source files`) |
| Frontend Vitest | `npm.cmd --prefix packages/frontend test` | **Passed** (`4` files, `19` tests passed) |
| Frontend Vite build | `npm.cmd --prefix packages/frontend run build` | **Passed** (`dist/index.html`, CSS, JS generated) |
| Backend Pytest suite | `.venv\Scripts\pytest -o pythonpath=. -rs` | **799 passed, 12 skipped** (`128.85s`) |

**Skipped Test Accounting (`12` total):**
- `4` tests in `tests/integration/test_live_a3_verification.py`: `VELTRIX_TEST_POSTGRES_URL not set`.
- `3` tests in `tests/integration/test_postgres_connection_integration.py`: `VELTRIX_TEST_POSTGRES_URL not set`.
- `4` tests in `tests/integration/test_postgres_migrations_integration.py`: `VELTRIX_TEST_POSTGRES_URL not set`.
- `1` test in `tests/unit/test_postgres_v005_migration.py`: Live PostgreSQL database unavailable on port `5432`.

---

## 7. Known Limitations

1. **Platform coverage:** End-to-end clean-environment validation for both wheel and `sdist` ran on Windows 11 (`x86_64`, Python `3.12.0`). Clean-machine execution on Linux and macOS hosts was not verified in this environment.
2. **PostgreSQL live verification:** All PostgreSQL migrations and RLS policies remain gated by external PostgreSQL availability (`12` integration/live tests skipped).
3. **Byte-for-byte archive determinism:** Extracted trees inside `.whl` (`117` files) and `.tar.gz` (`122` files) are 100% reproducible, while raw compressed archive bytes depend on build-time file mtimes unless `SOURCE_DATE_EPOCH` is set.
4. **SPA staging workflow:** `packages/daemon/src/veltrix_daemon/frontend_dist/` is gitignored as a build artifact; package builds must be invoked through `scripts/build_distribution.py` (or after syncing `packages/frontend/dist`) so the frontend SPA is bundled into wheels and sdists.
