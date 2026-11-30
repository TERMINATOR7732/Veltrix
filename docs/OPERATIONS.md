# Veltrix Operations & Administration Manual

This manual provides authoritative operational procedures for deploying, configuring, operating, monitoring, backing up, and troubleshooting **Veltrix** (v0.1.0) in local-first and enterprise environments.

---

## 1. System Overview & Deployment Topology

Veltrix is an open-source, local-first IBM Cloud FinOps and Infrastructure Optimization Intelligence platform. It provides deterministic cost attribution, econometric rightsizing, predictive forecasting, synthetic anomaly triage, and cryptographic verification of realized cost savings.

### Architectural Tiers

1. **Ingress Layer (Caddy Reverse Proxy):**
   - Listens by default on `127.0.0.1:8080`.
   - Terminates direct HTTP ingress and reverse-proxies API requests to the Python daemon.
   - Serves pre-built static React Single Page Application (SPA) assets with hardened security headers (CSP, HSTS, X-Content-Type-Options, X-Frame-Options).
   - Enforces an authoritative 100 MB request payload ceiling (`request_body max_size 100MB`).

2. **Application Daemon Layer (FastAPI / Python 3.12+):**
   - Listens by default on `127.0.0.1:8000`.
   - Provides stateless REST APIs guarded by Argon2id + Ed25519/HMAC-SHA256 JWT authentication, RBAC authorization, and CSRF origin validation.
   - Hosts asynchronous background tasks (dataset ingestion, lakehouse optimization, cache reconciliation).

3. **Storage Tier:**
   - **Transactional Control Plane:** Local SQLite 3 database (`data/veltrix.db` with WAL journal mode) by default, or an enterprise PostgreSQL 16 cluster with isolated role-based access (`veltrix_app_login` and `veltrix_auth_login`).
   - **Lakehouse Analytical Store:** Partitioned Apache Parquet store (`data/lakehouse`) adhering strictly to the FinOps Open Cost & Usage Specification (FOCUS 1.2).
   - **Raw Ingestion Vault:** Append-only SHA-256 content-addressable storage (`data/vault`) for immutable invoice record provenance.

---

## 2. Installation Procedures

### Prerequisites

- **Python Runtime:** Python 3.12 (officially qualified on Windows 11 AMD64; compatible with Python 3.13).
- **Virtual Environment Tool:** `venv` or `virtualenv`.
- **System Memory:** Minimum 2 GB RAM (4 GB recommended for large lakehouse queries).
- **Disk Storage:** Minimum 1 GB available storage for database, indexes, and Parquet partitions.

---

### Method A: Python Wheel Package Installation (Recommended)

The standalone binary wheel contains the entire daemon, built-in migration suite, command-line interface, and compiled static web assets.

```bash
# 1. Create and activate a clean isolated virtual environment
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS POSIX:
source .venv/bin/activate

# 2. Upgrade pip and build tools
python -m pip install --upgrade pip setuptools wheel

# 3. Install Veltrix standalone wheel (SQLite control plane)
pip install ./dist/veltrix-0.1.0-py3-none-any.whl

# 4. Verify installation
veltrix version
```

---

### Method B: PostgreSQL Support (`[postgres]` Extra)

To connect Veltrix to an external PostgreSQL 16 cluster:

```bash
pip install ./dist/veltrix-0.1.0-py3-none-any.whl[postgres]
```

This installs the binary `psycopg[binary]>=3.1.18` connector and connection pooling drivers.

---

### Method C: Source Distribution Installation (`sdist`)

For air-gapped environments or architectures compiling from source:

```bash
pip install ./dist/veltrix-0.1.0.tar.gz
```

---

## 3. Configuration & Environment Variables

Veltrix is configured using environment variables prefixed with `VELTRIX_` or an encrypted `.env` file located in the application working directory.

### Configuration Reference Table

