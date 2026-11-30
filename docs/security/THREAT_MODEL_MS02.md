# VELTRIX — MILESTONE MS-02 THREAT MODEL
## Identity, Authentication, Organization Isolation & Cryptographic Keystore

**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  
**Subsystem:** Core Security Architecture & Multi-Tenant Boundary Enforcement  
**Milestone:** MS-02 / MS-02.2 Security Remediation  
**Date:** November 2026  
**Status:** REMEDIATED & 100% TEST-VERIFIED  
**Operating Cost:** Strictly ₹0 (Zero External Cloud Auth or SaaS Dependencies)

---

## 1. Executive Summary & Scope

Milestone MS-02 establishes the foundational security architecture for Veltrix. As a local-first platform designed to run in both single-user developer mode and multi-organization self-hosted appliances, Veltrix enforces strict tenant isolation, cryptographic credential security, and zero-trust capability-based authorization without requiring external commercial identity providers (such as Auth0 or Okta) or cloud databases.

This Threat Model defines:
1. Architectural trust boundaries.
2. Threat actor profiles and attack surfaces.
3. Subsystem threat analyses (STRIDE methodology).
4. Defense-in-depth mitigations implemented in MS-02 and verified in MS-02.2.
5. Residual risks and deferred milestone scope.

---

## 2. Trust Boundaries & System Architecture

```
                                  [ TRUST BOUNDARY 1: NETWORK INGRESS ]
+-----------------------------------------------------------------------------------------+
| Reverse Proxy (Caddy / Ingress)                                                          |
| - Strictly binds to loopback (127.0.0.1:8080) / Appliance IP                            |
| - Terminates TLS, strips spoofed headers, enforces X-Content-Type-Options: nosniff      |
+-----------------------------------------------------------------------------------------+
                                           |
                                  [ TRUST BOUNDARY 2: DAEMON LOOPBACK ]
                                           v
+-----------------------------------------------------------------------------------------+
| Veltrix FastAPI Daemon (127.0.0.1:8000)                                                  |
|                                                                                         |
|  [ In-Memory Authentication Rate Limiter ]                                              |
|  - Sliding-window velocity throttle before Argon2id computation (CPU DoS mitigation)   |
|                                                                                         |
|  [ Authentication Layer ]                                                               |
|  - Argon2id Password Hashing ($argon2id$v=19$m=65536,t=3,p=4$)                          |
|  - Constant-time dummy verification on unknown identities (timing-attack mitigation)    |
|  - Password verification performed before status check to prevent inactive user oracle  |
|  - Automatic password hash upgrade via needs_rehash on successful login                 |
|  - Cryptographically random 256-bit session tokens                                      |
|                                                                                         |
|  [ Tenant & Session Guard ]                                                             |
|  - Token stored as SHA-256 digest at rest (hmac.compare_digest verification)            |
|  - Anti-fixation token rotation on organization context switch                          |
|  - Enforced idle timeout (8h) & absolute maximum lifetime (24h)                         |
|  - Cookie max_age strictly aligned with configured session_idle_hours                   |
|                                                                                         |
|  [ Authorization & RBAC Engine ]                                                        |
|  - Default-deny capability evaluator across 7 roles and 14 granular permissions          |
|  - Separation of duties: PLATFORM_ADMIN stripped of tenant financial permissions        |
|  - Owner-only role change invariant: only ORG_OWNER can appoint/demote member roles      |
|  - Scoped TenantContext injected per request                                            |
|                                                                                         |
|  [ Cryptographic Keystore & Envelope Engine ]                                           |
|  - Master Key resolved from VELTRIX_MASTER_KEY                                          |
|  - Organization Key Encryption Key (KEK) derived via HKDF-SHA256 (RFC 5869)             |
|  - Genuine Envelope Encryption: Fresh random 256-bit DEK per secret                     |
|  - DEK wrapped with KEK via RFC 3394 / NIST SP 800-38F AES Key Wrap                     |
|  - AES-256-GCM envelope encryption with 96-bit random nonce and AAD binding             |
|  - Zero-downtime operational key rotation and re-encryption pipeline                    |
|  - Tamper-evident audit logging (SECRET_STORED, SECRET_REVEALED, SECRET_ROTATED)        |
+-----------------------------------------------------------------------------------------+
                                           |
                                  [ TRUST BOUNDARY 3: PERSISTENCE ]
                                           v
+-----------------------------------------+       +---------------------------------------+
| SQLite Database (WAL Mode, fsync)       |       | Organization Storage Directory Tree   |
| - users & memberships                   |       | data/organizations/{org_id}/          |
| - sessions (SHA-256 digests)            |       | - analytics, evidence, reports        |
| - encrypted_secrets (wrapped DEKs, AEAD)|       | - imports (raw, normalized, staging)  |
| - audit_events (tamper-evident log)     |       | Regex validation ^[a-zA-Z0-9_\-]+$    |
| - schema_migrations (atomic rollback)   |       | Strict path traversal defense         |
+-----------------------------------------+       +---------------------------------------+
```

