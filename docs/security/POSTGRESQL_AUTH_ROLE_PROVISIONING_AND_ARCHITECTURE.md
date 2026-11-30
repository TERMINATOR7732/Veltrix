# Veltrix — PostgreSQL Dedicated Authentication Connection Architecture & Role Provisioning Guide

## 1. Executive Summary

This document specifies the PostgreSQL two-connection runtime architecture and role provisioning model for the Veltrix Daemon, implemented under **PR A3.2**.

To enforce least privilege and protect authentication boundaries, the Veltrix Daemon strictly isolates ordinary multi-tenant application operations from identity verification and session creation:
- **Feature Operations:** Run over `VELTRIX_DATABASE_URL` under the least-privileged runtime role `veltrix_app`. This role has zero access to password verifiers (`password_hash` column is revoked), cannot execute authentication or session-minting functions, and is constrained by row-level security (RLS).
- **Authentication Operations:** Run over `VELTRIX_AUTH_DATABASE_URL` under the isolated role `veltrix_auth`. This role connects via a dedicated login identity (`veltrix_auth_login`), assumes `veltrix_auth` via session-level role configuration, and executes only the functions required for credential verification, challenge management, and session minting.
- **Security Definer Bootstrap:** Internal schema objects created by migration `V005` execute as `veltrix_auth_definer` to safely manipulate security tables without granting table-level write permissions to runtime roles.

---

## 2. Architecture Overview & Role Segregation

### 2.1 Two-Connection Topography

```
+---------------------------------------------------------------------------------------+
|                                    VELTRIX DAEMON                                     |
|                                                                                       |
|   +------------------------------------+     +------------------------------------+   |
|   |    Ordinary Database Provider      |     |  Authentication Database Provider  |   |
|   |    (PostgresConnectionManager)     |     |   (PostgresAuthConnectionManager)  |   |
|   +------------------------------------+     +------------------------------------+   |
|                     |                                          |                      |
|                     | URL: VELTRIX_DATABASE_URL                | URL: VELTRIX_AUTH_   |
|                     | Login: veltrix_app_login                 |      DATABASE_URL    |
|                     | SSL: require/verify-full                 | Login:               |
|                     |                                          |   veltrix_auth_login |
|                     |                                          | SSL:                 |
|                     |                                          |   require/verify-full|
+---------------------|------------------------------------------|----------------------+
                      |                                          |
                      v                                          v
+---------------------------------------------------------------------------------------+
|                                  POSTGRESQL INSTANCE                                  |
|                                                                                       |
|   [Session User: veltrix_app_login]             [Session User: veltrix_auth_login]   |
|   [Current Role: veltrix_app]                   [Current Role: veltrix_auth]          |
|                                                                                       |
|   Permissions:                                  Permissions:                          |
|   - SELECT, INSERT, UPDATE on tenant tables     - EXECUTE veltrix_auth_get_verifier   |
|   - SELECT on users (EXCLUDING password_hash)   - EXECUTE veltrix_auth_challenge_     |
|   - Session revocation & touch functions          request                             |
|   - CANNOT read password hashes                 - EXECUTE veltrix_session_create      |
|   - CANNOT create sessions                      - CANNOT access general tenant data   |
|   - CANNOT read login challenges                - CANNOT bypass RLS                   |
|   - CANNOT assume veltrix_auth                  - Isolated connection pool            |
+---------------------------------------------------------------------------------------+
```

### 2.2 PostgreSQL Roles & Privileges Matrix

| Role Name | Login Allowed? | Superuser? | Bypass RLS? | Purpose | Direct Table Access | Function Execution Rights |
|---|---|---|---|---|---|---|
| `veltrix_app_login` | **YES** | **NO** | **NO** | Connection login identity for ordinary feature pool. | Inherits `veltrix_app`. | Standard feature operations. |
| `veltrix_app` | **NO** | **NO** | **NO** | Application runtime role with tenant RLS enforcement. | Tenant tables (RLS enforced). `users` (`password_hash` revoked). | `veltrix_session_touch`, `veltrix_session_revoke`, `veltrix_session_revoke_all_for_user`. |
| `veltrix_auth_login` | **YES** | **NO** | **NO** | Connection login identity for dedicated auth pool. | Granted membership in `veltrix_auth`. | Assumes `veltrix_auth` upon connection. |
| `veltrix_auth` | **NO** | **NO** | **NO** | Authentication execution role. | No direct table access to `auth_login_challenges` or `sessions`. | `veltrix_auth_get_verifier`, `veltrix_auth_challenge_request`, `veltrix_session_create`. |
| `veltrix_auth_definer` | **NO** | **NO** | **NO** | Security definer owner for V005 functions. | Owner of `auth_login_challenges`, `sessions`. | Internal function definer only. Never granted to login identities. |
| `veltrix_migrator` | **YES** | **NO** (or DDL admin) | N/A | Dedicated migration runner executing schema migrations. | Full DDL on schema `public`. | Schema migration execution only. |