| Variable | Default Value | Production Requirement | Description |
| :--- | :--- | :--- | :--- |
| `VELTRIX_ENV` | `development` | Mandatory: `production` | Runtime mode: `development`, `test`, or `production`. |
| `VELTRIX_PROFILE` | `standard` | Optional | Performance profile: `standard` or `constrained` (low-memory). |
| `VELTRIX_HOST` | `127.0.0.1` | Required | Daemon FastAPI bind IP address. |
| `VELTRIX_PORT` | `8000` | Required | Daemon listen port. |
| `VELTRIX_INGRESS_HOST` | `127.0.0.1` | Required | Caddy ingress proxy bind IP address. |
| `VELTRIX_INGRESS_PORT` | `8080` | Required | Caddy ingress listen port. |
| `VELTRIX_MAX_BODY_SIZE_MB` | `100` | Fixed (100) | Maximum request body ceiling in megabytes. |
| `VELTRIX_TRUSTED_ORIGINS` | `http://127.0.0.1:8080,...` | Required for UI | Comma-separated list or JSON array of allowed web origins for CSRF validation. |
| `VELTRIX_LOG_LEVEL` | `INFO` | Optional | Structured logging level: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`. |
| `VELTRIX_LOG_FORMAT` | `json` | Recommended: `json` | Log output format: `json` (production) or `text` (human-readable). |
| `VELTRIX_DATA_DIR` | `data` | Required | Root persistent data directory. |
| `VELTRIX_SQLITE_PATH` | `data/veltrix.db` | Derived | SQLite database path (derived automatically from `data_dir` if unset). |
| `VELTRIX_LAKEHOUSE_DIR` | `data/lakehouse` | Derived | Parquet lakehouse directory. |
| `VELTRIX_MASTER_KEY_SECRET` | *(insecure dev default)* | **Mandatory (>=32 chars)** | Cryptographic master key derivation secret for Argon2id credential encryption. |
| `VELTRIX_JWT_SECRET` | *(insecure dev default)* | **Mandatory (>=32 chars)** | Secret key used for signing and validating authentication tokens. |
| `VELTRIX_ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | Optional | Lifetime of bearer tokens in minutes. |
| `VELTRIX_SESSION_IDLE_HOURS` | `8` | Max 24 hours | Session inactivity timeout before re-authentication is required. |
| `VELTRIX_SESSION_MAX_HOURS` | `24` | Max 72 hours | Hard ceiling on continuous session lifetime. |
| `VELTRIX_BOOTSTRAP_ADMIN_EMAIL` | `admin@veltrix.local` | Required | Email address for initial root administrator account. |
| `VELTRIX_BOOTSTRAP_ADMIN_PASSWORD` | *(insecure dev default)* | **Mandatory (>=12 chars)** | Initial root administrator password during first startup. |
| `VELTRIX_BOOTSTRAP_ADMIN_ORG` | `Default Organization` | Optional | Initial default tenant organization name. |
| `VELTRIX_DATABASE_URL` | `None` (uses SQLite) | Optional (PostgreSQL) | Application connection string (`postgresql://...`). Requires `sslmode=require`. |
| `VELTRIX_AUTH_DATABASE_URL` | `None` | Mandatory if Postgres | Dedicated connection string for authentication pool (`veltrix_auth_login`). |
| `VELTRIX_MIGRATION_DATABASE_URL`| `None` | Optional | Privileged owner connection string used only during `veltrix db migrate`. |

---

## 4. Secret Generation & Storage

In production environments (`VELTRIX_ENV=production`), Veltrix enforces fail-closed startup validation. If insecure development defaults are detected, the daemon refuses to start.

### Generating High-Entropy Cryptographic Secrets

Run the following command to generate 256-bit cryptographically secure secrets:

```bash
# Generate 256-bit URL-safe secrets:
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### Production `.env` File Setup

Create `.env` in the root operating directory:

```bash
# Operational Mode
VELTRIX_ENV=production
VELTRIX_LOG_LEVEL=INFO
VELTRIX_LOG_FORMAT=json

# Network
VELTRIX_HOST=127.0.0.1
VELTRIX_PORT=8000
VELTRIX_INGRESS_HOST=127.0.0.1
VELTRIX_INGRESS_PORT=8080
VELTRIX_TRUSTED_ORIGINS=http://127.0.0.1:8080,http://localhost:8080

# Storage Paths
VELTRIX_DATA_DIR=/var/lib/veltrix/data

# Cryptographic Keys (Must be >= 32 characters)
VELTRIX_MASTER_KEY_SECRET=c8F3vL9xPq1mZ7yW4tB0rE6aD2uJ5kH8nC4vG7sM1oQ
VELTRIX_JWT_SECRET=k9N2bV5zX8wQ1mJ4tR7yP0sE3uL6aD8nC2vG4hF7oM5iT

# Initial Bootstrap Credentials
VELTRIX_BOOTSTRAP_ADMIN_EMAIL=admin@enterprise.internal
VELTRIX_BOOTSTRAP_ADMIN_PASSWORD=SuperSecureBootstrapPassword2026!
VELTRIX_BOOTSTRAP_ADMIN_ORG="Global Enterprise Operations"
```

### Securing File Permissions

Protect the `.env` file so only the service account can read it:

- **Linux / macOS:**
  ```bash
  chmod 600 .env
  chown veltrix:veltrix .env
  ```
- **Windows (PowerShell as Administrator):**
  ```powershell
  icacls .env /inheritance:r
  icacls .env /grant:r "$($env:USERNAME):(R,W)"
  ```

---

## 5. First Startup & Database Initialization

### Step 1: Initialize Database Schema

Before starting the daemon for the first time, initialize the relational schema:

```bash
# Check current database status
veltrix db status

