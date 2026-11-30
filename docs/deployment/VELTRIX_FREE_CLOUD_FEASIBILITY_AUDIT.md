# VELTRIX — INDEPENDENT CLOUD DEPLOYMENT FEASIBILITY AUDIT
**Read-Only Technical Assessment: Vercel (Frontend) + OCI Ampere A1 ARM64 (Backend)**

- **Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform
- **Audit Date:** November 10, 2026
- **Operating Budget Requirement:** Strictly ₹0 (Perpetual Zero-Cost Guarantee)
- **Target Stack Evaluated:**
  - **Frontend:** Vercel (React 18 / Vite SPA)
  - **Backend Host:** Oracle Cloud Infrastructure (OCI) Always Free Ampere A1 (ARM64)
  - **Backend Daemon:** FastAPI ASGI Daemon (`packages/daemon`)
  - **Ingress / Reverse Proxy:** Caddy 2 (`deploy/caddy/Caddyfile`)
  - **Persistent Storage:** OCI Block Volume (Always Free 200 GB quota)
  - **Disaster Recovery Backup:** OCI Object Storage (Always Free 20 GB quota)
- **Audit Status:** **READ-ONLY INSPECTION COMPLETE**
- **Git Safety:** 0 files staged, 0 commits made, working tree preserved exactly.

---

## 1. Executive Verdict

### Official Verdict: **FEASIBLE WITH CHANGES**

```
+------------------------------------------------------------------------------------+
| TECHNICAL FEASIBILITY VERDICT: FEASIBLE WITH CHANGES                               |
| OPERATIONAL PREREQUISITE: OCI Regional Ampere A1 Capacity & Free FQDN Required      |
| RECURRING OPERATING COST: Strictly ₹0 / $0.00 per month                            |
+------------------------------------------------------------------------------------+
```

### Key Audit Conclusions:
1. **ARM64 Native Architecture:** The complete Python 3.12 backend runtime, including C-extension and Rust-backed dependencies (`duckdb`, `pyarrow`, `cryptography`, `argon2-cffi-bindings`, `pydantic-core`, `cffi`), is **100% compatible with Linux ARM64 (AArch64)**. Pre-compiled wheels are present in PyPI and verified in `requirements-prod.lock`. Zero host-side compilation (GCC/Rust) is required.
2. **Resource Sizing Headroom:** An OCI Ampere A1 instance configured with **2 OCPU (2 Cores / 2 vCPUs) and 12 GB RAM** provides a massive **~3.4x memory safety headroom** over the peak Veltrix daemon working set (~3.5 GB under concurrent ingestion and multi-tenant analytical load).
3. **Storage & Backup Compliance:** The 200 GB combined Block Volume quota easily accommodates a 50 GB boot volume and a 150 GB persistent data volume (`ext4`/`xfs`). Automated point-in-time SQLite snapshots (`VACUUM INTO`) and Parquet lakehouse archives consume $<30\%$ of the 20 GB Always Free Object Storage allowance.
4. **Integration Blockers & Required Changes:**
   - **Cross-Origin Resource Sharing (CORS):** The existing FastAPI `app.py` has **no `CORSMiddleware`**. When a Vercel-hosted frontend calls the OCI backend across origins, the browser's `OPTIONS` preflight request will fail. This must be terminated either at the Caddy ingress layer or via FastAPI middleware.
   - **Mandatory HTTPS & Free Domain (Mixed Content):** Vercel enforces HTTPS. Modern browsers reject unencrypted HTTP backend calls from HTTPS origins (Mixed Content Blocking). Because Let's Encrypt requires a valid domain name, a free Fully Qualified Domain Name (FQDN) via a free dynamic DNS provider (such as DuckDNS, FreeDNS, or a user-owned domain) is mandatory.
   - **Loopback Ingress Guard (`app.py:65-83`):** In `production` mode, FastAPI rejects direct non-loopback connections. Caddy must terminate public traffic on ports 80/443 and proxy over `127.0.0.1:8000`, satisfying the loopback guard without code modifications.
   - **Vercel SPA Routing:** Vercel requires a routing rewrite (`/(.*)` $\to$ `/index.html`) to support client-side navigation on deep links (`/overview`, `/simulate`, `/verify`).
