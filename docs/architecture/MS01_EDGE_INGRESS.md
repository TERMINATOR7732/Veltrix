# Milestone 01: Edge Ingress, Reverse Proxy & Network Isolation Architecture

**Document ID:** `MS01_EDGE_INGRESS`  
**Milestone:** MS-01  
**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  

---

## 1. Network Boundary & Localhost Isolation

In strict accordance with Prompt 02 and Prompt 07.2 security baselines, Veltrix operates inside a locked-down loopback perimeter:
- **Binding Address:** `127.0.0.1` (IPv4 Loopback) and `::1` (IPv6 Loopback).
- **Public Exposure:** Forbidden by default. No binding to `0.0.0.0` is permitted on unauthenticated host interfaces.
- **Port Allocations:**
  - `8080`: Caddy 2 Edge Reverse Proxy (Ingress Gateway)
  - `8000`: FastAPI ASGI Application Daemon (Internal Localhost Upstream)

```mermaid
flowchart LR
    subgraph Host["Host Machine Network Boundary"]
        Browser["Local Browser / CLI"] -->|HTTP / HTTPS Port 8080| Caddy["Caddy 2 Reverse Proxy<br/><b>127.0.0.1:8080</b><br/>Max Body Size: 100 MB"]
        Caddy -->|Proxy Upstream Port 8000| FastAPI["FastAPI ASGI Daemon<br/><b>127.0.0.1:8000</b>"]
    end
    
    External["External Network / LAN"] -.->|Attempt Connection| Blocked["BLOCKED: Non-Localhost Ingress Rejected"]
```

---

## 2. Ingress Request Sizing vs Application Sizing Hierarchy

A critical architectural distinction ratified in Prompt 08.1 (`AUDIT-P08-1-05`) is the multi-tiered payload sizing hierarchy:

| Sizing Dimension | Limit Ceiling | Enforcement Layer | Technical Rationale |
|---|---|---|---|
| **Reverse Proxy Request Body** | **100 MB** | Caddy `request_body max_size` | Allows multipart/form-data boundary overhead, large metadata headers, and chunked batch payloads without truncation. |
| **Compressed File Upload** | **50 MB** | FastAPI `/api/v1/ingest/upload` | Binds the maximum allowable size of a single uploaded `.csv.gz` or `.json.gz` billing archive. |
| **Uncompressed Decompression** | **500 MB** | Streaming Gzip Reader | Hard safety ceiling to protect against malicious "zip bomb" decompression attacks. |
| **Streaming Parser Chunk** | **50,000 rows** | Polars / Arrow Parser | Constrains working memory to $< 80 \text{ MB}$ per streaming chunk. |
| **Parquet Row Group** | **128,000 rows** | DuckDB / PyArrow Writer | Columnar compression and vectorization trade-off (~64 MB uncompressed). |

---

## 3. Caddy 2 Ingress Directives (`deploy/caddy/Caddyfile`)

```caddy
{$VELTRIX_INGRESS_HOST:127.0.0.1}:{$VELTRIX_INGRESS_PORT:8080} {
    log {
        output stdout
        format json
        level INFO
    }

    header {
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "no-referrer"
        Content-Security-Policy "default-src 'self'; frame-ancestors 'none';"
        -Server
    }

    request_body {
        max_size 100MB
    }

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

### 3.1 Directive Compliance Checks
- [x] Bound to localhost loopback `127.0.0.1`.
- [x] Strict security headers configured (`nosniff`, `DENY`, `no-referrer`).
- [x] 100 MB request ceiling configured.
- [x] Zero invalid directives: the unsupported core `rate_limit` directive is omitted.
