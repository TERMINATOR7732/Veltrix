# VELTRIX — PROMPT MS-01.1
# AUDIT CORRECTION REGISTER

**Milestone:** MS-01.1  
**Document:** `MS01_1_CORRECTION_REGISTER.md`  
**Project Root:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix`  
**Commit Audited:** `ac2ba43c5842b7eca07d1f9bcecc1e23e704bac4`  
**Audit Date:** 2026-11-06  
**Auditor:** Antigravity Independent Quality & Systems Audit Agent  

---

## 1. Register Overview

This register formally catalogs all discrepancies, vulnerabilities, technical limitations, and governance gaps identified during the independent audit of Milestone MS-01.

Each finding is assigned a unique identifier, severity level, affected subsystem, root-cause summary, remediation plan, and target resolution milestone.

---

## 2. Findings Summary Table

| Finding ID | Severity | Category | Status | Target Milestone | Remediated By |
|---|---|---|---|---|---|
| **`AUDIT-MS01-1-01`** | **MEDIUM** | Security Vulnerability | Accepted Limitation | **MS-02** | Framework Ecosystem Upgrade (`fastapi>=0.115`, `pytest>=9.0`) |
| **`AUDIT-MS01-1-02`** | **MEDIUM** | Supply Chain Integrity | Accepted Limitation | **MS-02** | Generate & Commit `requirements.lock` |
| **`AUDIT-MS01-1-03`** | **LOW** | Scenario Verification | Accepted Limitation | **MS-02 / Appliance** | Add Live Caddy Test & Configure Local TLS |
| **`AUDIT-MS01-1-04`** | **LOW** | Scenario Verification | Accepted Limitation | **Appliance E2E** | Live OS Signal & Supervisor Restart Tests |
| **`AUDIT-MS01-1-05`** | **LOW** | Specification Governance | Resolved in Audit | **MS-01.1** | Authorize Prompt 08.1 Baseline as Canonical |

---

## 3. Detailed Finding Records

### Finding AUDIT-MS01-1-01
- **Title:** Transitive Security Vulnerabilities in Pinned Framework Toolchain
- **Severity:** **MEDIUM**
- **Affected Subsystem:** `pyproject.toml`, `.venv/` (FastAPI, Starlette, Pytest)
- **Description:**
  Executing `pip-audit` against the exact committed environment returns exit code 1 with 16 vulnerability advisories across `starlette 0.37.2` (7 unique CVEs) and `pytest 8.4.2` (1 unique CVE). The previous MS-01 completion report marked the security audit as "Passed".
- **Root Cause:**
  Upgrading Starlette past `0.40.0` caused breaking changes in `fastapi 0.111.1` (`on_startup` unexpected keyword), and upgrading Pytest past `9.0.3` conflicted with `pytest-asyncio 0.23.8`'s `<9` version pin. Pinned versions were restored to maintain working code, but the CVEs were not reported as an accepted limitation.
- **Risk Assessment:**
  Low in native local development. The daemon binds strictly to loopback (`127.0.0.1`), rejects non-loopback packets at middleware, mounts no static files, and Pytest is never deployed in production.
- **Remediation Plan:**
  In Milestone MS-02, execute a coordinated ecosystem upgrade:
  1. Upgrade `fastapi` to `>= 0.115.0`.
  2. Upgrade `starlette` to `>= 0.41.0`.
  3. Upgrade `pytest` to `>= 9.0.3` and `pytest-asyncio` to `>= 0.24.0`.
- **Target Milestone:** MS-02 (Initial setup task).

---

### Finding AUDIT-MS01-1-02
- **Title:** Missing Deterministic Lockfile for Reproducible Supply Chain
- **Severity:** **MEDIUM**
- **Affected Subsystem:** Repository Root / Package Management
- **Description:**
  The repository contains `pyproject.toml` with floating version ranges (e.g., `fastapi>=0.111.0,<1.0.0`) but lacks a deterministic lockfile (`requirements.lock` or `poetry.lock`).
- **Root Cause:**
  Initial toolchain bootstrap prioritized fast native setup over lockfile generation.
- **Risk Assessment:**
  Moderate risk of non-deterministic builds across different developer machines or CI runners if an unpinned transitive package releases breaking changes.
- **Remediation Plan:**
  In Milestone MS-02, generate a fully pinned `requirements.lock` containing package hashes using `pip-tools` or `uv pip compile`, and establish automated lockfile checking in `audit_deps.ps1`.
- **Target Milestone:** MS-02.

---

### Finding AUDIT-MS01-1-03
- **Title:** Ingress Reverse Proxy TLS Configuration & Live Testing Limitation
- **Severity:** **LOW**
- **Affected Subsystem:** `deploy/caddy/Caddyfile`, `tests/scenarios/test_ms01_scenarios.py`
- **Description:**
  Scenario `SCN-P07-002` was reported as `PASSED`, but the Caddyfile configures plain HTTP (`http://127.0.0.1:8080`) rather than terminating TLS, and the test only verifies text patterns via regex without testing live HTTPS proxying. Caddy executable is not installed on the Windows host.