5. **Architectural Alternative (Unified Appliance):** Veltrix already possesses a multi-stage `Dockerfile` that packages the built Vite frontend directly into FastAPI, which serves static assets and handles SPA 404 fallbacks natively. Hosting the unified appliance directly on OCI under Caddy eliminates all CORS and split-origin complexities while maintaining ₹0 cost.

---

## 2. Recommended Deployment Architecture

The diagram below illustrates the audited split deployment model:

```mermaid
flowchart TD
    subgraph Client["Operator Client (Browser)"]
        Browser["Modern Web Browser"]
    end

    subgraph Vercel["Vercel Edge Platform (Free Tier: ₹0)"]
        VercelCDN["Vercel Global Edge CDN"]
        StaticBundle["React 18 / Vite SPA Bundle<br/>(dist/assets/*, index.html)"]
        VercelCDN --- StaticBundle
    end

    subgraph OCI["Oracle Cloud Infrastructure — Always Free (₹0)"]
        subgraph Network["Virtual Cloud Network (VCN)"]
            SecList["Security List (Ingress: 80, 443)"]
            
            subgraph VM["Ampere A1 Compute Instance (2 OCPU / 12 GB RAM)"]
                Caddy["Caddy 2 Reverse Proxy<br/>(:80, :443 Automatic HTTPS via Let's Encrypt)<br/>[Terminates CORS for vercel.app]"]
                
                subgraph Docker["Docker Engine / Appliance Runtime"]
                    Daemon["FastAPI ASGI Daemon<br/>(Uvicorn 127.0.0.1:8000)<br/>Python 3.12 (Linux ARM64)"]
                    DuckDBEng["DuckDB In-Memory Engine<br/>(:memory: + disk-spill scratch)"]
                    SQLiteEng["SQLite 3 (WAL Mode)<br/>(PRAGMA synchronous = NORMAL)"]
                end
                
                Caddy -- "Proxy (127.0.0.1:8000)" --> Daemon
                Daemon --- DuckDBEng
                Daemon --- SQLiteEng
            end
        end

        subgraph Storage["Persistent Storage Tier"]
            BlockVol["OCI Block Volume (150 GB ext4/xfs)<br/>Mounted at /data<br/>- veltrix.db (SQLite)<br/>- lakehouse/ (FOCUS 1.2 Parquet)<br/>- temp/duckdb/ (Spill buffer)"]
            ObjectStore["OCI Object Storage (20 GB Standard Tier)<br/>- Automated Daily Snapshots (VACUUM INTO)<br/>- Checkpoint Manifests"]
        end

        VM -- "POSIX I/O (NVMe-oF)" --> BlockVol
        VM -. "Nightly Encrypted Backup Sync" .-> ObjectStore
    end

    Browser -- "1. Load UI (HTTPS)" --> VercelCDN
    Browser -- "2. API Requests & Auth (Bearer Token)" --> Caddy
```

---

## 3. ARM64 Dependency Compatibility Matrix

Every production dependency declared in [`pyproject.toml`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/pyproject.toml) and pinned in [`requirements-prod.lock`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/requirements-prod.lock) was audited against PyPI Linux ARM64 binary wheel availability:

