# Veltrix — RC-04: Final Security, Architecture & Production-Readiness Audit

**Product:** Veltrix (`veltrix` v`0.1.0`) — Engineer Efficiency.  
**Workstream:** RC-04 Final Security, Architecture & Production-Readiness Audit  
**Audit Date:** `2026-11-30`  
**Operating Cost:** Strictly **₹0** (Local Verification Only; Zero Paid Services, Cloud Provisioning, Commits, Pushes, or Publishing)

---

## 1. Executive Verdict

- **Overall RC-04 Verdict:** **`PASS WITH LIMITATIONS`**
- **Local-First Windows 11 / Python `3.12.0` Single-Tenant SQLite Appliance:** **`PASS WITH LIMITATIONS`** — Core authentication, cryptographic envelope encryption, Parquet/DuckDB analytics, financial conservation, reconciliation, and distribution packaging pass after RC-04 remediations (`816 passed, 12 skipped` backend Pytest; `21 passed` Vitest; Vite production build; `0` Ruff errors; `0` MyPy strict errors; `0` Python CVEs; all 4 clean-install profiles passing). Named medium/low operational & UI/RBAC gaps remain open and documented explicitly below.
- **Cross-Platform Remote Runners (`ubuntu-latest`, `macos-latest`, remote `windows-latest`) & Live `postgres:16-alpine`:** **`NOT VERIFIED`** on the current uncommitted working tree (remote runs await explicit user authorization to commit and push; `12` live PostgreSQL tests skipped locally because `VELTRIX_TEST_POSTGRES_URL` is unset and port `5432` is down).

---

## 2. Scope & Environment

- **Host OS & Runtime:** Windows 11 (`AMD64`), Python `3.12.0` (`.venv`), Node.js / `npm 11.19.0`.
- **Audited Layers:**
  - Backend security, auth/session lifecycle, RBAC, secrets/crypto, rate limiting, logging, and configuration (`packages/daemon/src/veltrix_daemon/config.py`, `app.py`, `lifecycle.py`, `logging.py`, `api/dependencies.py`, `security/`, `routes/`).
  - Financial correctness, ingestion, normalization, reconciliation, DuckDB/Parquet analytics, forecasting, anomaly detection, and savings verification (`ingestion/`, `analytics/`, `resources/`, `simulation/`, `verifier/`).
  - Persistence, backup/restore, migrations, and raw vault (`storage/`).
  - Frontend SPA auth state, API client, page error boundaries, and `npm` dependencies (`packages/frontend/`).
  - Deployment manifests and CI workflows (`deploy/docker/`, `deploy/caddy/`, `deploy/systemd/`, `.github/workflows/`).

---

## 3. Git Baseline

- **Branch:** `master`
- **HEAD:** `c8e4d7933f9c5a4647ed54e87fdfcbb3e9d4591a` (`origin/master` remote ref identical)
- **Git Execution Constraint Compliance:** Zero commits, zero pushes, zero branch switches, zero destructive resets, and zero broad staging executed.

---

## 4. Security Findings (Confirmed by Direct Code Inspection)

