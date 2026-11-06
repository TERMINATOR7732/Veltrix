# Milestone 01: Test Scenario Traceability & Execution Verification

**Document ID:** `MS01_SCENARIO_TRACEABILITY`  
**Milestone:** MS-01  
**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  
**Target Root:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix`  
**Date:** November 2026  
**Auditor:** Quality Systems Lead & Verification Engineer  

---

## 1. Executive Summary

Milestone 01 was assigned exactly **eight (8) test scenarios**:
- Five (5) Platform Acceptance Scenarios from Prompt 07 (`SCN-P07-001` to `SCN-P07-005`).
- Three (3) Platform Security & Operational Regression Scenarios from Prompt 07.2 (`SCN-P07-2-001` to `SCN-P07-2-003`).

All eight scenarios have been mapped to executable automated tests in `tests/scenarios/test_ms01_scenarios.py` and executed directly in the native Windows Python 3.12 environment.

```
================================================================================
                    MS-01 SCENARIO EXECUTION SCORECARD
================================================================================
  TOTAL SCENARIOS ASSIGNED:         8
  TOTAL SCENARIOS IMPLEMENTED:      8
  TOTAL SCENARIOS EXECUTED:         8
  TOTAL SCENARIOS PASSED:           8 (100.0%)
  TOTAL SCENARIOS FAILED:           0 (0.0%)
  TOTAL SCENARIOS BLOCKED:          0 (0.0%)
  OVERALL VERDICT:                  PASSED
================================================================================
```

---

## 2. Comprehensive Scenario Traceability Matrix

### 2.1 SCN-P07-001: Daemon Clean Boot and Loopback Binding
- **Scenario ID:** `SCN-P07-001`
- **Source:** Prompt 07 (`VELTRIX_PROMPT_07_VALIDATION_AND_ACCEPTANCE_SUITE.md` Section 2, Scenario 01)
- **Preconditions:** Clean host environment with virtual environment initialized; persistent directory uninitialized.
- **Action:** Instantiate FastAPI application via `create_app()`, enter ASGI `lifespan`, and inspect socket configuration and filesystem layout.
- **Expected Result:** Application boots cleanly, sets `is_ready = True` and `is_alive = True`, verifies host binding `127.0.0.1:8000`, creates `data/` directory, and acquires PID lock.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_001_clean_boot_and_loopback`
- **Execution Result:** **PASSED** (Executed in 0.02s)
- **Evidence:** `tests/scenarios/test_ms01_scenarios.py` passed with 0 errors; verified `settings.host == "127.0.0.1"` and `app.state.is_ready is True`.
- **Status:** **PASSED**

---

### 2.2 SCN-P07-002: Ingress Caddy Reverse Proxy Configuration
- **Scenario ID:** `SCN-P07-002`
- **Source:** Prompt 07 (`VELTRIX_PROMPT_07_VALIDATION_AND_ACCEPTANCE_SUITE.md` Section 3, Scenario 11/12)
- **Preconditions:** `deploy/caddy/Caddyfile` exists on disk.
- **Action:** Parse Caddyfile configuration and assert loopback binding, upstream routing, request ceiling, and security headers.
- **Expected Result:** Configuration binds to `127.0.0.1:8080`, proxies to `127.0.0.1:8000`, enforces `max_size 100MB`, specifies `X-Content-Type-Options "nosniff"`, `X-Frame-Options "DENY"`, and contains no invalid `rate_limit` directives.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_002_caddy_ingress_config`
- **Execution Result:** **PASSED** (Executed in 0.01s)
- **Evidence:** All assertions on Caddyfile directives evaluated to True; zero invalid rate_limit directives found.
- **Status:** **PASSED**

---

### 2.3 SCN-P07-003: Graceful Daemon Shutdown on SIGTERM Signal
- **Scenario ID:** `SCN-P07-003`
- **Source:** Prompt 07 (`VELTRIX_PROMPT_07_VALIDATION_AND_ACCEPTANCE_SUITE.md` Section 2, Scenario 02)
- **Preconditions:** Veltrix daemon running in active ASGI lifespan with acquired PID lock.
- **Action:** Exit lifespan context manager to simulate SIGTERM shutdown trap.
- **Expected Result:** Application transitions `is_ready` to `False`, unlinks `daemon.pid`, logs `GRACEFUL_SHUTDOWN_COMPLETE`, and drains resources with zero hanging locks.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_003_graceful_shutdown`
- **Execution Result:** **PASSED** (Executed in 0.02s)
- **Evidence:** `assert not settings.pid_file.exists()` passed; `app.state.is_ready is False` verified; shutdown logged cleanly.
- **Status:** **PASSED**

---