---

## 3. Database Administrator (DBA) Provisioning Instructions

In production and staging environments, role creation and credential assignment are performed out-of-band by a privileged DBA before the Veltrix Daemon starts.

### 3.1 Step 1: Execute Schema Migrations

Run migrations `V001` through `V005` using the migration runner or a privileged migration role (`veltrix_migrator`). This creates the foundational tables, security definer roles (`veltrix_auth_definer`, `veltrix_auth`), RLS policies, and stored procedures.

### 3.2 Step 2: Provision Login Identities

Execute the following SQL as an administrator (e.g. `postgres`):

```sql
-- 1. Create the ordinary application login identity
CREATE ROLE veltrix_app_login WITH
    LOGIN
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOBYPASSRLS
    NOINHERIT
    PASSWORD 'STRONG_APP_PASSWORD_HERE';

-- Grant ordinary runtime role to the app login identity
GRANT veltrix_app TO veltrix_app_login;

-- 2. Create the dedicated authentication login identity
CREATE ROLE veltrix_auth_login WITH
    LOGIN
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOBYPASSRLS
    NOINHERIT
    PASSWORD 'STRONG_AUTH_PASSWORD_HERE';

-- Grant dedicated authentication role to the auth login identity
GRANT veltrix_auth TO veltrix_auth_login;

-- 3. Configure connection parameters and security limits
ALTER ROLE veltrix_app_login SET statement_timeout = '15s';
ALTER ROLE veltrix_auth_login SET statement_timeout = '5s';

-- 4. Mandatory Security Assertion: Ensure neither role has superuser or bypassrls
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname IN ('veltrix_app_login', 'veltrix_auth_login', 'veltrix_app', 'veltrix_auth')
          AND (rolsuper OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'CRITICAL: Runtime roles must not possess superuser or BYPASSRLS privileges';
    END IF;
END $$;
```

> [!IMPORTANT]
> **Credential Separation Mandate:**
> `veltrix_app_login` and `veltrix_auth_login` **must** have distinct usernames and passwords.
> `veltrix_app_login` must **never** be granted `veltrix_auth` or `veltrix_auth_definer`.
> `veltrix_auth_login` must **never** be granted `veltrix_app`.

---

## 4. Connection Lifecycle & Pool Safety

The Veltrix Daemon manages the authentication connection via `PostgresAuthConnectionManager` in `veltrix_daemon.storage.db`.

### 4.1 Connection Setup Hook (`configure_auth_connection`)

When a new connection is established in the auth pool:
```sql
SET ROLE veltrix_auth;
```
This sets `CURRENT_USER` to `veltrix_auth` while `SESSION_USER` remains `veltrix_auth_login`.

### 4.2 Connection Reset Hook & Transaction Return Cleanup (`reset_auth_connection`)

Before returning a connection to the pool or after an error:
```sql
RESET ALL;
SET ROLE veltrix_auth;
```
Combined with a transaction `ROLLBACK`, this guarantees:
- Any transaction state is discarded.
- Any temporary session variables or settings are cleared (`RESET ALL`).
- The effective role is deterministically restored to `veltrix_auth`.
- No borrower can leak authorization or session state to subsequent borrowers.

> [!IMPORTANT]
> **F-04 Elimination of Cleanup Suppression & Robust Recovery:**
> Previously, cleanup failures inside `transaction()` were wrapped in `suppress(Exception)`, allowing broken or poisoned connections to be returned to the pool silently.
> Under PR A3.2.2 remediation:
> 1. `with suppress(Exception)` has been removed from the transaction return path.
> 2. If session reset (`RESET ALL; SET ROLE ...`) fails on checkout return or within `reset_auth_connection`, the failure is logged with masked URLs, and `conn.close()` is immediately called on the underlying connection.
> 3. In `psycopg_pool`, a closed connection returned to the pool is marked as bad (`TransactionStatus.UNKNOWN`) and discarded/recreated rather than recycled.
> 4. If the transaction body raised an application exception (`tx_error`), that original exception is preserved and re-raised while the reset error is safely logged and the connection is closed.

