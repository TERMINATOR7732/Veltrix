# VELTRIX — PROMPT MS-01.1
# CADDY & EDGE INGRESS AUDIT REPORT

**Milestone:** MS-01.1  
**Document:** `MS01_1_CADDY_AND_INGRESS_AUDIT.md`  
**Audited Target:** `deploy/caddy/Caddyfile` and Edge Ingress Architecture  
**Project Root:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix`  
**Commit:** `ac2ba43c5842b7eca07d1f9bcecc1e23e704bac4`  
**Audit Date:** 2026-11-06  
**Auditor:** Antigravity Independent Quality & Systems Audit Agent  

---

## 1. Executive Summary

An architectural and technical audit was performed on the edge ingress configuration file (`deploy/caddy/Caddyfile`) and the network boundary architecture established in Milestone MS-01.

**Key Findings:**
1. **Loopback Binding Verified:** Ingress listener is strictly bound to `127.0.0.1:8080` by default. Zero public or LAN exposure is configured.
2. **Upstream Proxy Alignment:** Correctly targets Uvicorn ASGI daemon on `127.0.0.1:8000` with standard forwarding headers and upstream active health check (`/healthz` every 15s).
3. **Request Body Ceiling Ratified:** Ingress ceiling is set to `100MB` via `request_body { max_size 100MB }`. This accommodates the Prompt 08.1 ingestion policy: raw source archive files are capped at `50MB` at the application layer, with the extra `50MB` allocated for HTTP multipart/form-data MIME boundaries, base64 expansion, and request metadata.
4. **Security Headers Present:** Includes `nosniff`, `DENY` framing, `no-referrer`, and baseline strict CSP (`default-src 'self'; frame-ancestors 'none'`). Server identification is stripped (`-Server`).
5. **TLS Limitation Identified (`AUDIT-MS01-1-03`):** Caddy defaults to plain HTTP when bound to an explicit IP:port address (`127.0.0.1:8080`) without a `tls` directive. In native Windows development, `caddy.exe` is not installed, so no live TLS handshake or header delivery was tested.
6. **Syntax Compatibility:** Zero non-standard plugins or unsupported directives (e.g., `rate_limit`) were used, ensuring out-of-the-box compatibility with official upstream Caddy 2 releases.

---

## 2. Ingress Architecture & Parameter Analysis

### 2.1 Listener & Upstream Routing
```caddyfile
{$VELTRIX_INGRESS_HOST:127.0.0.1}:{$VELTRIX_INGRESS_PORT:8080} {
    log {
        output stdout
        format json
        level INFO
    }
    ...
    reverse_proxy 127.0.0.1:8000 {
        header_up Host {host}
        header_up X-Real-IP {remote_host}
        header_up X-Forwarded-For {remote_host}
        header_up X-Forwarded-Proto {scheme}

        health_uri /healthz
        health_interval 15s
        health_timeout 2s
    }
}
```
- **Evaluation:** Strict loopback isolation is enforced. If an administrator attempts to bind to an external interface without changing daemon middleware settings, the application-layer `LocalhostOnlyMiddleware` rejects external ingress with HTTP 403.
- **Upstream Health Checking:** Caddy actively queries `/healthz` every 15 seconds. If the Uvicorn daemon becomes unresponsive, Caddy stops routing requests and returns HTTP 502 Bad Gateway.

---

### 2.2 Ingress Ceiling vs Application File Limits

| Layer | Limit | Rationale | Spec Reference |
|---|---|---|---|
| **Caddy Ingress Proxy** | `100 MB` | Maximum total HTTP request payload stream accepted before connection termination. | Prompt 07 & Prompt 08.1 |
| **HTTP Multipart Overhead** | `~50 MB` | Base64 overhead, multipart boundaries, request headers, chunked framing buffers. | RFC 7578 / HTTP Architecture |
| **Application File Upload** | `50 MB` | Maximum size of uncompressed IBM Cloud billing archive or manual export archive. | Prompt 08.1 Ingestion Policy |
| **Parquet Chunk Streaming** | `10 MB` | In-memory micro-batch processing limit for Parquet ingestion. | Prompt 05 Data Architecture |

**Audit Conclusion:** The `100MB` proxy limit does **not** allow arbitrary 100MB data files into the database. It provides essential headroom for multipart encoding while application-level validation strictly enforces the 50MB file limit.

---

### 2.3 Security Headers & Hardening Directives

The following headers are configured on every response leaving Caddy:
- `X-Content-Type-Options: nosniff` — Prevents browsers from MIME-sniffing away from declared content types.
- `X-Frame-Options: DENY` — Prevents framing and clickjacking attacks.
- `Referrer-Policy: no-referrer` — Eliminates leakage of internal query strings or navigation paths.
- `Content-Security-Policy: default-src 'self'; frame-ancestors 'none';` — Blocks untrusted scripts and disallows framing.
- `-Server` — Strips the `Server: Caddy` response header to prevent server banner fingerprinting.

**Note on HSTS:** `Strict-Transport-Security` is intentionally omitted because the local loopback development environment runs over HTTP (`http://127.0.0.1:8080`). Injecting HSTS on loopback can pollute browser domain caches and disrupt local development. HSTS should only be enabled when deployed with external TLS domain certificates in production appliances.

---

## 3. TLS Verification & Limitation Audit (`AUDIT-MS01-1-03`)

Prompt 07 specified:
> "Caddy reverse proxy terminating TLS on loopback or domain ingress with strict security headers."

In the MS-01 implementation:
1. The Caddyfile binds to `http://127.0.0.1:8080`.
2. No `tls internal` (self-signed internal CA) or explicit certificates are configured.
3. In `tests/scenarios/test_ms01_scenarios.py`, the test only inspects the Caddyfile text for security headers and does not test TLS connectivity.
4. Caddy binary is not installed on the native Windows development workstation.

**Impact:** For native local development, running unencrypted over loopback (`127.0.0.1`) does not compromise security because network traffic never leaves the host kernel. However, marking SCN-P07-002 as "Passed for TLS" was an overstatement. This audit formally records this as an **accepted limitation (`AUDIT-MS01-1-03`)**.

---

## 4. Instructions for Live Caddy Validation

When deploying on Linux or when testing with a local Caddy executable:

```powershell
# 1. Format and validate Caddyfile syntax
caddy fmt --overwrite deploy\caddy\Caddyfile
caddy validate --config deploy\caddy\Caddyfile

# 2. Run Caddy in foreground
caddy run --config deploy\caddy\Caddyfile

# 3. Test HTTP request and inspect headers
curl -v http://127.0.0.1:8080/healthz

# Expected Headers:
# X-Content-Type-Options: nosniff
# X-Frame-Options: DENY
# Referrer-Policy: no-referrer
# Content-Security-Policy: default-src 'self'; frame-ancestors 'none';
```