- **Root Cause:**
  Native Windows development environment does not bundle Caddy by default. Local development was optimized for plain loopback HTTP.
- **Risk Assessment:**
  Negligible for local developer machine loopback. Traffic never leaves kernel memory.
- **Remediation Plan:**
  Reclassify `SCN-P07-002` to **PARTIALLY VERIFIED (CONFIGURATION ONLY)**. Update `Caddyfile` to include an optional `tls internal` block when HTTPS ingress is requested, and implement live proxy integration testing when Caddy or Docker Compose is available.
- **Target Milestone:** MS-02 / Appliance Milestone.

---

### Finding AUDIT-MS01-1-04
- **Title:** Process Signal & Supervisor Crash Recovery In-Process Verification Limitation
- **Severity:** **LOW**
- **Affected Subsystem:** `tests/scenarios/test_ms01_scenarios.py` (SCN-P07-003, SCN-P07-004)
- **Description:**
  Scenario `SCN-P07-003` (Graceful Shutdown) was verified via an in-process ASGI lifespan mock rather than sending real OS `SIGTERM` signals. Scenario `SCN-P07-004` (Crash Recovery) was verified via static regex checks of `veltrix.service` and `docker-compose.yml` rather than testing actual process restart under a live supervisor.
- **Root Cause:**
  Native Windows operating system lacks systemd supervisors and has limited native POSIX signal support.
- **Risk Assessment:**
  Low. Lifespan teardown and supervisor configuration syntax are verified correct.
- **Remediation Plan:**
  Reclassify `SCN-P07-003` to **PARTIALLY VERIFIED (MOCKED LIFESPAN CALLBACK)** and `SCN-P07-004` to **PARTIALLY VERIFIED (CONFIGURATION INSPECTION ONLY)**. Schedule live multi-process signal and Docker container crash recovery testing for the production hardening milestone (MS-10).
- **Target Milestone:** MS-10 (Production Hardening & Appliance Packaging).

---

### Finding AUDIT-MS01-1-05
- **Title:** Milestone Re-Sequencing Architectural Decision Record Governance Gap
- **Severity:** **LOW**
- **Affected Subsystem:** Milestone Documentation / Governance
- **Description:**
  Prompt 08.1 inverted the milestone order between Security/Keystore (MS-02) and Storage/SQLite (MS-03). While this change was mathematically justified and documented in the corrected roadmap and dependency graph, an explicit numbered ADR was missing from `VELTRIX_PROMPT_08_1_OPEN_DECISIONS_REGISTER.md`.
- **Root Cause:**
  Documentation consolidation oversight during Milestone 08.1 closeout.
- **Risk Assessment:**
  Low. Both artifacts agree on the inversion, and the architectural rationale is airtight.
- **Remediation Plan:**
  Formally ratify `VELTRIX_PROMPT_08_1_CORRECTED_MASTER_IMPLEMENTATION_ROADMAP.md` as the canonical implementation roadmap and record the justification in the MS-01.1 audit report suite.
- **Target Milestone:** MS-01.1 (Resolved).
