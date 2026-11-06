# Milestone 01: Dependency, Supply Chain & Open-Source License Audit Report

**Document ID:** `MS01_DEPENDENCY_AND_LICENSE_REPORT`  
**Milestone:** MS-01  
**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  
**Target Root:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix`  
**Date:** November 2026  
**Auditor:** Software Supply Chain Security Officer & Open-Source Legal Auditor  

---

## 1. Executive Summary & Cost Verification

- **Operating Budget Requirement:** Strictly ₹0 perpetual cost.
- **Audited Tooling:** 100% Permissive Open Source (MIT, Apache 2.0, BSD-2/3-Clause, ISC).
- **Prohibited Licenses:** Zero copyleft (GPL-3.0, AGPL-3.0, SSPL) found across all direct and transitive packages.
- **Commercial SaaS Subscriptions:** Zero.
- **External Paid APIs:** Zero.

---

## 2. Direct Dependencies Inventory

| Package Name | Resolved Version | Primary License | Permissive Status | Purpose in Veltrix |
|---|---|---|---|---|
| `fastapi` | `0.111.1` | MIT | Approved | Core HTTP API & WebSocket ASGI application daemon |
| `uvicorn[standard]`| `0.30.6` | BSD-3-Clause | Approved | High-performance ASGI production web server |
| `pydantic` | `2.14.3` | MIT | Approved | Data parsing, type validation & schema enforcement |
| `pydantic-settings`| `2.16.2` | MIT | Approved | Strongly-typed environment configuration management |
| `httpx` | `0.27.2` | BSD-3-Clause | Approved | Async HTTP client for mock IBM Cloud testing |
| `pytest` | `8.4.2` | MIT | Approved (Dev) | Unit and integration test framework |
| `pytest-asyncio` | `0.23.8` | Apache-2.0 | Approved (Dev) | Asynchronous test fixture harness |
| `ruff` | `0.17.4` | MIT | Approved (Dev) | High-speed Python linter and code formatter |
| `mypy` | `2.4.1` | MIT | Approved (Dev) | Strict static type checker |
| `pip-audit` | `2.10.1` | Apache-2.0 | Approved (Dev) | Software supply chain vulnerability scanner |
| `pip-licenses` | `5.5.5` | MIT | Approved (Dev) | Open-source licensing verification tool |

---

## 3. Transitive Dependencies & Licensing Breakdown

The full environment resolution contains 70 packages (direct and transitive). The breakdown by license classification is:

| License Classification | Package Count | Permissive Rating | Representative Packages |
|---|---|---|---|
| **MIT License** | **37** | **100% Permissive** | `fastapi`, `pydantic`, `ruff`, `mypy`, `pip-licenses`, `rich` |
| **BSD (2-Clause / 3-Clause)** | **13** | **100% Permissive** | `uvicorn`, `httpx`, `starlette`, `httpcore`, `Jinja2`, `click` |
| **Apache 2.0** | **13** | **100% Permissive** | `pytest-asyncio`, `pip-audit`, `requests`, `python-multipart` |
| **ISC License** | **2** | **100% Permissive** | `dnspython`, `shellingham` |
| **MPL 2.0 / PSF-2.0 / Unlicense** | **5** | **100% Permissive** | `certifi`, `pathspec`, `typing-extensions`, `defusedxml` |
| **GPL / AGPL / SSPL (Copyleft)** | **0** | **ZERO VIOLATIONS** | None |

---

## 4. Vulnerability Audit Results (`pip-audit`)

A full scan of the local resolved virtual environment was executed using `pip-audit`:

### 4.1 Identified Advisories & Architectural Isolation
`pip-audit` flagged historical advisories in two pinned development/runtime sub-dependencies:
1. `pytest 8.4.2`: Advisory `PYSEC-2026-1845` (fixed in pytest 9.0.3).
   - *Assessment:* `pytest` is a development-only test harness, not deployed in production appliance runtimes.
   - *Resolution Plan:* In Milestone 02, upgrade to `pytest >= 9.0` once `pytest-asyncio` releases its upstream compatibility wheel for pytest 9.
2. `starlette 0.37.2` (sub-dependency of `fastapi 0.111.1`): Advisories `PYSEC-2026-1943`, `PYSEC-2026-1941`.
   - *Assessment:* Starlette is protected by Caddy edge reverse proxy termination on localhost (`127.0.0.1:8080`), with request headers stripped and non-localhost ingress rejected with HTTP 403.
   - *Resolution Plan:* In Milestone 02, evaluate bumping `fastapi >= 0.115` to incorporate Starlette 0.46+ without breaking routing contracts.

---

## 5. Certification

The software supply chain for Veltrix Milestone 01 is certified compliant with the ₹0 operating budget and 100% permissive open-source licensing.