---

## 3. Threat Actor Profiles

| Threat Actor | Access Level | Motivation | Capabilities |
|---|---|---|---|
| **External Network Attacker** | Network probe | Unauthorized access, data exfiltration | Port scans, credential stuffing, brute force, timing analysis, CPU exhaustion DoS |
| **Malicious Authenticated User (Tenant Insider)** | Valid account in Org A | Accessing Org B data, privilege escalation | Cross-tenant API parameter tampering, directory traversal, IDOR |
| **Compromised Low-Privilege Member** | Member of Org A (Viewer/Admin) | Lateral movement, credential theft | Calling unauthorized endpoints, extracting API keys, injecting memberships |
| **Local Host Insider** | Host OS file access | Recovering stored cloud secrets | Reading disk files, SQLite dumps, memory inspection |

---

## 4. STRIDE Subsystem Threat Analysis & Mitigations

### 4.1 Spoofing Identity

| Threat | Attack Vector | MS-02.2 Implemented Mitigation |
|---|---|---|
| **Credential Guessing / Brute Force** | Rapid login attempts against user accounts | In-memory sliding-window `AuthRateLimiter` enforces rate limits (max 10 req/min per IP/email) before invoking Argon2id, returning `429 Too Many Requests` with `Retry-After`. Argon2id parameters ($m=64\text{ MB}, t=3, p=4$) render GPU/ASIC brute forcing economically infeasible. Strict password complexity policy (12+ chars, mixed case, numbers, symbols, compromised password blacklist). |
| **User Enumeration via Timing** | Attacker measures response time differences between existing and non-existing email addresses | Constant-time execution: When an email is not found, `AuthService.login` executes a dummy Argon2id verification with calibrated cost parameters before raising `InvalidCredentialsError`, guaranteeing equivalent execution duration. |
| **Account Existence Enumeration Oracle** | Inactive accounts returning 403 on invalid passwords | `AuthService.login` validates the password *before* checking account status. Wrong passwords against inactive users return identical `401 Unauthorized` with generic error messages. 403 is returned only upon presenting valid credentials for an inactive account. |
| **Session Token Spoofing** | Guessing or forging session identifiers | Tokens generated using `secrets.token_urlsafe(32)` providing 256 bits of entropy from OS cryptographically secure pseudorandom number generators. |
| **Session Fixation** | Attacker sets a victim's session token prior to authentication | Token rotation: On organization switch or re-authentication, the previous session token hash is atomically replaced with a newly generated token, invalidating the old token immediately. |

### 4.2 Tampering with Data

| Threat | Attack Vector | MS-02.2 Implemented Mitigation |
|---|---|---|
| **Ciphertext Bit-Flipping in Keystore** | Modifying encrypted IBM Cloud API keys stored in SQLite | AES-256-GCM provides authenticated encryption. Any alteration to the ciphertext or 128-bit authentication tag raises `DecryptionError` and aborts retrieval immediately. |
| **Context Tampering / AAD Manipulation** | Copying an encrypted ciphertext from Org A to Org B | Associated Authenticated Data (AAD) binding: Ciphertext is cryptographically bound to `f"org:{org_id}"`. Decryption with mismatched AAD fails tag verification even if keys match. Verification error message is generic without leaking expected/actual AAD. |
| **Path Traversal Directory Escape** | Supplying `../../` or dot paths in organization identifiers | `OrganizationService.get_organization_storage_dir` enforces regex `^[a-zA-Z0-9_\-]+$` (length $\ge 2$), calls `.resolve()`, checks `org_dir != base_resolved`, and verifies `path.relative_to(base_dir)`. Rejects `.`, `..`, and path escapes immediately. |
| **Partial Migration Corruption** | Migration failure mid-file leaving partial tables | Migration runner executes statements within serializing atomic transactions, rolling back all schema changes completely upon any error. |