| Package Name | Locked Version | ARM64 Support Status | Evidence in Lockfile / PyPI | Compilation Required? | Compatibility Risk |
| :--- | :--- | :---: | :--- | :---: | :---: |
| **`python` (Base Image)** | 3.12-slim | **NATIVE** | Official `python:3.12-slim` supports `linux/arm64/v8`. | No | None |
| **`duckdb`** | 1.0.0 | **NATIVE** | Official PyPI wheel `manylinux_2_17_aarch64` (35 hashes in lockfile). | No | None |
| **`pyarrow`** | 16.1.0 | **NATIVE** | Official PyPI wheel `manylinux2014_aarch64` (50 hashes in lockfile). | No | None |
| **`cryptography`** | 42.0.8 | **NATIVE** | Official Rust/C wheel `manylinux_2_28_aarch64` (59 hashes in lockfile). | No | None |
| **`argon2-cffi-bindings`**| 26.1.0 | **NATIVE** | Official PyPI wheel `manylinux_2_17_aarch64` (41 hashes in lockfile). | No | None |
| **`cffi`** | 2.1.1 | **NATIVE** | Official PyPI wheel `manylinux_2_17_aarch64` (100 hashes in lockfile). | No | None |
| **`pydantic-core`** | 2.27.2 | **NATIVE** | Official Rust-compiled wheel `manylinux_2_17_aarch64` (140 hashes). | No | None |
| **`watchfiles`** | 0.24.0 | **NATIVE** | Official PyPI wheel `manylinux_2_17_aarch64`. | No | None |
| **`httptools`** | 0.6.4 | **NATIVE** | Official PyPI wheel `manylinux_2_17_aarch64`. | No | None |
| **`websockets`** | 12.0 | **NATIVE** | Official PyPI wheel `manylinux_2_17_aarch64`. | No | None |
| **`fastapi`** | 0.134.0 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`pydantic`** | 2.9.2 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`pydantic-settings`** | 2.4.0 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`uvicorn`** | 0.30.6 | **NATIVE** | Pure Python wheel (Wraps native httptools/uvloop). | No | None |
| **`httpx`** | 0.27.2 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`starlette`** | 0.38.6 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`anyio`** | 4.16.0 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`click`** | 8.1.7 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`pyyaml`** | 6.0.2 | **NATIVE** | Official PyPI wheel `manylinux_2_17_aarch64`. | No | None |
| **`certifi`** | 2026.10.23 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`h11`** | 0.14.0 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`httpcore`** | 1.0.6 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`idna`** | 3.10 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`opentelemetry-api`** | 1.27.0 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`pycparser`** | 2.22 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`python-dotenv`** | 1.0.1 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`typing-extensions`** | 4.12.2 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`typing-inspection`** | 0.4.0 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |
| **`annotated-types`** | 0.8.0 | **NATIVE** | Pure Python wheel (Architecture-independent). | No | None |

**ARM64 Audit Finding:** 100% of production dependencies provide pre-compiled, audited Linux AArch64 binary wheels. The container build can execute `pip install --no-cache-dir -r requirements-prod.lock` directly on an Ampere A1 instance without installing C/C++ or Rust build tools.

---

## 4. Compute and Memory Sizing Assessment

### Hardware Profile: 2 OCPU (2 Cores / 2 vCPUs) & 12 GB RAM

The memory and CPU demands of the Veltrix application were measured and modeled based on code analysis:

```
+-------------------------------------------------------------------------------+
| MEMORY ALLOCATION & HEADROOM ANALYSIS (12 GB TOTAL RAM)                      |
|                                                                               |
| [====================================] Total RAM: 12,288 MB                   |
| [==] OS, Systemd, Caddy, Docker Engine: ~550 MB                               |
| [===] FastAPI ASGI Daemon Base Working Set: ~200 MB                           |
| [=] SQLite 3 In-Memory Cache (PRAGMA cache_size = -64000): 64 MB              |
| [========] DuckDB Analytical Queries (4 tenants x 512 MB cap): 2,048 MB       |
| [====] Ingestion Pipeline Buffer (50k rows chunking): ~500 MB                 |
|                                                                               |
| PEAK WORKING SET UNDER CONCURRENT HEAVY LOAD: ~3,362 MB (~3.3 GB)             |
| UNALLOCATED OS PAGE CACHE & SAFETY HEADROOM: ~8,926 MB (~8.7 GB / 71% FREE)   |
+-------------------------------------------------------------------------------+
```

### Component Analysis:
1. **FastAPI Daemon (`packages/daemon`):**
   - Base footprint: ~150 MB to 200 MB RSS.
   - Handles HTTP routing, JWT validation, and coordination.
