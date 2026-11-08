# VELTRIX — MILESTONE MS-01.2
# PRE-REMEDIATION BASELINE & SAFETY REPORT

**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  
**Milestone:** MS-01.2 — Dependency Security Remediation, Reproducible Environment & Audit Closure  
**Timestamp:** 2026-11-08  
**Project Root:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix`  
**Execution Environment:** Windows 11, PowerShell, Python 3.12.0  
**Active Virtual Environment:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix\.venv`  

---

## 1. Baseline Git & Repository Verification

| Property | Recorded Value | Compliance Check |
|---|---|---|
| **Git Working Directory** | `E:\MHT CET REGISTRATION\BE\Task\Veltrix` | Confirmed exact project root |
| **Current Branch** | `master` | Confirmed |
| **Current HEAD Hash** | `ac2ba43c5842b7eca07d1f9bcecc1e23e704bac4` | Confirmed matches original MS-01 commit |
| **Commit Message** | `feat(ms-01): establish Veltrix repository and daemon foundation` | Preserved unmodified |
| **Working Tree Status** | Clean (zero modified tracked files; only untracked `docs/milestones/ms01-audit/`) | Verified via `git status` |
| **Original MS-01 Commit** | Intact at HEAD | Confirmed |

### Existing Untracked Files (MS-01.1 Audit Suite)
The 9 uncommitted audit deliverables from MS-01.1 exist under `docs/milestones/ms01-audit/` and are strictly preserved:
1. `MS01_1_CADDY_AND_INGRESS_AUDIT.md` (6,514 bytes)
2. `MS01_1_COMPLETION_REPORT.md` (10,477 bytes)
3. `MS01_1_CORRECTION_REGISTER.md` (7,253 bytes)
4. `MS01_1_DAEMON_AND_LIFECYCLE_AUDIT.md` (8,581 bytes)
5. `MS01_1_INDEPENDENT_IMPLEMENTATION_AUDIT.md` (10,043 bytes)
6. `MS01_1_LICENSE_AND_SUPPLY_CHAIN_AUDIT.md` (11,772 bytes)
7. `MS01_1_MILESTONE_BOUNDARY_AND_SEQUENCE_AUDIT.md` (7,269 bytes)
8. `MS01_1_SCENARIO_EXECUTION_AUDIT.md` (12,742 bytes)
9. `MS01_1_SECURITY_AND_DEPENDENCY_AUDIT.md` (8,207 bytes)

---

## 2. Baseline Dependency Declarations (`pyproject.toml`)

Prior to remediation, `pyproject.toml` contained restrictive version constraints:
```toml
dependencies = [
    "fastapi>=0.111.0,<0.112.0",
    "uvicorn[standard]>=0.30.0,<0.31.0",
    "pydantic>=2.7.0,<3.0.0",
    "pydantic-settings>=2.2.0,<3.0.0",
    "httpx>=0.27.0,<0.28.0",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.2.0,<9.0.0",
    "pytest-asyncio>=0.23.0,<0.24.0",
    "ruff>=0.4.0",
    "mypy>=1.10.0",
    "pip-audit>=2.7.0",
    "pip-licenses>=4.4.0",
]
```

### Analysis of Restrictive Pins
1. `fastapi>=0.111.0,<0.112.0` forced `starlette 0.37.2` to be installed, which carries 7 unique CVEs.
2. `pytest>=8.2.0,<9.0.0` forced `pytest 8.4.2` to be installed, which carries `CVE-2025-71176`.
3. `pytest-asyncio>=0.23.0,<0.24.0` locked pytest compatibility to `<9`.
4. No lockfile (`requirements.lock`) existed in the repository.

---

## 3. Baseline Vulnerability State (`pip-audit`)

Running `pip-audit --format=json` against the committed `.venv` environment returned:
- **Command:** `pip-audit --format=json`
- **Exit Code:** `1`
- **Total Advisories Reported:** 16 (14 in `starlette 0.37.2`, 2 in `pytest 8.4.2`).
- **Total Unique Vulnerabilities:** 8.

### Deduplicated Vulnerabilities Summary
| Package | Version | Advisory ID | CVE / GHSA Alias | Fixed Version | Severity | Vulnerability Mechanism |
|---|---|---|---|---|---|---|
| `pytest` | 8.4.2 | `PYSEC-2026-1845` | CVE-2025-71176 / GHSA-6w46-j5rx-g56g | `9.0.3` | Low | Predictable `/tmp/pytest-of-{user}` path collision on Unix |
| `starlette`| 0.37.2 | `PYSEC-2026-1943` | CVE-2024-47874 / GHSA-f96h-pmfr-66vw | `0.40.0` | High | Unbounded multipart form-data memory allocation DoS |
| `starlette`| 0.37.2 | `PYSEC-2026-1941` | CVE-2025-54121 / GHSA-2c2j-9gv5-cj73 | `0.47.2` | Medium | Spooled temporary file main thread blocking during rollover |
| `starlette`| 0.37.2 | `PYSEC-2026-161` | CVE-2026-48710 / GHSA-86qp-5c8j-p5mr | `1.0.1` | Medium | Unvalidated Host request header in URL reconstruction |
| `starlette`| 0.37.2 | `PYSEC-2026-2281` | CVE-2026-48818 / GHSA-wqp7-x3pw-xc5r | `1.1.0` | Medium | StaticFiles Windows UNC path SSRF via os.path.realpath |
| `starlette`| 0.37.2 | `PYSEC-2026-2280` | CVE-2026-48817 / GHSA-x746-7m8f-x49c | `1.1.0` | High | HTTPEndpoint method lookup attribute invocation |
| `starlette`| 0.37.2 | `PYSEC-2026-248` | CVE-2026-54282 / GHSA-jp82-jpqv-5vv3 | `1.3.0` | Medium | Unvalidated request path in URL reconstruction |
| `starlette`| 0.37.2 | `PYSEC-2026-249` | CVE-2026-54283 / GHSA-82w8-qh3p-5jfq | `1.3.1` | Medium | `request.form()` resource consumption limits bypass |

---

## 4. Baseline License Classification State

Initial audit classified all 70 packages as permissive without distinguishing MPL-2.0 file-level copyleft:
- `certifi` (2026.10.23): Declared Mozilla Public License 2.0 (MPL 2.0).
- `pathspec` (1.1.1): Declared Mozilla Public License 2.0 (MPL 2.0).

Both packages are weak/file-level copyleft licenses, not ordinary permissive licenses. Phase 4 must formally distinguish these.

---

## 5. Safety Protocols & Git Rules
1. Zero modifications to MS-01 commit `ac2ba43c5842b7eca07d1f9bcecc1e23e704bac4`.
2. Do not use destructive git commands (`git reset --hard`, `git clean -fd`).
3. Preserve all 9 MS-01.1 audit files uncommitted in `docs/milestones/ms01-audit/`.
4. Stage only intentional MS-01.2 implementation and report files.
5. Create separate MS-01.2 commit only after all acceptance criteria are met.