### 4.3 Runtime Role Verification Gates

Upon pool initialization, `verify_runtime_role()` executes:
```sql
SELECT current_user, session_user;
SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = ...;
```
The manager enforces the following invariants:
1. **Effective Role (`CURRENT_USER`):**
   - For ordinary pool: must be exactly `veltrix_app`.
   - For auth pool: must be exactly `veltrix_auth`.
   - Must have `rolsuper == False` and `rolbypassrls == False`.
2. **Exact Login Identity (`SESSION_USER` - F-01 Remediated):**
   - For ordinary pool: must match `db_expected_login_role` (`veltrix_app_login`).
   - For auth pool: must match `auth_db_expected_login_role` (`veltrix_auth_login`).
   - Reject arbitrary login roles even if granted membership in `veltrix_app` or `veltrix_auth`.
   - Neither login role may belong to `FORBIDDEN_RUNTIME_ROLES` or cross-pool forbidden sets.
   - Neither login role may have `rolsuper == True` or `rolbypassrls == True`.
3. If any check fails, startup is aborted immediately (fails closed).

### 4.4 Fail-Closed Invariant Across All Environments (F-02 Remediated)

The two-pool authentication architecture is not an optional feature:
- Whenever PostgreSQL backend is active (`VELTRIX_DATABASE_URL` is set), the dedicated authentication provider (`VELTRIX_AUTH_DATABASE_URL`) is **mandatory across ALL environment modes** (`development`, `test`, `production`).
- In `production`, missing `VELTRIX_AUTH_DATABASE_URL` fails validation immediately at `Settings` instantiation.
- In `development` and `test`, if `VELTRIX_AUTH_DATABASE_URL` is absent, the daemon lifespan startup gate fails closed immediately with `DatabaseConfigurationError` before serving any traffic, cleanly tearing down the ordinary pool and releasing the PID lock.
- Setting `postgres_auth_enabled=False` when `database_url` is configured is explicitly rejected as a security violation.

### 4.5 Identity & Endpoint Collision Detection (F-03 Remediated)

Settings validation normalizes URLs (`normalize_url_for_identity_check`) to prevent misconfigured shared pools:
- Rejects identical raw connection strings.
- Rejects identical usernames across ordinary and authentication URLs.
- Rejects identical normalized endpoints (same host, port, database, and parameters).
- Handles default port `5432` vs explicit `:5432` equivalence.
- Normalizes query parameter ordering and case-insensitive hostnames.

> [!NOTE]
> **Static Endpoint Limitation:**
> Static URL comparison cannot determine whether two distinct hostnames (e.g. `primary.db.internal` vs `pooler.db.internal` or DNS CNAMEs) resolve to the same underlying database instance or cluster without active DNS resolution. Strict login role identity separation (`veltrix_app_login` vs `veltrix_auth_login`) provides defense-in-depth even if physical endpoints coincide.

### 4.6 Secret Masking

All connection URLs are sanitized before logging or inclusion in error messages via `mask_database_url()`:
- Credentials in `scheme://user:pass@host:port/dbname` are replaced with `***:***`.
- Sensitive query parameters (`password`, `secret`, `token`, `key`) are redacted.
- `PostgresAuthConnectionManager.__repr__()` outputs only safe connection properties (min/max size, sslmode, host, port, dbname), never credentials.

---

## 5. Security Model & Boundary Analysis

### 5.1 SQL Injection Threat Boundary

Consider an adversarial scenario where a vulnerability (e.g. SQL injection) occurs in an ordinary application feature endpoint:
- **Execution Context:** The injected query executes within the `veltrix_app` connection.
- **Password Hash Protection:** `veltrix_app` has column-level permissions on `users` excluding `password_hash`. A query `SELECT password_hash FROM users` returns `42501 permission denied for column password_hash`.
- **Function Execution Protection:** `veltrix_app` has `REVOKE ALL` on `veltrix_auth_get_verifier`, `veltrix_auth_challenge_request`, and `veltrix_session_create`. Invocations return `42501 permission denied for function ...`.
- **Role Elevation Protection:** `veltrix_app` is not granted `veltrix_auth`. Executing `SET ROLE veltrix_auth` returns `42501 permission denied to set role "veltrix_auth"`.
- **Challenge Table Protection:** `veltrix_app` has zero grants on `auth_login_challenges`.
- **Result:** An attacker exploiting SQL injection in a feature query **cannot** access password verifiers, cannot mint sessions, and cannot elevate privileges.

### 5.2 Ephemeral Challenge-Response Protocol