# Initialize tables, views, and indexes
veltrix db init
```

*Note: In development and standard operations, the daemon also automatically validates and executes pending schema migrations on startup.*

### Step 2: Bootstrap Admin Account

On the first initialization of the database:
1. The daemon detects that no user accounts exist.
2. It automatically creates the bootstrap admin user defined by `VELTRIX_BOOTSTRAP_ADMIN_EMAIL` and `VELTRIX_BOOTSTRAP_ADMIN_PASSWORD`.
3. It provisions the default tenant organization (`VELTRIX_BOOTSTRAP_ADMIN_ORG`).
4. It assigns the `SUPER_ADMIN` role with full system privileges.

> [!IMPORTANT]
> Immediately log in as the bootstrap admin, provision operational administrator accounts for designated staff, and rotate or deactivate the initial bootstrap password.

### Step 3: Launch the Veltrix Daemon

To run the daemon directly from the CLI:

```bash
# Standard interactive foreground execution:
veltrix serve --host 127.0.0.1 --port 8000
```

---

## 6. Health Checks & Monitoring

Veltrix provides automated diagnostic endpoints for load balancers, orchestrators, and monitoring systems.

### HTTP Endpoints

- **Liveness Check (`GET /healthz`):**
  - Verifies that the HTTP event loop and process are alive.
  - Returns `{"status": "ok", "timestamp": "...", "version": "0.1.0"}` with HTTP 200.
  - Does not query backing databases (safe for high-frequency polling).

- **Readiness Check (`GET /readyz`):**
  - Validates active database connectivity, schema integrity, and storage read/write status.
  - Returns HTTP 200 when ready to accept traffic.
  - Returns HTTP 503 Service Unavailable if the control plane database is unreachable or locked.

### CLI Health Diagnostics

Operators can check system health directly from the terminal without external network tools:

```bash
# Run comprehensive health inspection
veltrix health

# Or inspect current environment and configuration
veltrix info
```

---

## 7. Billing Ingestion Workflows

Veltrix processes billing data conforming to the FinOps Open Cost & Usage Specification (FOCUS 1.2) or raw IBM Cloud usage extracts.

### Ingestion Constraints & Limits

- **Maximum File Ceiling:** 100 MB per batch.
- **Allowed Formats:** CSV, gzip-compressed CSV (`.csv.gz`), or Parquet (`.parquet`).
- **Idempotency:** Ingestion batches are hashed with SHA-256; re-uploading an identical batch produces an idempotent notice without duplicating costs.

### CLI Ingestion Procedure

```bash
# View past ingestion batches
veltrix ingest list

# Ingest a new billing file
veltrix ingest run --file /path/to/ibm_cloud_focus_billing_2026_11.csv
```

### Ingestion Pipeline Stages

1. **Validation & Hashing:** File size verified (<100 MB); SHA-256 fingerprint computed.
2. **Raw Vault Preservation:** Unaltered raw payload stored in immutable append-only vault (`data/vault`).
3. **FOCUS Normalization:** Column mapping and micro-dollar integer conversion (`1 USD = 1,000,000 µUSD`).
4. **Lakehouse Delta Partitioning:** Normalized rows written to daily/monthly partitioned Parquet files under `data/lakehouse`.
5. **Reconciliation & Anomaly Scans:** Instant ledger recalculation, baseline spend drift analysis, and automated anomaly detection.

---

## 8. Backup, Verification & Restore Procedures

Veltrix provides an integrated, non-blocking backup framework supporting point-in-time recovery.

### Procedure A: Create a Point-in-Time Backup

The backup engine utilizes atomic SQLite `VACUUM INTO` snapshots combined with snapshot isolation for the Parquet lakehouse:

```bash
# Create an atomic backup in the default backup directory
veltrix backup create

# Or specify a custom target backup path
veltrix backup create --backup-dir /mnt/secure-backups/veltrix
```

The output is a timestamped directory containing:
- `veltrix.db` (atomic, defragmented SQLite snapshot)
- `lakehouse/` (mirrored Parquet analytical datasets)
- `vault/` (raw invoice records)
- `manifest.json` (SHA-256 checksums of every file)

### Procedure B: Verify Backup Archive Integrity

Always verify backup snapshots prior to storage offload:

```bash
veltrix backup verify --target /mnt/secure-backups/veltrix/backup_20261130_120000
```

The verifier recalculates SHA-256 digests for all archive components against the signed manifest and verifies SQLite schema integrity.

### Procedure C: Restore from Backup

To restore data safely without overwriting live files in-place:

```bash
# Restore into an isolated staging directory for validation
veltrix backup restore \
  --target /mnt/secure-backups/veltrix/backup_20261130_120000 \
  --restore-dir /var/lib/veltrix/restore_test
