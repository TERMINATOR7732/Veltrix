# Milestone 01: Daemon Bootstrap, Lifecycle & Health Architecture

**Document ID:** `MS01_DAEMON_BOOTSTRAP`  
**Milestone:** MS-01  
**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  

---

## 1. Application Initialization & Factory Pattern

Veltrix uses an explicit application factory pattern (`veltrix_daemon.app:create_app`) to instantiate the FastAPI application. This design eliminates import-time side effects, supports isolated in-memory test fixtures, and guarantees deterministic lifecycle transitions.

```mermaid
flowchart TD
    Start["FastAPI Startup Triggered (ASGI Lifespan)"] --> Gate1["Gate 1: Verify / Create Data Directory (data/)"]
    Gate1 --> Gate2["Gate 2: PID Lockfile Acquisition & Stale Recovery"]
    Gate2 --> Gate3["Gate 3: Initialize Application State (is_alive=True, is_ready=True)"]
    Gate3 --> Running["Application Servicing Localhost Requests"]
    
    Running --> TermSig["SIGTERM / Shutdown Signal Received"]
    TermSig --> Drain["Gate 4: Mark is_ready=False (Drain In-Flight Requests)"]
    Drain --> RelPID["Gate 5: Release PID Lockfile (daemon.pid)"]
    RelPID --> CleanExit["Gate 6: Log GRACEFUL_SHUTDOWN_COMPLETE & Terminate Process"]
```

---

## 2. Health & Diagnostic Endpoints

### 2.1 Liveness Probe (`GET /healthz`)
- **Purpose:** Verifies that the Python process is alive, the event loop is responsive, and worker threads are healthy.
- **Overhead:** Near-zero ($< 1 \text{ ms}$). Executes zero database queries or file scans.
- **Response Structure (HTTP 200 OK):**
```json
{
  "status": "ok",
  "app": "veltrix",
  "version": "0.1.0",
  "timestamp": "2026-11-06T15:30:00.000000+00:00"
}
```

### 2.2 Readiness Probe (`GET /readyz`)
- **Purpose:** Determines whether all startup gates and prerequisite storage initialization have finished before traffic is routed to the daemon.
- **Response Structure (HTTP 200 OK):**
```json
{
  "status": "ready",
  "app": "veltrix",
  "version": "0.1.0",
  "environment": "development",
  "profile": "standard",
  "timestamp": "2026-11-06T15:30:00.000000+00:00"
}
```
- **Failure State (HTTP 503 Service Unavailable):** Returned during bootstrap or shutdown draining.

---

## 3. Structured JSON Logging & Credential Redaction

All logs emitted by Veltrix are single-line JSON records formatted for automated parsing:

```json
{
  "timestamp": "2026-11-06T15:30:00.123456+00:00",
  "level": "INFO",
  "logger": "veltrix_daemon.lifecycle",
  "message": "Veltrix Daemon startup complete. Application is READY.",
  "app_version": "0.1.0",
  "environment": "development",
  "module": "lifecycle",
  "line": 95,
  "correlation_id": "7f8b9a2c-1234-4567-89ab-cdef01234567"
}
```

### 3.1 Security Redaction Invariant
The logging engine applies recursive pattern matching against message text and context dictionaries:
- Keys matching `password`, `secret`, `token`, `api_key`, `auth`, `bearer`, or `cookie` are masked with `[REDACTED]`.
- Regex filters intercept embedded authorization headers (e.g., `Bearer <token>`) in string messages.
- Exception details are captured in structured exception fields, preventing uncontrolled stack trace leakage in HTTP client responses.

---

## 4. Stale PID Lockfile Recovery (SCN-P07-2-003)

To prevent split-brain execution while allowing automated recovery from unexpected operating system crashes:
1. On boot, `acquire_pid_lock()` inspects `daemon.pid`.
2. If `daemon.pid` exists, the daemon checks whether the process identifier inside is actively running using OS-level process queries (`OpenProcess` on Windows, `os.kill(pid, 0)` on POSIX).
3. If the process is dead, the stale lockfile is logged and automatically cleaned up.
4. If an active Veltrix daemon process is already running, startup safely aborts with `RuntimeError`.