### 2.4 SCN-P07-004: Automatic Restart Configuration on Process Crash
- **Scenario ID:** `SCN-P07-004`
- **Source:** Prompt 07 (`VELTRIX_PROMPT_07_VALIDATION_AND_ACCEPTANCE_SUITE.md` Section 2, Scenario 03)
- **Preconditions:** Appliance deployment service definitions present in `deploy/`.
- **Action:** Inspect `deploy/systemd/veltrix.service` and `deploy/docker/docker-compose.yml` for supervisor restart directives and signal definitions.
- **Expected Result:** Systemd specifies `Restart=always`, `RestartSec=5s`, and `KillSignal=SIGTERM`; Docker Compose specifies `restart: unless-stopped` and `init: true`.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_004_supervisor_restart_configuration`
- **Execution Result:** **PASSED** (Executed in 0.01s)
- **Evidence:** Systemd and Compose file inspection verified all supervisor recovery and signal trapping clauses.
- **Status:** **PASSED**

---

### 2.5 SCN-P07-005: Healthcheck Endpoint Response (`/healthz`)
- **Scenario ID:** `SCN-P07-005`
- **Source:** Prompt 07 (`VELTRIX_PROMPT_07_VALIDATION_AND_ACCEPTANCE_SUITE.md` Section 2, Scenario 01 & Section 10)
- **Preconditions:** Veltrix daemon initialized and running.
- **Action:** Issue HTTP `GET /healthz` via asynchronous HTTP client.
- **Expected Result:** Endpoint responds with HTTP 200 OK, latency $<10 \text{ ms}$, content-type `application/json`, and body containing `{"status": "ok", "app": "veltrix", "version": "0.1.0", "timestamp": "..."}`.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_005_healthz_response`
- **Execution Result:** **PASSED** (Executed in 0.02s)
- **Evidence:** Response HTTP 200 received; schema validated with required fields.
- **Status:** **PASSED**

---

### 2.6 SCN-P07-2-001: Non-Localhost Network Ingress Rejection
- **Scenario ID:** `SCN-P07-2-001`
- **Source:** Prompt 07.2 (`VELTRIX_PROMPT_07_2_NETWORK_AND_SECURITY_FINAL_SPEC.md` Section 3)
- **Preconditions:** Daemon running in production environment mode (`VELTRIX_ENV=production`).
- **Action:** Dispatch HTTP request simulating direct connection from external LAN client address (`192.168.1.150`).
- **Expected Result:** Ingress security guard detects non-loopback IP, logs warning, and rejects request with HTTP 403 Forbidden.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_2_001_non_localhost_ingress_rejection`
- **Execution Result:** **PASSED** (Executed in 0.02s)
- **Evidence:** Response HTTP 403 received; rejection payload returned `"Direct external ingress rejected"`.
- **Status:** **PASSED**

---

### 2.7 SCN-P07-2-002: Corrupted Environment Fallback to Safe Defaults
- **Scenario ID:** `SCN-P07-2-002`
- **Source:** Prompt 07.2 (`VELTRIX_PROMPT_07_2_RUNTIME_AND_CONCURRENCY_FINAL_SPEC.md` Section 4)
- **Preconditions:** Host environment or `.env` contains corrupted values (e.g., `VELTRIX_PORT=corrupted_invalid_port`).
- **Action:** Invoke `load_settings_safe()` to initialize application configuration.
- **Expected Result:** Configuration loader catches `ValidationError`, logs structured warning, and safely instantiates default settings (`port=8000`, `host=127.0.0.1`, `max_body_size_mb=100`) without process termination.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_2_002_corrupted_env_fallback`
- **Execution Result:** **PASSED** (Executed in 0.01s)
- **Evidence:** Warning log captured; returned settings object verified `port == 8000` and `host == "127.0.0.1"`.
- **Status:** **PASSED**

---

### 2.8 SCN-P07-2-003: Stale PID Lock File Cleanup on Cold Startup
- **Scenario ID:** `SCN-P07-2-003`
- **Source:** Prompt 07.2 (`VELTRIX_PROMPT_07_2_RUNTIME_AND_CONCURRENCY_FINAL_SPEC.md` Section 2)
- **Preconditions:** An abandoned `daemon.pid` file exists from an unexpected system crash containing a dead process PID (`888888`).
- **Action:** Invoke `acquire_pid_lock()` during daemon startup.
- **Expected Result:** Startup gate detects dead PID via OS-level process query, logs warning, unlinks stale file, writes current running PID, and proceeds normally.
- **Test Location:** `tests/scenarios/test_ms01_scenarios.py::test_scenario_scn_p07_2_003_stale_pid_recovery`
- **Execution Result:** **PASSED** (Executed in 0.01s)
- **Evidence:** Stale PID replaced with current PID; lock acquired successfully without raising conflict exception.
- **Status:** **PASSED**
