# Milestone 01: Repository Architecture and Monorepo Structure

**Document ID:** `MS01_REPOSITORY_STRUCTURE`  
**Milestone:** MS-01  
**Project:** Veltrix — Local-First IBM Cloud FinOps and Infrastructure Optimization Platform  
**Target Root:** `E:\MHT CET REGISTRATION\BE\Task\Veltrix`  

---

## 1. Monorepo Organization

Veltrix is organized as a modular, local-first monorepo. This layout guarantees strict separation of concerns across runtime daemon services, domain intelligence engines, data storage systems, and edge networking.

```text
Veltrix/
│
├── packages/
│   ├── daemon/           # FastAPI ASGI runtime, configuration, logging, health probes (MS-01)
│   ├── core/             # Shared primitives, security policies & base error contracts (MS-02)
│   ├── storage/          # SQLite transactional engine, WAL PRAGMAs & schema migrations (MS-03)
│   ├── lakehouse/        # Embedded DuckDB engine, Hive partitioning & FOCUS 1.2 Parquet (MS-05)
│   ├── ingest/           # Streaming parser, Gzip decompression, FOCUS adapters (MS-04)
│   ├── analytics/        # Cost attribution, CUSUM drift detection & spend forecasting (MS-06)
│   ├── metrics/          # Prometheus metrics collection, 15-min rollups & retention (MS-07)
│   ├── optimizer/        # Rightsizing engine, Pareto solver, 14d hysteresis filter (MS-08)
│   ├── verifier/         # Synthetic Control Method (SCM, J>=19) & Callaway-Sant'Anna DiD (MS-09)
│   ├── ledger/           # SHA-256 Merkle tree & Ed25519 asymmetric signed ledger (MS-09)
│   └── frontend/         # React 18, Vite & Tailwind CSS workstation UI dashboard (MS-10)
│
├── tests/
│   ├── conftest.py       # Global pytest fixtures and temporary test environments
│   ├── unit/             # Unit test suite for configuration, logging, health, and lifecycle
│   ├── integration/      # Integration test suite for daemon bootstrap and Caddy ingress
│   └── scenarios/        # Executable acceptance and regression scenarios (SCN-P07-*)
│
├── deploy/
│   ├── caddy/            # Caddy 2 reverse proxy configuration (localhost:8080)
│   ├── systemd/          # Production systemd appliance service definition
│   └── docker/           # Docker Compose definition (init: true, read-only root)
│
├── docs/
│   ├── architecture/     # Architectural specifications, runtime models, ingress designs
│   ├── development/      # Local Windows development guides and verification manuals
│   └── milestones/       # Milestone completion reports, scenario traceability, license audits
│
├── scripts/              # PowerShell automation scripts (run_dev.ps1, run_tests.ps1, audit_deps.ps1)
├── .github/workflows/    # CI pipeline definition (Windows and Linux runners)
├── .gitignore            # Strict exclusions for secrets, databases, and build artifacts
├── .editorconfig         # Code formatting standards (LF endings, 4-space indent)
├── .env.example          # Non-sensitive configuration template
├── LICENSE               # Permissive MIT License (₹0 budget)
├── README.md             # Project overview and quickstart guide
└── pyproject.toml        # Pinned dependencies, Ruff, Mypy, and Pytest configuration
```

---

## 2. Package Responsibility Boundaries

| Package Path | Milestone Owner | Implementation State in MS-01 | Primary Responsibility |
|---|---|---|---|
| `packages/daemon` | **MS-01** | **FULLY IMPLEMENTED** | ASGI server lifecycle, typed configuration, JSON logging, health probes. |
| `packages/core` | **MS-02** | Scaffolded Boundary | Common domain primitives, value objects, and network isolation policies. |
| `packages/storage` | **MS-03** | Scaffolded Boundary | Transactional SQLite store, WAL mode, backup quiesce manager. |
| `packages/ingest` | **MS-04** | Scaffolded Boundary | Streaming billing ingestion, Gzip decompressor, FOCUS 1.0/IBM adapters. |
| `packages/lakehouse` | **MS-05** | Scaffolded Boundary | Parquet partition storage and DuckDB single-writer connection manager. |
| `packages/analytics` | **MS-06** | Scaffolded Boundary | Gardner–McKenzie + STL forecasting, CUSUM drift, cost attribution. |
| `packages/metrics` | **MS-07** | Scaffolded Boundary | Prometheus collector, 15-minute rollups, 90-day retention policies. |
| `packages/optimizer` | **MS-08** | Scaffolded Boundary | Multi-objective rightsizing engine, 25% headroom, 14-day hysteresis. |
| `packages/verifier` | **MS-09** | Scaffolded Boundary | Causal econometric savings verification (SCM $J \ge 19$, DiD pre-tests). |
| `packages/ledger` | **MS-09** | Scaffolded Boundary | SHA-256 Merkle tree chaining and Ed25519 cryptographic block signatures. |
| `packages/frontend` | **MS-10** | Scaffolded Boundary | React 18 / Tailwind CSS desktop dashboard and ledger audit portal. |

---

## 3. Boundary Invariants
1. **No Circular Dependencies:** Domain packages depend on `core`, but `core` never imports domain engines.
2. **Explicit Interfaces:** Each package exposes its public surface through its root `__init__.py`.
3. **Zero Fake Methods:** Unimplemented packages contain documentation only; no empty placeholder classes or mock business logic are introduced prior to their designated milestone.