### 4.3 Repudiation

| Threat | Attack Vector | MS-02.2 Implemented Mitigation |
|---|---|---|
| **Unattributed Administrative Actions** | User denies adding/removing members or modifying credentials | Centralized `audit_events` persistence table records actor `user_id`, `organization_id`, `event_type`, client `ip_address`, and ISO UTC timestamp for all authentication, member, and secret operations. |
| **Unauthorized Secret Access / Rotation Denial** | Actor denies accessing or rotating credentials | Secret operations record `SECRET_STORED`, `SECRET_REVEALED`, `SECRET_DELETED`, and `SECRET_ROTATED` with tenant and user attribution. |

### 4.4 Information Disclosure

| Threat | Attack Vector | MS-02.2 Implemented Mitigation |
|---|---|---|
| **Database Compromise Credential Leakage** | Host SQLite file copied or exposed via backup leak | Zero plaintext credentials stored: Passwords stored as Argon2id hashes. Session tokens stored only as SHA-256 digests. Organization secrets stored as genuine envelope encryption artifacts (`wrapped_dek_hex`, ciphertext, nonce, tag). |
| **Cross-Tenant Data Leakage (IDOR)** | User in Org A specifies `org_id` of Org B in URL | Strict scoping: Endpoints compare route `{org_id}` against `context.organization_id`. Any mismatch returns `404 Not Found`, denying the existence of the foreign tenant and preventing cross-tenant leakage. |
| **Sensitive AAD String Disclosure** | Error messages revealing expected or actual AAD | `DecryptionError` outputs generic authentication verification failure without disclosing associated data strings. |

### 4.5 Denial of Service

| Threat | Attack Vector | MS-02.2 Implemented Mitigation |
|---|---|---|
| **CPU Exhaustion via Argon2id Flood** | Flooding login endpoint with compute-heavy hashing | In-memory sliding-window rate limiter throttles rapid burst traffic, short-circuiting requests before password hashing executes. |
| **Session Table Bloat** | Creating millions of unauthenticated or abandoned sessions | Idle expiration (8 hours) and absolute lifetime cap (24 hours). Expired and revoked sessions are pruned and rejected. Cookie `max_age` aligned with idle timeout. |
| **Database Concurrency Deadlocks** | Multi-threaded transactions deadlocking SQLite | SQLite configured in Write-Ahead Logging (WAL) mode with `PRAGMA busy_timeout=15000;`, enabling concurrent readers without blocking writers. |

### 4.6 Elevation of Privilege

| Threat | Attack Vector | MS-02.2 Implemented Mitigation |
|---|---|---|
| **Horizontal Escalation** | Member of Org A accessing Org B | Fail-closed tenant context: Membership must exist in `organization_memberships` for the specific organization. Non-members cannot switch or access tenant data. |
| **Platform Administrator Overreach** | Host platform admin accessing tenant financial records | Separation of duties: `PLATFORM_ADMIN` role stripped of tenant financial permissions (`costs:read`, `ledger:read`, `sources:manage`). Retains host and tenant administration (`system:admin`, `org:admin`) only. |
| **Vertical Escalation (Role Promotion)** | Regular admin appointing owners or modifying member roles | Owner-only invariant: Only an `ORG_OWNER` (or `PLATFORM_ADMIN`) can add members or modify member roles. An `ORG_ADMIN` attempting role manipulation receives `403 Forbidden`. |
| **Owner Takeover / Orphaned Organization** | Admin demoting or deleting the sole Organization Owner | Invariant enforcement: Demoting or removing an `ORG_OWNER` validates that at least one other active owner exists in the organization, preventing orphaned organizations. |

---

## 5. Cryptographic Key Lifecycle & Architecture

### 5.1 Key Hierarchy

1. **Root / Master Key (`VELTRIX_MASTER_KEY`):**
   - High-entropy 256-bit key supplied via environment variable or derived from pass-phrase using HKDF-SHA256 (`salt="veltrix-master-key-salt-v1"`, `info="veltrix-master-key-derivation"`).
   - Never written to disk or SQLite database.
