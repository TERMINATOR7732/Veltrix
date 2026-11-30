# VELTRIX — POST-BROWSER-QA INTEGRITY AUDIT REPORT
## Evidence-Driven Verification, Mathematical Traceability & Multi-Tenant Security Audit

**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  
**Target Root:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix`  
**Execution Environment:** Windows 11 Pro, Python 3.12.0 (`.\.venv\Scripts\python.exe`), Node.js 24.21.0  
**Browser Engine:** Chromium / Microsoft Edge 142 (`msedge.exe`) via `puppeteer-core` v23.6.0  
**Baseline Git Commit:** `92081a5940fa3939007a7408da57bea2131b0054` (Preserved intact; 0 staged, 0 committed)  
**Budget Expenditure:** Strictly ₹0 (Local-First Synthetic Artifacts, Zero Paid External Cloud APIs)  
**Audit Date:** November 10, 2026  

---

## 1. Executive Verdict

**Integrity Audit Verdict: CONDITIONAL PASS (HIGH-INTEGRITY CORE / 2 REPRESENATION DEFECTS FLAGGED)**

| Audit Domain | Verdict | Summary |
|---|:---:|---|
| **1. Browser QA Evidence Authenticity** | **PASS** | Edge Chromium browser automation executed against live backend; 0 unhandled console/network errors; real screenshots verified. Evidence traceability gap identified regarding programmatic simulation API calls. |
| **2. Simulation Mathematical Correctness** | **PASS** | Physical invariants ($H \ge 25\%$, OOM rejection, peak saturation) and counterfactual determinism mathematically verified. The $72.00/mo savings constant was traced to QA script DTO parameterization, not engine computation. |
| **3. Synthetic Savings Verification Isolation** | **PASS (Backend) / FAIL (UI)** | Backend verifier enforces cryptographic ledger isolation and strict SCM/DiD gating. However, `Verify.tsx` displays hardcoded certificate data due to absence of a verification list endpoint. |
| **4. Authentication & Tenant Isolation** | **PASS** | Strict server-side RBAC and tenant matching enforced (403 Forbidden on mismatch/spoofing). In-memory token management with Argon2id session verification. |
| **5. Daemon Lifecycle & Windows Reliability** | **PASS** | Windows `GetExitCodeProcess` stale lockfile recovery verified. Duplicate daemon prevention confirmed. Graceful shutdown releases PID lock safely. |

---

## 2. Browser Evidence Authenticity Matrix

The browser QA runner (`packages/frontend/scripts/run_browser_qa.mjs`), results (`docs/milestones/browser_qa_results.json`), and screenshots were audited for execution authenticity and traceability:

| Claim | Evidence File / Code Location | Independently Reproducible? | Verdict | Audit Notes |
|---|---|:---:|:---:|---|
| **Automation Tool & Browser Executable** | `run_browser_qa.mjs:9,30-35` | **YES** | **PASS** | Microsoft Edge 142.0.3595.65 launched via `puppeteer-core` with `--no-sandbox` flags. |
| **Live Local Navigation** | `run_browser_qa.mjs:10,28` | **YES** | **PASS** | Automated sessions navigated directly to `http://127.0.0.1:8000`. |
| **Workstation Authentication** | `run_browser_qa.mjs:87-121`<br>`Login.tsx:13-35` | **YES** | **PASS** | Successfully logged in via `/api/v1/auth/login` acquiring legitimate Argon2id session token. |
| **Six Workflows Visited** | `run_browser_qa.mjs:127,154,185,210,285,304` | **YES** | **PASS** | All 6 primary routes (`/overview`, `/investigate`, `/optimize`, `/simulate`, `/verify`, `/datasources`) visited. |
| **Interaction Execution** | `run_browser_qa.mjs:98,161,215,310` | **YES** | **PASS** | DOM queries, buttons, and state interactions executed. |
| **Simulation Invocation Traceability** | `run_browser_qa.mjs:215-248` | **YES** | **PASS (API) / GAP (UI)** | Runs 1–5 were invoked via `page.evaluate()` calling the backend endpoint `/api/v1/organizations/.../compute` rather than typing into UI input fields. |
| **Screenshots Captured Post-Load** | `run_browser_qa.mjs:17-24`<br>`docs/screenshots/` | **YES** | **PASS** | All 10 screenshots captured after `domcontentloaded` and 3000ms render settling delay. |
| **Responsive Viewports Tested** | `run_browser_qa.mjs:320-350` | **YES** | **PASS** | Edge viewport re-dimensioned to 1280×800, 768×1024, and 390×844 with visual proof. |
| **Zero Console / Network Errors** | `browser_qa_results.json:219-220` | **YES** | **PASS** | Captured error arrays `consoleErrors: []` and `networkErrors: []` verified against browser listener events. |