### Fixed in RC-04
| ID | Severity | Affected File & Symbol | Finding & Impact | Verification / Fix Applied |
|---|---|---|---|---|
| **RC04-SEC-01** | **CRITICAL** | [analytics/engine.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/analytics/engine.py#L180-L275) (`CostExplorerEngine.execute_query`, `resolve_pruned_partitions`) | `dimensions` check `tag_key.isalnum() or "_" in tag_key or "-" in tag_key` allowed arbitrary DuckDB SQL injection whenever `_` or `-` appeared anywhere in `Tags.*`; `filters` had **zero** validation on `Tags.*` keys; `resolve_pruned_partitions` used string `.startswith()` prefix matching instead of `Path.is_relative_to()`. Any authenticated `READ_ONLY_VIEWER` (`COSTS_READ`) could inject DuckDB SQL. | Added strict `^[A-Za-z0-9_-]{1,64}$` `_validate_tag_key()` check for both `dimensions` and `filters`, switched to `resolved_p.is_relative_to(tenant_base)`, and added SQLi regression tests in [test_rc04_security_audit.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/tests/unit/test_rc04_security_audit.py). |
| **RC04-SEC-02** | **HIGH** | [useAuthStore.ts](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/auth/useAuthStore.ts), [App.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/App.tsx), [Login.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/pages/Login.tsx), [client.ts](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/api/client.ts) | Frontend `login()` failed open into `initializeMockSession()` (`local-session-token-v1`), `App.tsx` auto-logged in with hardcoded `Admin@Veltrix2026!`, `Login.tsx` displayed/prefilled default credentials and exposed `"Direct Local Workstation Access"`, `logout()` never called `/api/v1/auth/logout`, `window.__VELTRIX_AUTH__` leaked token state globally, and `client.ts` defaulted `currentOrgId` to a hardcoded UUID. | Removed `initializeMockSession()`, default credentials, auto-login, and `window.__VELTRIX_AUTH__`; wired `ProtectedAppShell` redirect + `restoreSession()`, wired `logout()` to revoke server sessions, enabled `withCredentials: true`, set `currentOrgId = null` until auth, and added [rc04_auth_security.test.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/test/rc04_auth_security.test.tsx). |
| **RC04-SEC-03** | **HIGH** | [routes/ingestion.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/ingestion.py#L61-L103) (`upload_billing_file`) | `await file.read()` buffered unbounded multipart uploads into RAM before `Pipeline` checked `MAX_PAYLOAD_SIZE`, ignoring `settings.max_body_size_mb` and echoing raw file-read exceptions. Also [routes/secrets.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/secrets.py#L148-L154) echoed raw rotation exceptions. | Streamed `file.read(1024 * 1024)` chunks against `settings.max_body_size_mb * 1024 * 1024` (aborting early with `413`), sanitized generic error details, and tested `413` enforcement in `test_rc04_security_audit.py`. |
| **RC04-SEC-04** | **MEDIUM** | [api/dependencies.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/api/dependencies.py#L206-L225), [routes/auth.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/auth.py#L204-L269) | `get_auth_service()` omitted `settings.session_idle_hours` and `settings.session_max_hours` (using hardcoded 8h/24h defaults); `switch_organization()` did not catch `AuthenticationRequiredError` or `AccountInactiveError` (returning HTTP `500` instead of `401`/`403`); `change_password()` left `veltrix_session` cookie intact on client. | Passed `session_idle_hours` & `session_max_hours` in `get_auth_service()`, mapped expired/inactive session errors in `switch_organization` to `401`/`403`, cleared cookie in `change_password()`, and verified via regression tests. |

### Open Security Findings
| ID | Severity | Affected File & Symbol | Finding & Impact | Recommended Action |
|---|---|---|---|---|
| **RC04-SEC-OPEN-01** | **MEDIUM** | [routes/resources.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/resources.py#L78-L318) | Write/destructive endpoints (`POST /resources`, `POST /resources/relationships`, `POST /resources/metrics/ingest`, `POST /resources/metrics/purge`) depend on `ResourcesReadDep` (`Permission.RESOURCES_READ`) instead of a write/admin permission, allowing `READ_ONLY_VIEWER` to register resources or purge 90-day metrics. | Introduce `RESOURCES_WRITE` / `RESOURCES_MANAGE` permission or restrict write/purge endpoints to `EVIDENCE_RECORD`/`ORG_ADMIN` once RBAC matrix approval is updated. |
| **RC04-SEC-OPEN-02** | **MEDIUM** | [packages/frontend/package-lock.json](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/package-lock.json) | `npm audit` reports `7` advisories (`2` critical in `vitest`/`tinypool`, `1` high in `vite`, `4` moderate in `esbuild`, `vite-node`, `react-router`, `react-router-dom`). Dev tooling (`vite`/`vitest`/`esbuild`) is build-time only; `react-router-dom` (`moderate`) ships in runtime bundle. | Schedule coordinated major-version upgrades (`vite 8`, `vitest 5`, `react-router-dom 7`). |
| **RC04-SEC-OPEN-03** | **LOW** | [routes/auth.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/auth.py) & [app.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/app.py#L127) | Cookie-authenticated mutations rely on `SameSite=Lax` without `Origin`/`Sec-Fetch-Site` CSRF validation (relevant if untrusted local services share `localhost` across ports); `app.py` falls back to `"127.0.0.1"` when `request.client` is `None`. Auth rate limiter (`AuthRateLimiter`) stores keys in unbounded dicts in memory and keys all reverse-proxied local Caddy traffic on `"127.0.0.1"`. | Enforce explicit `Origin` check on cookie-authenticated mutations without `Bearer`, fail closed when `request.client is None` in production, and bound rate-limiter maps. |

---

## 5. Financial Correctness Findings

- **Decimal & Rounding Integrity:** `PASS WITH LIMITATIONS` — Backend ingestion (`normalizer.py`), Parquet (`decimal128(18, 6)`, `decimal128(24, 12)`), Hare-Niemeyer attribution (`attribution.py`), KPIs (`kpi.py`), anomaly detection (`anomaly.py`), forecasting (`forecasting.py`), and 16-component financial bridge (`verifier/bridge.py`) execute core financial math in `Decimal` or exact `int` micro-USD (`0` MAPE usage; `0` interpolated FX; `0` LLM math). *Limitation:* Frontend `client.ts` converts serialized decimal strings with JS `parseFloat` / `Math.round(val * 1_000_000)` for chart/card rendering, which can introduce 1-micro-unit IEEE-754 rounding jitter on large currency figures; backend authoritative numbers remain exact.
- **Native Currency & CostBasis:** `PASS` — Analytics views group by `BillingCurrency`, report `MULTI` rather than summing disparate currencies, and separate `EffectiveCost` vs `BilledCost` (`CostBasis`).
- **Forecasting & Anomalies:** `PASS` — Uses Gardner-McKenzie damped trend (`phi in [0.80, 0.98]`), chronological rolling-origin backtesting (`no_future_leakage_verified`), WAPE & MASE (never MAPE), and CUSUM materiality thresholds (`classify_anomaly_severity` gates `LOW`/`MEDIUM`/`HIGH`/`CRITICAL` on both dollar materiality and statistical score).
- **Fixed in RC-04 ([RC04-FIN-01] HIGH):** [ingestion/reconciliation.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/ingestion/reconciliation.py#L132-L210) previously indexed `base_rows` via `base_index[fp] = r`, silently overwriting duplicate `RecordFingerprint` lines and breaking mathematical conservation (`is_conserved == False`). Fixed to aggregate `BilledCost` and `EffectiveCost` per fingerprint in `Decimal`; covered by `test_reconciliation_conserves_duplicate_fingerprint_rows`.

---

## 6. Architecture & Data Integrity Findings

- **Modular Monolith, SQLite WAL & DuckDB/Parquet:** `PASS` — Clean domain boundaries (`ingestion`, `analytics`, `resources`, `simulation`, `verifier`, `security`, `storage`), SQLite WAL mode & atomic migrations (`001`–`009`), DuckDB per-tenant spill directories & locks, atomic staging/rename (`retry_move_file` + `0600` POSIX permissions), and immutable raw vault with SHA-256 content addressing + ZIP-bomb decompression cap (`500 MB`).
- **Payload Ceiling Note (100 MB vs 250 MB):** `PASS WITH LIMITATIONS` — Both [config.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/config.py#L220) (`max_body_size_mb: 100`), [pipeline.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/ingestion/pipeline.py#L59) (`MAX_PAYLOAD_SIZE = 100 * 1024 * 1024`), and [Caddyfile](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/caddy/Caddyfile#L29) (`max_size 100MB`) ratify a **100 MB** payload ceiling (and `50 MB` gzip compressed / `500 MB` uncompressed ceiling), NOT 250 MB. If 250 MB uploads are operationally required, all three limits must be raised together.
- **PostgreSQL Backend:** `NOT VERIFIED` on current tree (`12` live PostgreSQL tests skipped locally; `Veltrix Live PostgreSQL Verification` run `44327044725` on historical `c8e4d793` predates MS-02–MS-11 and RC-01–RC-04).

---

## 7. API & Frontend Findings

- **Backend Trust Enforcement:** `PASS` — Frontend cannot bypass backend session authentication or cross-tenant isolation (`enforce_*_authorization` + `TenantContextDep`).
- **Open Frontend UI Integrity Gap (LOW / MEDIUM):** While MS-11 hardened `Verify.tsx` and `CommandCenter.tsx`, [Investigate.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/pages/Investigate.tsx#L82-L160), [Optimize.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/pages/Optimize.tsx#L50-L100), and [DataSources.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/pages/DataSources.tsx#L103-L110) still populate illustrative fallback arrays / static `"CONNECTED"` badge when endpoints fail or return empty.
- **XSS Protection:** `PASS` — Zero `dangerouslySetInnerHTML`/`innerHTML`/`eval` sinks found; React escaping validated by `SanitizedTag` tests.

---

## 8. Operational Readiness Findings

### Fixed in RC-04
- **RC04-OPS-01 (HIGH) — Read-Only Filesystem Startup Crash:** [config.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/config.py#L571-L580) (`derive_storage_paths`) left `pid_file` at relative `Path("daemon.pid")` in `VELTRIX_ENV=production`, causing [docker-compose.yml](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/docker/docker-compose.yml#L19) (`read_only: true`) and [veltrix.service](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/systemd/veltrix.service#L23) (`ProtectSystem=strict`) to crash on startup unless `VELTRIX_PID_FILE` was manually set. Fixed by deriving `pid_file = data_dir / "daemon.pid"` whenever `data_dir != Path("data")`.
- **RC04-OPS-02 (MEDIUM) — Container Lockfile Hash Verification & SPA Dist Discovery:** [Dockerfile](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/docker/Dockerfile#L31-L60) now enforces `pip install --no-cache-dir --require-hashes -r requirements-prod.lock` and sets `VELTRIX_FRONTEND_DIST_DIR=/app/packages/frontend/dist` so non-editable installs serve the compiled SPA.

### Open Operational Findings
- **RC04-OPS-OPEN-01 (HIGH) — Caddy CSP Header Conflict for Same-Origin SPA:** [Caddyfile](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/caddy/Caddyfile#L22) sets `Content-Security-Policy "default-src 'none'; frame-ancestors 'none';"`, which blocks the embedded React SPA when Caddy fronts both API and UI on the same domain (safe only when SPA is hosted on a separate origin `VELTRIX_FRONTEND_ORIGIN`).
- **RC04-OPS-OPEN-02 (LOW) — Production Documentation Completeness:** [docs/deployment/VELTRIX_FREE_CLOUD_FEASIBILITY_AUDIT.md](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/docs/deployment/VELTRIX_FREE_CLOUD_FEASIBILITY_AUDIT.md) covers free-tier topology, and [scripts/backup_runner.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/scripts/backup_runner.py) implements backup/verify/restore, while Docker/Caddy/PostgreSQL upgrade runbooks remain split across milestone docs rather than one unified operator runbook.

---

## 9. Remediation Details

Modified and added files in RC-04:
- [analytics/engine.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/analytics/engine.py) — Strict `Tags.*` regex validation + `is_relative_to()` containment.
- [ingestion/reconciliation.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/ingestion/reconciliation.py) — Duplicate fingerprint aggregation conserving exact totals.
- [routes/ingestion.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/ingestion.py) & [routes/secrets.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/secrets.py) — Streaming `max_body_size_mb` upload cap + sanitized 400/500 errors.
- [config.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/config.py), [api/dependencies.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/api/dependencies.py), [routes/auth.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/routes/auth.py) — `pid_file` inside `data_dir`, session timeout wiring, `switch-org` `401`/`403` error handling, `change-password` cookie clearing.
- [deploy/docker/Dockerfile](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/docker/Dockerfile) — `--require-hashes` + `VELTRIX_FRONTEND_DIST_DIR`.
- [packages/frontend/src/auth/useAuthStore.ts](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/auth/useAuthStore.ts), [App.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/App.tsx), [Login.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/pages/Login.tsx), [client.ts](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/api/client.ts) — Fail-closed auth state & removal of mock fallback / hardcoded credentials.
- Regression suites: [test_rc04_security_audit.py](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/tests/unit/test_rc04_security_audit.py), [rc04_auth_security.test.tsx](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/test/rc04_auth_security.test.tsx).

---

## 10. Tests & Verification Evidence (Executed Post-Final-Edit)

- **Ruff Lint (`packages tests scripts/build_distribution.py scripts/verify_cross_platform_dist.py`):** **PASS** (`All checks passed!`)
- **Ruff Format Check:** **PASS** (`191 files already formatted`)
- **MyPy Strict:** **PASS** (`Success: no issues found in 95 source files`)
- **Full Backend Pytest (`.venv\Scripts\pytest -o pythonpath=. -rs`):** **PASS WITH LIMITATIONS** — **`816 passed, 12 skipped, 2 warnings in 154.11s`** (`12` skipped live PostgreSQL cases due to unset `VELTRIX_TEST_POSTGRES_URL` / port `5432` down)
- **Frontend Vitest (`npm.cmd --prefix packages/frontend test`):** **PASS** (`5` test files, **`21 passed` in `3.16s`**)
- **Frontend TypeScript + Vite Production Build (`npm.cmd --prefix packages/frontend run build`):** **PASS** (`dist/index.html`, CSS `26.01 kB`, JS `395.26 kB`, built in `15.68s`)
- **Python Dependency Vulnerability Audit (`python -m pip_audit --local --format=json`):** **PASS** (`90` `.venv` dependencies, `0` CVEs; only local editable `veltrix` skipped)
- **Python License Audit (`python -m piplicenses --fail-on="GPL;AGPL;SSPL" --summary`):** **PASS** (`0` GPL/AGPL/SSPL; `3` `LGPL-3.0-only` isolated to optional PostgreSQL extras)
- **Frontend `npm audit --json`:** **FAIL / OPEN** (`7` advisories: `2` critical `vitest`/`tinypool`, `1` high `vite`, `4` moderate `esbuild`/`vite-node`/`react-router`/`react-router-dom`)
- **Clean Distribution Build & Cross-Platform Verifier (`build_distribution.py --skip-frontend` + `verify_cross_platform_dist.py --include-extras`):** **PASS** (`veltrix-0.1.0-py3-none-any.whl` `459,289` B SHA-256 `0f12c6aa24151c18964fb311da13ce01f8b7205698ab75b968cd66f1df6573d0`, `veltrix-0.1.0.tar.gz` `403,615` B SHA-256 `99a6d503e5bf7e29f46601c8e63b8ccb60b96675140381a17ed9c6e0d41e02b0`; all 4 isolated profiles `sqlite_wheel`, `sqlite_sdist`, `postgres-extra`, `dev-extra` returned `PASSED`).

---

## 11. Remaining Risks & Limitations

1. Linux (`ubuntu-latest`), macOS (`macos-latest`), remote `windows-latest`, and live PostgreSQL 16 verification have not executed against the current working tree.
2. Docker / Caddy deployment manifests were verified by static inspection and unit tests only; no Docker daemon build/run occurred on this host.
3. `routes/resources.py` write/purge routes remain accessible to `Permission.RESOURCES_READ` (`READ_ONLY_VIEWER`), and `Investigate.tsx`/`Optimize.tsx`/`DataSources.tsx` retain mock fallback arrays on error.
4. `npm audit` reports unresolved advisories requiring major-version upgrades (`vite`/`vitest`/`react-router-dom`).

---

## 12. Explicit Release Blockers

- **Multi-Tenant / Public Internet Deployment Blockers:**
  1. Unverified current-tree execution on `ubuntu-latest`, `macos-latest`, and live PostgreSQL 16 (`NOT VERIFIED`).
  2. `RC04-SEC-OPEN-01` (`RESOURCES_READ` RBAC on resource write/purge routes) for multi-user environments with `READ_ONLY_VIEWER` accounts.
  3. `RC04-OPS-OPEN-01` (`Caddyfile` `default-src 'none'` CSP conflict) if deploying Caddy in front of the packaged SPA on a single domain.
- **Local Single-User Windows 11 / SQLite Appliance:** Zero critical blockers remain after RC-04 remediations (**`PASS WITH LIMITATIONS`**).

---

## 13. Final Qualification Matrix

| Domain / Target | Verdict | Basis |
|---|---|---|
| Security Core & Auth / Session Lifecycle | **PASS WITH LIMITATIONS** | SQLi & fail-closed UI auth fixed; `RESOURCES_READ` write-route RBAC & CSRF `Origin` hardening open |
| Financial Engine & Reconciliation | **PASS WITH LIMITATIONS** | Duplicate-fingerprint conservation fixed; frontend float display conversion low-impact |
| Architecture, SQLite, DuckDB & Vault | **PASS** | Atomic migrations/vault/backups, partition pruning & bounded chunked uploads verified |
| Windows 11 / Python 3.12 Local Appliance | **PASS WITH LIMITATIONS** | `816` backend + `21` frontend + clean 4-profile dist install passing; `npm audit` dev/router advisories open |
| Linux (`ubuntu-latest`) | **NOT VERIFIED** | Pending authorized commit & push to run `ci.yml` |
| macOS (`macos-latest`) | **NOT VERIFIED** | Pending authorized commit & push to run `ci.yml` |
| Live PostgreSQL 16 (`postgres:16-alpine`) | **NOT VERIFIED** | `12` live tests skipped locally; pending authorized push to run `postgres-integration.yml` |