2. **Organization Key Encryption Key (KEK):**
   - Derived deterministically per organization and key version using HKDF-SHA256 (RFC 5869):
     $$\text{KEK}_{\text{org}} = \text{HKDF-SHA256}(\text{IKM}=\text{MasterKey}, \text{Salt}=\text{OrgID}, \text{Info}=\text{"veltrix-org-kek-v"}\ ||\ \text{Version})$$
   - Cryptographically isolated: $\text{KEK}_{\text{OrgA}} \neq \text{KEK}_{\text{OrgB}}$.
   - Derived on-the-fly in memory; never persisted.
3. **Genuine Envelope Encryption Execution:**
   - For every stored secret, a fresh 256-bit cryptographically random Data Encryption Key (DEK) is generated via `os.urandom(32)`.
   - Plaintext encrypted using AES-256-GCM with fresh 96-bit nonce and AAD binding.
   - DEK wrapped with organization KEK using RFC 3394 / NIST SP 800-38F AES Key Wrap (`aes_key_wrap(kek, dek)` producing 40 bytes).
   - `EncryptedEnvelope` persists `key_version`, `wrapped_dek_hex`, `nonce_hex`, `ciphertext_hex`, `tag_hex`, `aad_text`.
4. **Operational Key Rotation & Re-encryption Pipeline:**
   - `SecretService.rotate_organization_secrets(org_id, new_version)`:
     - Iterates through all organization secrets.
     - Unwraps and decrypts under old version KEK.
     - Generates fresh DEK, re-encrypts plaintext under new DEK.
     - Wraps new DEK under target `new_version` KEK.
     - Persists all re-encrypted secrets inside an atomic database transaction (`BEGIN IMMEDIATE;`).
     - On write failure midway through rotation, transaction rolls back completely with zero changes to ciphertexts, wrapped DEKs, or key versions in SQLite.
     - Logs `SECRET_ROTATED` audit event only upon successful commit.

### 5.2 Service-Layer Authorization & Worker Scoping (MS-02.4)

1. **Elimination of Implicit Privilege (`context=None` Rejected):**
   - Every `SecretService` invocation strictly requires an explicit, authenticated context (`TenantContext` or `InternalWorkerContext`).
   - Missing or `None` contexts are rejected immediately with `SecurityServiceError`.
2. **Narrowly-Scoped Internal Worker Contexts (`InternalWorkerContext`):**
   - Background daemon tasks (e.g. billing ingestion workers) must possess an explicit `InternalWorkerContext`.
   - Each context specifies a bound `organization_id` and a whitelist of `allowed_operations` (e.g. `secrets:read`).
   - Cryptographically authenticated using HMAC-SHA256 derived from the daemon's master key (`self.key_manager.master_key`).
   - Prevents ordinary tenants or malicious actors from forging worker privileges or crossing tenant scopes.

---

## 6. Open Source Licensing Classification

| Package | Version | License | Classification | Status |
|---|---|---|---|---|
| `fastapi` | 0.162.2 | MIT | Permissive | Approved |
| `cryptography` | 50.0.2 | Apache-2.0 / BSD-3-Clause | Permissive | Approved |
| `argon2-cffi` | 25.1.0 | MIT | Permissive | Approved |
| `pydantic` | 2.14.3 | MIT | Permissive | Approved |
| `uvicorn` | 0.30.6 | BSD-3-Clause | Permissive | Approved |
| `certifi` | 2026.10.23 | MPL-2.0 | **Weak Copyleft** | Approved (Permitted, file-scoped, no viral propagation) |
| `pathspec` | 1.1.1 | MPL-2.0 | **Weak Copyleft** | Approved (Permitted, file-scoped, no viral propagation) |

---

## 7. Explicit Limitations & Deferred Scope

The following capabilities are deliberately deferred to subsequent milestones:
1. **Live Cloud API Connectivity (MS-03/MS-04):** IBM Cloud IAM and Billing ingestion engines.
2. **Analytical Storage (MS-03/MS-05):** DuckDB and FOCUS 1.2 Parquet lakehouse storage.
3. **Hardware Security Module (HSM) / Cloud KMS:** Enterprise appliance hardware key integration.
