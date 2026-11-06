# Veltrix Daemon Package (`packages/daemon`)

## Responsibility
Core ASGI daemon application runtime for Veltrix. Provides:
- FastAPI application lifecycle management (startup and graceful shutdown).
- Centralized, strongly-typed environment configuration.
- High-performance structured JSON logging with sensitive token redaction.
- Local liveness and readiness health endpoints (`/healthz`, `/readyz`).
- Signal handling (SIGTERM/SIGINT) for clean resource teardown.

## Milestone Assignment
- **Primary Milestone:** MS-01 (Repository Initialization, Core Toolchain & Daemon Runtime)
- **Status in MS-01:** Fully implemented and tested.

## Public Interface
- `veltrix_daemon.main:app`: FastAPI application instance for ASGI servers (Uvicorn).
- `veltrix_daemon.app:create_app()`: Application factory.
- `veltrix_daemon.config:get_settings()`: Cached settings singleton.
- `veltrix_daemon.logging:configure_logging()`: Structured JSON logger setup.