---

## 3. Simulation Formula & Savings Discrepancy Analysis

### 3.1 Mathematical Foundation
In accordance with MS-08 specification (`VELTRIX-SPEC-RES-05`):
- **CPU Demand**: $D_{\text{CPU}}(t) = u_{\text{actual,CPU}}(t) \cdot C_{\text{current,CPU}} \cdot \lambda$
- **RAM Demand**: $D_{\text{MEM}}(t) = u_{\text{actual,MEM}}(t) \cdot C_{\text{current,MEM}} \cdot \lambda$
- **Simulated Utilization**: $u_{\text{sim,CPU}}(t) = D_{\text{CPU}}(t) / C_{\text{prop,CPU}}$ and $u_{\text{sim,MEM}}(t) = D_{\text{MEM}}(t) / C_{\text{prop,MEM}}$
- **Bottleneck Peak**: $u_{\text{peak}} = \max_t (\max(u_{\text{sim,CPU}}(t), u_{\text{sim,MEM}}(t)))$
- **Headroom Fraction**: $H = 1.0 - u_{\text{peak}}$ (Mandatory safety buffer: $H \ge 0.25$)
- **Memory Invariant**: If any $u_{\text{sim,MEM}}(t) > 1.0$, `oom_violation = True` and candidate is strictly rejected.
- **Financial Impact**: $S_{\text{monthly}} = C_{\text{current}} - C_{\text{proposed}}$

### 3.2 Investigation of the \$72.00/mo Savings Invariant
The browser QA report recorded \$72.00/month savings across Runs 1, 3, and 4 despite different memory and surge inputs. The audit traced the calculation step-by-step:

```
[UI Input / Test Runner] 
       │
       ▼ (run_browser_qa.mjs line 239)
       proposed_monthly_cost = String(proposed_vcpus * 18.0)
       current_monthly_cost  = '144.00'
       │
       ▼ (API Request DTO: RunComputeSimulationRequest)
       current_monthly_cost: Decimal("144.00")
       proposed_monthly_cost: Decimal(v * 18.0)
       │
       ▼ (Backend: CounterfactualSimulator.simulate_compute_instance)
       monthly_savings = current_monthly_cost - proposed_monthly_cost
```

#### Reproducible Mathematical Breakdown

| Run # | Baseline Specs | Candidate Specs | Surge ($\lambda$) | DTO `current_cost` | DTO `proposed_cost` | Expected Engine Savings | Actual Engine Output | Safety Grade | Invariant Reason |
|---|---|---|:---:|---|---|---|---|:---:|---|
| **Run 1** | 8 vCPU / 16 GiB | 4 vCPU / 8 GiB | 1.0x | \$144.00 | $4 \times \$18 = \$72.00$ | **\$72.00** | **\$72.00** | **SAFE** | $H = +30.0\% \ge 25\%$, No OOM |
| **Run 2** | 8 vCPU / 16 GiB | 2 vCPU / 8 GiB | 1.0x | \$144.00 | $2 \times \$18 = \$36.00$ | **\$108.00** | **\$108.00** | **UNSAFE** | $H = -40.0\% < 25\%$ (Deficit) |
| **Run 3** | 8 vCPU / 16 GiB | 4 vCPU / 4 GiB | 1.0x | \$144.00 | $4 \times \$18 = \$72.00$ | **\$72.00** | **\$72.00** | **UNSAFE** | $u_{\text{sim,MEM}} = 1.16 > 1.0$ (OOM Violation) |
| **Run 4** | 8 vCPU / 16 GiB | 4 vCPU / 8 GiB | 1.5x | \$144.00 | $4 \times \$18 = \$72.00$ | **\$72.00** | **\$72.00** | **UNSAFE** | $H = -5.0\% < 25\%$ (Surge Deficit) |
| **Run 5** | 8 vCPU / 16 GiB | 4 vCPU / 8 GiB | 1.0x | \$144.00 | $4 \times \$18 = \$72.00$ | **\$72.00** | **\$72.00** | **SAFE** | Bit-for-bit identical to Run 1 |