```

After validating restored records, point `VELTRIX_DATA_DIR` to the restored folder and restart the service.

---

## 9. Upgrades & Schema Migrations

Veltrix uses an internal deterministic migration engine tracked in the `schema_migrations` table.

### Inspecting Migration State

```bash
veltrix db status
```

Displays applied migration version, timestamp, checksum, and pending migrations.

### Executing Migrations

```bash
veltrix db migrate
```

*For PostgreSQL deployments:* Schema migrations must be performed using the privileged migration connection URL (`VELTRIX_MIGRATION_DATABASE_URL`), as runtime application roles (`veltrix_app_login`) do not hold DDL privileges.

---

## 10. Clean Shutdown & Process Lifecycle

Veltrix handles standard operating system termination signals (`SIGINT` and `SIGTERM`) gracefully.

### Graceful Drain Sequence

1. The daemon intercepts the shutdown signal.
2. The readiness probe (`/readyz`) immediately transitions to returning HTTP 503, signaling reverse proxies to stop routing new requests.
3. In-flight HTTP requests and database transactions are allowed up to 15 seconds (`graceful_shutdown_timeout_sec`) to complete cleanly.
4. Connection pools (PostgreSQL or SQLite WAL connections) are flushed and closed.
5. Ingestion file handles and Parquet writers flush uncommitted blocks.
6. The PID lockfile (`daemon.pid`) is unlinked.

---

## 11. Troubleshooting & Diagnostics

### Diagnostic Command Reference

```bash
# 1. Output machine-readable diagnostics
veltrix info --json

# 2. Check spend anomalies directly from terminal
veltrix spend anomalies

# 3. Check rightsizing recommendations
veltrix resources rightsizing

# 4. Audit cryptographic savings ledger
veltrix savings audit
```

### Common Issues & Resolution Matrix

| Symptom / Error | Root Cause | Operator Resolution |
| :--- | :--- | :--- |
| **`Production security violation: VELTRIX_MASTER_KEY_SECRET must be configured...`** | Daemon started with `VELTRIX_ENV=production` while using default development secrets. | Generate 32+ character secrets using `python -c "import secrets; print(secrets.token_urlsafe(32))"` and set them in `.env`. |
| **`403 Forbidden: Missing required permission: resources:write`** | The authenticated user role (e.g. `VIEWER` or `BILLING_ADMIN`) lacks write privileges on resources. | Assign the user the `INFRASTRUCTURE_ANALYST` or `SUPER_ADMIN` role in Settings > Users. |
| **`403 Forbidden: Untrusted Origin`** | Request sent with an `Origin` header not registered in `VELTRIX_TRUSTED_ORIGINS`. | Add the domain or frontend IP to `VELTRIX_TRUSTED_ORIGINS` in `.env` (comma-separated). |
| **`413 Payload Too Large`** | Ingested billing export file exceeds the 100 MB ceiling. | Compress the CSV with gzip (`gzip -9 file.csv`), split the file into smaller time ranges, or upload in monthly batches. |
| **`database is locked (sqlite3.OperationalError)`** | Heavy concurrent write operations on SQLite while WAL mode is disabled. | Ensure SQLite database is hosted on a local SSD (not a networked NFS/SMB mount). Verify WAL mode is active (`PRAGMA journal_mode=WAL;`). |
| **`PostgreSQL connection rejected: db_expected_login_role cannot be administrative role`** | Configuration specifies `postgres`, `root`, or `veltrix_admin` as runtime login role. | Veltrix enforces least privilege. Provision dedicated non-admin roles: `veltrix_app_login` for app pool and `veltrix_auth_login` for auth pool. |

---

## 12. Operational Limitations & Boundaries

1. **Local-First Verification Scope:**
   - The current release candidate (v0.1.0) is officially tested and verified on **Windows 11 AMD64 with Python 3.12** running the local SQLite control plane.
   - Cross-platform deployments on Linux (Ubuntu 22.04) and macOS require running the automated GitHub Actions workflows (`.github/workflows/ci.yml`).
2. **PostgreSQL 16 Control Plane:**
   - The PostgreSQL storage adapter is architecturally complete, covered by 100% unit tests, and verified via structural contract tests.
   - Running against live remote PostgreSQL clusters requires provisioned database credentials and running `.github/workflows/postgres-integration.yml`.
3. **Deterministic Financial Computations:**
   - All financial operations use exact 64-bit integer micro-units (`µUSD`). No heuristic or floating-point rounding is applied to cost records.