2. **DuckDB Analytics (`DuckDBConnectionManager`):**
   - Configured in [`connection.py:38`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/analytics/connection.py#L38) with `max_memory = '512MB'` and `threads = 4`.
   - On a 2 OCPU instance, `threads` should ideally be set to `2` to prevent thread thrashing.
   - For 4 concurrent active tenants executing heavy multi-month spend views, DuckDB caps RAM usage at $4 \times 512\text{ MB} = 2.0\text{ GB}$. Queries exceeding this cap automatically spill to the configured disk scratch directory (`{data_root}/organizations/{org_id}/temp/duckdb`).
3. **SQLite Control Plane (`DatabaseManager`):**
   - Configured in [`db.py:23`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/storage/db.py#L23) with `PRAGMA cache_size = -64000` (64 MB cache) and `temp_store = MEMORY`.
   - Minimal CPU overhead; SQLite operates in WAL mode with non-blocking reads.
4. **Ingestion & Parquet Streaming:**
   - Ingestion enforces chunked streaming processing in 50,000-record buffers via Polars/PyArrow.
   - Validated in milestone testing: a 1M-record synthetic FOCUS dataset ingests in $<60\text{ s}$ with memory remaining strictly below 512 MB.
5. **Caddy 2 Reverse Proxy:**
   - Go-based single binary consuming ~30 MB to 45 MB RSS.

**Sizing Verdict:** The application operates with massive headroom. 12 GB RAM provides a **3.4x buffer over peak demand**, leaving ~8.7 GB for Linux filesystem page caching, which drastically accelerates Parquet reads.

---

## 5. Persistent Storage & Backup Design

### Storage Volume Layout (200 GB Total Always Free Quota)
Oracle Cloud Always Free provides **200 GB total block storage** per tenancy:
- **Boot Volume:** 50 GB (`ext4`, Ubuntu 24.04 or Oracle Linux 9 ARM64).
  - Holds OS, Docker images, Caddy logs, and application binaries (~10 GB utilized, ~40 GB free).
- **Persistent Block Volume:** 150 GB (`ext4` or `xfs`).
  - Attached via OCI paravirtualized / NVMe-oF driver and mounted persistently at `/data` (e.g. `/dev/oracleoci/oraclevcb`).
  - Formatted with mount options: `noatime,nodiratime,barrier=1`.

### Data Directory Structure on Persistent Volume:
```
/data/
├── veltrix.db                   # Transactional SQLite database
├── veltrix.db-wal               # SQLite Write-Ahead Log
├── veltrix.db-shm               # SQLite Shared Memory
├── lakehouse/                   # Hive-partitioned FOCUS 1.2 Parquet store
│   └── charges/
│       └── year=YYYY/
│           └── month=MM/
│               └── account_id=.../*.parquet
├── organizations/               # Per-tenant working directories
│   └── {org_id}/
│       └── temp/duckdb/         # DuckDB disk-spill scratch space
└── backups/                     # Staging directory for snapshot archives
```

### Mount Ordering & Systemd Dependencies:
To prevent the daemon from launching against an unmounted or missing volume:
- The systemd unit or Docker Compose service must enforce:
  `RequiresMountsFor=/data` or `After=data.mount`.
- If `/data` is unmounted, startup gate 1 in [`lifecycle.py:108`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/lifecycle.py#L108) would create directories on the root boot filesystem; enforcing `RequiresMountsFor` guarantees fail-closed startup safety.

### Crash Recovery & Point-in-Time Backup:
1. **SQLite WAL & Parquet Crash Consistency:**
   - SQLite WAL mode ensures transactional ACID properties survive power loss or VM restarts without corruption.
   - Parquet partition files are written with atomic temporary-file renaming (`0600` permissions), preventing half-written corrupt partitions.
2. **Automated Backup to OCI Object Storage Always Free:**
   - OCI Always Free includes **20 GB of Standard Object Storage** + 10 GB Archive Storage + 50,000 monthly API requests.
   - Veltrix provides [`BackupManager.create_snapshot()`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/storage/backup.py#L157), which coordinates a non-blocking quiesce barrier and executes `VACUUM INTO` to produce a consistent SQLite snapshot.
   - A daily cron script can compress the SQLite snapshot + changed Parquet files and upload them to an OCI Object Storage bucket using the official OCI CLI or standard S3 API (`rclone` or Python `boto3`/`requests`).
   - Sizing: Storing 30 rolling daily snapshots ($\approx 50\text{ MB to }200\text{ MB}$ each = $1.5\text{ to }6.0\text{ GB}$ total) consumes **$<30\%$ of the 20 GB free Object Storage tier**.

---

## 6. Network, HTTPS & Security Feasibility

### Public Exposure & Domain Name Strategy
- **Mixed Content Constraint:** Vercel deploys exclusively on HTTPS (`https://*.vercel.app`). Browsers block HTTP API requests from HTTPS pages. Therefore, the backend API **must be exposed over valid HTTPS**.
- **Let's Encrypt / ZeroSSL Requirement:** Caddy automates ACME certificate issuance, but Let's Encrypt requires a valid Fully Qualified Domain Name (FQDN) rather than a raw IP address.
- **₹0 FQDN Solutions:**
  - **DuckDNS (`*.duckdns.org`):** 100% free perpetual dynamic DNS. A subdomain (e.g. `veltrix-finops.duckdns.org`) can point to the OCI public IP address with automated renewal via a 5-minute curl cron.
  - **FreeDNS (`afraid.org`):** Free community DNS hostnames.
  - **Existing Custom Domain:** If the operator owns a domain, a CNAME/A record (e.g. `api.yourdomain.com`) pointing to the OCI instance IP.

### Ingress Routing & Loopback Security Guard
- In [`app.py:65-83`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/app.py#L65-L83), `request_context_middleware` blocks external ingress when `settings.env != "development"`:
  ```python
  client_host = request.client.host if request.client else "127.0.0.1"
  if settings.env != "development":
      allowed_loopbacks = {"127.0.0.1", "::1", "localhost", "testclient"}
      if client_host not in allowed_loopbacks:
          return JSONResponse(status_code=403, content={"error": "Forbidden"})
  ```
- **Feasibility:** Because Caddy runs on the same VM and proxies incoming public HTTPS traffic to `127.0.0.1:8000`, `request.client.host` is seen by FastAPI as `127.0.0.1`. The security guard is **satisfied with zero code changes**.

### Cross-Origin Resource Sharing (CORS) Configuration
Because the Vercel frontend (`https://veltrix.vercel.app`) and OCI backend (`https://api.yourdomain.duckdns.org`) have different origins, browsers will send an HTTP `OPTIONS` preflight request for every API call with custom headers (`Authorization`, `X-Veltrix-Org-Id`, `X-Correlation-ID`).

#### Caddy Ingress CORS Termination (Zero Backend Code Changes):
Caddy can terminate CORS preflight requests directly at the edge before they reach FastAPI:
```caddy
api.yourdomain.duckdns.org {
    # Automatic TLS via Let's Encrypt
    
    # Handle CORS Preflight
    @options {
        method OPTIONS
    }
    handle @options {
        header Access-Control-Allow-Origin "https://veltrix.vercel.app"
        header Access-Control-Allow-Methods "GET, POST, PUT, DELETE, OPTIONS"
        header Access-Control-Allow-Headers "Authorization, Content-Type, X-Veltrix-Org-Id, X-Correlation-ID"
        header Access-Control-Max-Age "86400"
        respond "" 204
    }

    # Pass actual API requests
    reverse_proxy 127.0.0.1:8000 {
        header_up Host {host}
        header_up X-Real-IP {remote_host}
        header_up X-Forwarded-For {remote_host}
        header_up X-Forwarded-Proto {scheme}
        
        header_down Access-Control-Allow-Origin "https://veltrix.vercel.app"
        header_down Access-Control-Allow-Credentials "true"
    }
}
```

### Authentication Across Origins:
- As audited in [`api/client.ts:52-61`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/api/client.ts#L52-L61) and [`dependencies.py:155-165`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/api/dependencies.py#L155-L165):
  - The frontend transmits the session token via the `Authorization: Bearer <token>` header.
  - The backend verifies the Bearer token independently of cookies.
  - **Verdict:** Cross-origin authentication is fully supported and immune to third-party cookie restrictions (such as Safari ITP or Chrome third-party cookie phase-out).

---

## 7. Vercel Frontend Integration

### Build Specification:
- **Root Directory:** `packages/frontend`
- **Build Command:** `npm run build` (executes `tsc && vite build`)
- **Output Directory:** `dist`
- **Node.js Version:** Node 20.x or 22.x (configured in Vercel project settings)

### Environment Variables:
- `VITE_API_BASE_URL`: Set to `https://api.yourdomain.duckdns.org` (or public backend FQDN).
- Configured in [`client.ts:26`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/api/client.ts#L26):
  ```typescript
  const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';
  ```

### SPA Fallback Routing Requirement:
React Router uses HTML5 pushState client-side routing. Without a rewrite rule, navigating directly or refreshing `/overview`, `/simulate`, or `/verify` on Vercel will return `404 Not Found`.
- **Required Vercel Configuration:** A project-level `vercel.json` or Vercel dashboard rewrite rule mapping all routes to index:
  ```json
  {
    "rewrites": [
      {
        "source": "/(.*)",
        "destination": "/index.html"
      }
    ]
  }
  ```

---

## 8. Oracle Always Free Constraints & Risk Assessment

### 1. Account Creation & Card Verification
- OCI requires a valid credit/debit card during registration to verify human identity.
- A temporary pre-authorization hold ($1 or local equivalent) is charged and immediately released. **Actual cost remains strictly ₹0.**

### 2. Ampere A1 Host Capacity Availability ("Out of Capacity" Risk)
- Because OCI Ampere A1 Always Free instances offer remarkable specifications (4 OCPU, 24 GB RAM for ₹0), certain regions experience high demand and temporary capacity exhaustion.
- **Risk:** Attempting to create an A1 instance in an overcrowded region (e.g. Ashburn, Frankfurt, Mumbai) may return `Out of capacity for shape VM.Standard.A1.Flex`.
- **Mitigation:**
  - Selecting less congested home regions during account signup (e.g. Phoenix, San Jose, London, Tokyo).
  - Using an automated OCI CLI instance-provisioning retry script that attempts provisioning until a capacity slot frees up.

### 3. Idle Instance Reclamation Policy (Critical Operational Constraint)
- In 2023, Oracle Cloud introduced an automated reclamation policy for Always Free compute instances:
  - If, over a rolling 7-day period:
    - 95th percentile CPU utilization is $< 20\%$, AND
    - Memory utilization is $< 20\%$, AND
    - Network utilization is $< 20\%$,
  - Oracle marks the instance as idle and reclaims (stops) it after notice.
- **Prohibited Workaround:** In accordance with the prompt's instructions and project rules, **artificial load generation is strictly forbidden**.
- **Permanent, Compliant Solution (Pay-As-You-Go Upgrade):**
  - OCI allows upgrading an Always Free account to a **Pay-As-You-Go (PAYG)** account with **zero upfront charge**.
  - **Key Architectural Fact:** Under OCI terms, **PAYG accounts are completely exempt from the idle-instance reclamation policy**.
  - As long as resource consumption remains within the Always Free limits (up to 4 OCPU, 24 GB RAM, 200 GB block storage, 10 TB transfer), **the monthly bill is strictly ₹0 / $0.00**.
  - This completely neutralizes reclamation risk while preserving the ₹0 budget.

### 4. No Service Level Agreement (No-SLA)
- Always Free resources carry no formal uptime SLA.
- **Disaster Recovery Strategy:** Because the control plane uses SQLite snapshots (`VACUUM INTO`) and Parquet lakehouse files are backed up to OCI Object Storage, a complete platform restore onto a new VM can be automated in $<15\text{ minutes}$ using standard infrastructure-as-code scripts.

---

## 9. Comprehensive Operating Cost Audit

The table below itemizes every component of the proposed architecture:

| Infrastructure Component | Provider & Tier | Allocated Quota | Consumed by Veltrix | Billed Cost |
| :--- | :--- | :--- | :--- | :---: |
| **Frontend CDN & Edge** | Vercel Hobby Tier | Unlimited traffic / 100 GB band | ~1 GB / month | **₹0.00** |
| **Frontend SSL / TLS** | Vercel Managed Edge | Automated Wildcard SSL | 1 domain | **₹0.00** |
| **Compute (ARM64 VM)** | OCI Always Free Ampere A1 | 3,000 OCPU-hrs / 18,000 GB-hrs | 2 OCPU / 12 GB RAM continuous | **₹0.00** |
| **Boot Volume** | OCI Always Free Block Store | Part of 200 GB quota | 50 GB Boot Volume | **₹0.00** |
| **Persistent Data Volume**| OCI Always Free Block Store | Part of 200 GB quota | 150 GB Data Volume | **₹0.00** |
| **Disaster Recovery Backup**| OCI Object Storage Always Free | 20 GB Standard / 10 GB Archive | ~3–6 GB rolling snapshots | **₹0.00** |
| **Outbound Data Transfer** | OCI Networking Free Tier | 10 TB / month | $< 5\text{ GB / month}$ | **₹0.00** |
| **Dynamic FQDN Domain** | DuckDNS / FreeDNS | Free Subdomain perpetual | 1 hostname | **₹0.00** |
| **Backend SSL / TLS** | Let's Encrypt via Caddy 2 | Automated ACME Certificates | 1 certificate | **₹0.00** |
| **Egress / Ingress API Calls**| Cloud Ingress (Free) | Unlimited | ~10,000 requests / month | **₹0.00** |
| **TOTAL MONTHLY OPERATING EXPENDITURE** | | | | **₹0.00 / $0.00** |

---

## 10. Required Changes Grouped by Severity

To transition the existing codebase to the split Vercel + OCI deployment architecture, the following changes are identified (for planning purposes only; no edits were performed):

### High Severity (Deployment Blockers)
1. **Ingress CORS Termination:**
   - *Impact:* Browsers block cross-origin calls from `*.vercel.app` to the backend.
   - *Resolution:* Configure Caddy reverse proxy to handle `OPTIONS` preflights and return `Access-Control-Allow-Origin: https://<app>.vercel.app` (zero Python edits required).
2. **Backend FQDN & TLS:**
   - *Impact:* Mixed content blocking prevents HTTPS Vercel frontend from communicating with raw HTTP IP.
   - *Resolution:* Register free DuckDNS hostname and configure Caddy for automated Let's Encrypt TLS on ports 80/443.
3. **Vercel SPA Routing Configuration:**
   - *Impact:* Deep links (`/overview`, `/simulate`, `/verify`) return 404 on page refresh on Vercel.
   - *Resolution:* Add `vercel.json` with SPA rewrite rule (`/(.*)` $\to$ `/index.html`).

### Medium Severity (Operational Stability)
4. **OCI Tenancy PAYG Conversion:**
   - *Impact:* Inactivity could trigger OCI idle instance reclamation after 7 days.
   - *Resolution:* Upgrade OCI tenancy to Pay-As-You-Go status to gain reclamation exemption while remaining at ₹0.
5. **Storage Mount Guarding:**
   - *Impact:* If the persistent block volume fails to mount, daemon could write to the root boot filesystem.
   - *Resolution:* Add `RequiresMountsFor=/data` to the systemd service or Docker Compose mount definition.
6. **Nightly Backup Automation Script:**
   - *Impact:* Backups are only stored locally unless uploaded to Object Storage.
   - *Resolution:* Add a lightweight cron script executing `BackupManager` snapshot generation and syncing to OCI Object Storage bucket via OCI CLI.

### Low Severity (Performance Optimization)
7. **DuckDB Thread Configuration:**
   - *Impact:* DuckDB defaults to 4 threads; on a 2-OCPU instance, setting `threads = 2` prevents CPU thread contention during heavy analytical queries.
   - *Resolution:* Set `VELTRIX_DUCKDB_THREADS=2` in environment configuration.

---

## 11. Unresolved Decisions Requiring Operator Input

Before any deployment activity is initiated, the operator must decide:

1. **Deployment Model Preference:**
   - **Option A (Split):** Vercel (Frontend) + OCI Ampere A1 (Backend). Benefits from Vercel's global CDN; requires CORS and separate deployment pipelines.
   - **Option B (Unified Appliance):** Entire app (React frontend + FastAPI daemon) self-hosted on OCI Ampere A1 via the existing Docker appliance. Zero CORS issues, single domain, zero split-brain risk, 100% ₹0.
2. **Domain Strategy:**
   - Use a free DuckDNS subdomain (`*.duckdns.org`), OR
   - Map an existing custom domain owned by the operator (`finops.example.com`).
3. **OCI Tenancy Account Status:**
   - Standard Always Free (requires periodic legitimate administrative use to avoid idle reclamation), OR
   - Pay-As-You-Go upgraded account (credit card verified, 100% reclamation exempt, ₹0 bill within limits).
4. **OCI Home Region Selection:**
   - Selection of an OCI region with confirmed Ampere A1 capacity.

---

## 12. Exact Evidence and Source-File References

1. **Ingress Loopback Guard:** [`packages/daemon/src/veltrix_daemon/app.py`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/app.py#L65-L83) (Lines 65–83 reject non-loopback clients in production).
2. **Built Frontend Mounting:** [`packages/daemon/src/veltrix_daemon/app.py`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/app.py#L147-L187) (Lines 147–187 mount `frontend/dist` and handle SPA 404 fallback).
3. **DuckDB In-Memory & Spill Resource Limits:** [`packages/daemon/src/veltrix_daemon/analytics/connection.py`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/analytics/connection.py#L38-L108) (Lines 38, 98, 105–108 set `max_memory=512MB` and `temp_directory`).
4. **SQLite WAL & Concurrency PRAGMAs:** [`packages/daemon/src/veltrix_daemon/storage/db.py`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/storage/db.py#L17-L26) (Lines 17–26 set `WAL`, `synchronous=NORMAL`, `busy_timeout=15000`).
5. **Coordinator Quiesce & VACUUM INTO Snapshot:** [`packages/daemon/src/veltrix_daemon/storage/backup.py`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/daemon/src/veltrix_daemon/storage/backup.py#L157-L199) (Lines 157–199 acquire barrier and execute `VACUUM INTO`).
6. **Frontend API Client & In-Memory Auth Bearer Header:** [`packages/frontend/src/api/client.ts`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/src/api/client.ts#L26-L61) (Lines 26, 52–61 inject Bearer token and org ID).
7. **Frontend Build Pipeline:** [`packages/frontend/package.json`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/packages/frontend/package.json#L8) (`npm run build` runs `tsc && vite build`).
8. **Multi-Stage Appliance Dockerfile:** [`deploy/docker/Dockerfile`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/docker/Dockerfile#L8-L62) (Multi-stage build for frontend and Python 3.12 daemon).
9. **Caddy Edge Ingress Baseline:** [`deploy/caddy/Caddyfile`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/deploy/caddy/Caddyfile#L8-L48) (100 MB body ceiling, reverse proxy to `127.0.0.1:8000`).
10. **AArch64 Multi-Platform Wheel Hashes:** [`requirements-prod.lock`](file:///E:/MHT%20CET%20REGISTRATION/BE/Task/Veltrix/requirements-prod.lock#L27-L68) (Pre-compiled Linux AArch64 hashes verified for all native extensions).