#### Findings on Discrepancy:
1. **Mathematical Correctness**: The backend engine evaluated `current_monthly_cost - proposed_monthly_cost` with 100% precision. It does not contain an internal hardcoded price table.
2. **Surge Independence**: Surge multiplier $\lambda$ represents peak telemetry volume. It governs utilization and headroom, not provisioned cloud list prices. The monthly price of a provisioned VM does not alter because traffic increases.
3. **RAM Pricing Omission in QA Script**: In `run_browser_qa.mjs`, `proposed_monthly_cost` was calculated using a simplified formula `String(v * 18.0)`. Because $v = 4.0$ in Runs 1, 3, and 4, the test script passed \$72.00 in each request. In the actual UI (`Simulate.tsx`), memory is priced dynamically via `calcDefaultCost(cores, ram) = cores * 20.0 + ram * 2.5`.

---

## 4. Synthetic Savings Verification Isolation Findings

### 4.1 Data Ownership & Persistence
- **Storage Location**: Verification certificates are stored in SQLite table `savings_verifications`, with cryptographic blocks in `savings_ledger_events` and reconciliation in `financial_bridges`.
- **Tenant Context**: All records are strictly scoped by `organization_id TEXT NOT NULL REFERENCES organizations(id)`.
- **Multi-Tenant Protection**: Audit tested cross-tenant retrieval (`GET /api/v1/organizations/{other_org}/savings/verifications/{id}`). The backend correctly raised `HTTP 403 Forbidden: AccessDeniedError`.

### 4.2 Representation vs Backend Decoupling (Finding AUDIT-01)
- **Defect Discovered**: In `packages/frontend/src/pages/Verify.tsx` (lines 86–127), the verification certificates table displays static hardcoded entries (`verif-scm-prod-01` and `verif-did-staggered-02`).
- **Root Cause**: `routes/savings.py` implements `GET /verifications/{id}` and `POST /verifications`, but does not provide a list endpoint `GET /verifications`. As a result, the frontend renders hardcoded mock certificates rather than live database records.
- **KPI Separation**: Synthetic savings from `savings_verifications` do not enter organization-level billing metrics. `AnalyticsService.get_financial_kpis` exclusively reads DuckDB Parquet billing tables.
- **KPI Hardcoding (Finding AUDIT-02)**: In `client.ts` line 122, `api.analytics.getKPIs` hardcodes `verified_cash_savings_micros: 56_000_000` (\$56.00).

---

## 5. Authentication and Tenant Isolation Findings

| Check | Expected Behavior | Actual Behavior | Result |
|---|---|---|:---:|
| **Server-Side Tenant Validation** | Path parameter `org_id` must match authenticated token tenant | Mismatches rejected with `HTTP 403 Forbidden` | **PASS** |
| **Header Spoofing Protection** | `X-Veltrix-Org-Id` cannot switch to unjoined tenant | Checked against `membership_repo`; unjoined orgs return `HTTP 403 Forbidden` | **PASS** |
| **Token Storage Security** | Tokens stored in memory; no credentials in `localStorage` | In-memory storage in `useAuthStore` and `client.ts` | **PASS** |
| **401 Infinite Loop Prevention** | Auth expiry events must not cause cascading loops | `veltrix:auth_expired` debounced with 2000ms mutex; `App.tsx` mount ref | **PASS** |
| **Session Invalidation** | Logout clears tokens and auth headers | `logout()` invokes `setApiAuth(null)` and purges state | **PASS** |
| **Argon2id Integrity** | Passwords hashed using Argon2id | Password verification via `crypto.verify_password` | **PASS** |