The session minting process requires an ephemeral HMAC assertion:
1. `AuthService` connects over the authentication connection (`veltrix_auth`).
2. Calls `veltrix_auth_challenge_request(p_email)` to generate an ephemeral `challenge_id`, `nonce`, and `auth_secret` (valid for 5 minutes).
3. Calls `veltrix_auth_get_verifier(p_email)` to retrieve the stored Argon2id verifier.
4. Verifies the user's password using Argon2id in application memory.
5. Computes the HMAC-SHA256 assertion:
   $$\text{assertion} = \text{HMAC-SHA256}(\text{auth\_secret},\, \text{challenge\_id} \mathbin{\Vert} \text{user\_id} \mathbin{\Vert} \text{nonce} \mathbin{\Vert} \text{session\_token\_hash} \mathbin{\Vert} \text{active\_org\_id})$$
6. Calls `veltrix_session_create(...)` with the assertion.
7. The database verifies the HMAC against the stored `auth_secret`, marks the challenge as used, and inserts the session row.
8. `auth_secret` is purged upon challenge completion or expiration.

### 5.3 In-Memory Boundary Disclosure

> [!NOTE]
> **Process-Level Trust Boundary Reality:**
> Both `VELTRIX_DATABASE_URL` and `VELTRIX_AUTH_DATABASE_URL` pools are hosted within the single Python Veltrix Daemon process.
> - **Guaranteed Protection:** Protects against SQL injection, privilege escalation via database channels, compromised application connection credentials, and accidental feature query over-reach.
> - **Limit of Protection:** An arbitrary Remote Code Execution (RCE) vulnerability inside the Python daemon memory space has access to process memory, and could theoretically read both connection strings from environment or configuration objects.
>
> In high-assurance production deployments requiring physical separation of authentication from feature serving, the authentication endpoints can be deployed as an independent authentication micro-daemon. The two-connection architecture established here provides the prerequisite database-level foundation for that separation.

---

## 6. Configuration Reference

| Environment Variable | Type | Default | Description |
|---|---|---|---|
| `VELTRIX_DATABASE_URL` | String | `None` (SQLite) | PostgreSQL URL for ordinary application feature queries (`veltrix_app_login`). |
| `VELTRIX_AUTH_DATABASE_URL` | String | `None` | PostgreSQL URL for dedicated authentication queries (`veltrix_auth_login`). |
| `VELTRIX_DB_EXPECTED_LOGIN_ROLE` | String | `veltrix_app_login` | Expected PostgreSQL login role identity for ordinary feature pool. |
| `VELTRIX_AUTH_DB_EXPECTED_LOGIN_ROLE` | String | `veltrix_auth_login` | Expected PostgreSQL login role identity for authentication pool. |
| `VELTRIX_AUTH_DB_POOL_MIN_SIZE` | Integer | `1` | Minimum pool size for auth connections (bounds: 1–50). |
| `VELTRIX_AUTH_DB_POOL_MAX_SIZE` | Integer | `5` | Maximum pool size for auth connections (bounds: 1–100). |
| `VELTRIX_AUTH_DB_POOL_TIMEOUT_SEC` | Float | `10.0` | Timeout in seconds waiting for an auth connection from pool. |
| `VELTRIX_AUTH_DB_CONNECT_TIMEOUT_SEC` | Integer | `10` | TCP connection timeout in seconds for auth connections. |
| `VELTRIX_AUTH_DB_SSLMODE` | String | `require` | Mandatory TLS mode (`require`, `verify-ca`, `verify-full`). |

### 6.1 Validation Rules

1. **F-02 Fail-Closed Invariant:** Whenever `VELTRIX_DATABASE_URL` is configured, `VELTRIX_AUTH_DATABASE_URL` is mandatory. In production it fails at settings validation; in development and test it fails closed at lifespan startup. `postgres_auth_enabled` cannot be `False` when `database_url` is configured.
2. **F-01 Identity Separation:** `db_expected_login_role` and `auth_db_expected_login_role` must be distinct, non-empty, and not in forbidden sets. URL usernames must match expected login roles if present.
3. **F-03 Collision Prevention:** `VELTRIX_AUTH_DATABASE_URL` cannot be identical to `VELTRIX_DATABASE_URL` across normalized representations (host, port, db, usernames, parameters).
4. **TLS Enforcement:** Insecure TLS modes (`disable`, `allow`, `prefer`) are strictly rejected.
5. **Pool Bounds:** Negative or zero pool sizes and timeouts are strictly rejected.