---

## 6. Daemon Lifecycle & Windows Startup Reliability

### 6.1 Analysis of the PID 34100 Startup Defect
- **Root Cause**: On Windows, kernel process objects remain resident until all open handles across the operating system are closed. Under the prior implementation, `OpenProcess(0x0400, False, pid)` returned a non-null handle for an already-terminated process because a background tool held an open handle. This caused `is_pid_running` to return `True`, leading `acquire_pid_lock` to abort with `RuntimeError: Daemon conflict`.
- **Implemented Fix**: Added `kernel32.GetExitCodeProcess` to verify `exit_code.value == STILL_ACTIVE (259)`.
- **Audit Verification**:
  1. Tested `is_pid_running` against active daemon PID 31980 $\rightarrow$ `True`.
  2. Tested `is_pid_running` against non-existent PID 999999 $\rightarrow$ `False`.
  3. Tested `is_pid_running` against cleanly exited subprocess PID 30544 $\rightarrow$ `False`.
  4. Tested duplicate startup: Invoking `acquire_pid_lock` while PID 31980 is active raised `RuntimeError: Daemon conflict: Active Veltrix process already running with PID 31980`.
  5. Port collision safety: Uvicorn socket binding raises `WinError 10048` if port 8000 is occupied, preventing silent port usurpation.

---

## 7. Test Execution Results

All verification suites were re-executed during this audit:

| Test Suite | Target Scope | Command Executed | Exit Code | Tests Passed | Duration |
|---|---|---|:---:|:---:|:---:|
| **Full Regression Suite** | Complete Repository | `python -m pytest tests/` | `0` | **350 / 350** | 64.84s |
| **Security Suite** | Auth, RBAC, Secrets, Crypto | `python -m pytest tests/integration/test_security_* tests/unit/test_security_*` | `0` | **53 / 53** | 10.25s |
| **Tenant Isolation Suite** | Multi-Tenant Boundaries | `python -m pytest tests/integration/test_security_org_isolation.py` | `0` | **4 / 4** | 2.09s |
| **Verifier & Savings Suite** | SCM, DiD, Ledger, Bridge | `python -m pytest tests/unit/test_verifier_* tests/integration/test_savings_api.py` | `0` | **20 / 20** | 4.04s |
| **Simulation Suite** | Counterfactual, Binpacking, Optimizer | `python -m pytest tests/unit/test_simulation_* tests/scenarios/test_simulation_correctness.py` | `0` | **21 / 21** | 0.99s |
| **Synthetic Scenarios Suite** | 22 Synthetic Datasets E2E | `python -m pytest tests/scenarios/test_synthetic_*` | `0` | **15 / 15** | 10.10s |
| **Code Formatting** | Formatting Conformance | `python -m ruff format --check packages/ tests/` | `0` | **97 files checked** | 0.45s |
| **Static Analysis / Lint** | Code Quality | `python -m ruff check packages/ tests/` | `0` | **Zero warnings** | 0.38s |
| **Frontend Production Build** | TypeScript & Vite Bundle | `npm --prefix packages/frontend run build` | `0` | **Zero errors** | 3.45s |

---

## 8. Severity-Ranked Findings

### [AUDIT-01] HIGH: Verify Page Displays Hardcoded Certificate Data
- **Severity**: HIGH
- **Evidence**: `packages/frontend/src/pages/Verify.tsx` lines 86–127.
- **Affected Files**: `packages/frontend/src/pages/Verify.tsx`, `packages/daemon/src/veltrix_daemon/routes/savings.py`
- **Expected Behavior**: The verification certificate view should dynamically fetch persisted verification records from `GET /api/v1/organizations/{org_id}/savings/verifications`.
- **Actual Behavior**: The page initializes state with hardcoded objects for `verif-scm-prod-01` and `verif-did-staggered-02`.
- **Recommended Remediation**: Implement `GET /api/v1/organizations/{org_id}/savings/verifications` in `routes/savings.py` and connect `Verify.tsx` to this endpoint.

### [AUDIT-02] MEDIUM: Command Center KPI Adapter Hardcodes Verified Savings
- **Severity**: MEDIUM
- **Evidence**: `packages/frontend/src/api/client.ts` lines 122–123.
- **Affected Files**: `packages/frontend/src/api/client.ts`
- **Expected Behavior**: `verified_cash_savings_micros` in the KPI response should reflect the real aggregated cash savings from verified certificates or be omitted if unverified.
- **Actual Behavior**: Adapter hardcodes `56_000_000` (\$56.00) in the client response wrapper.
- **Recommended Remediation**: Update `AnalyticsService.get_financial_kpis` to aggregate verified savings from `savings_verifications`, or remove the hardcoded fallback in `client.ts`.

### [AUDIT-03] MEDIUM: Browser QA Runner Invoked Simulations Programmatically
- **Severity**: MEDIUM
- **Evidence**: `packages/frontend/scripts/run_browser_qa.mjs` lines 215–248.
- **Affected Files**: `packages/frontend/scripts/run_browser_qa.mjs`
- **Expected Behavior**: Browser E2E tests should interact with the `<input>` controls and click the `<button>Run Simulation</button>` element on `/simulate`.
- **Actual Behavior**: The runner executed simulation runs via in-page `fetch()` requests inside `page.evaluate()`.
- **Recommended Remediation**: Extend the Playwright/Puppeteer script to fill form inputs and click the run button in the DOM.

### [AUDIT-04] LOW: Absence of Explicit `is_synthetic` Column in Verifier Tables
- **Severity**: LOW
- **Evidence**: `packages/daemon/src/veltrix_daemon/storage/migrations/007_ms09_savings_verification_and_ledger.sql`.
- **Affected Files**: Migration 007.
- **Expected Behavior**: Database-level provenance flag distinguishing synthetic benchmark certificates from production enterprise certificates.
- **Actual Behavior**: Distinction relies on scenario identifiers, manifest digests, and tenant environment scoping.
- **Recommended Remediation**: Add an `is_synthetic BOOLEAN DEFAULT FALSE` column to `savings_verifications` and `savings_ledger_events`.

---

## 9. Git Status & Working Tree Integrity

```
On branch master
Changes not staged for commit:
  (use "git add <file>..." to update what will be committed)
  (use "git restore <file>..." to discard changes in working directory)
	modified:   packages/daemon/src/veltrix_daemon/app.py
	modified:   packages/daemon/src/veltrix_daemon/config.py
	modified:   packages/daemon/src/veltrix_daemon/lifecycle.py
	modified:   pyproject.toml
	modified:   requirements-prod.lock
	modified:   requirements.lock
	modified:   tests/conftest.py

Untracked files:
	docs/milestones/MS_POST_BROWSER_QA_INTEGRITY_AUDIT.md
	... (all uncommitted milestones, synthetic data, tests preserved intact)

no changes added to commit (use "git add" and/or "git commit -a")
```
- **Staged files:** `0`
- **Commits created:** `0`
- **Baseline Git commit `92081a5940fa3939007a7408da57bea2131b0054` preserved intact.**

---

## 10. Explicit Release-Readiness Recommendation

Veltrix demonstrates exceptional backend engineering rigor, mathematical precision in simulation algorithms, and robust tenant isolation. 

However, **production release readiness is CONDITIONAL** upon addressing **Finding AUDIT-01** (implementing the missing verification list endpoint so `Verify.tsx` presents live verified certificates rather than fallback mock objects).
