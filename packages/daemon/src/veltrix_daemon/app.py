"""FastAPI Application Factory for Veltrix Daemon.

Assembles application middleware, routes, exception handlers, and security guards.
"""

import contextlib
import ipaddress
import logging
import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from veltrix_daemon.config import Settings, get_settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.logging import configure_logging
from veltrix_daemon.middleware.csrf import CSRFOriginMiddleware
from veltrix_daemon.routes.analytics import router as analytics_router
from veltrix_daemon.routes.auth import router as auth_router
from veltrix_daemon.routes.health import router as health_router
from veltrix_daemon.routes.ingestion import router as ingestion_router
from veltrix_daemon.routes.organizations import router as org_router
from veltrix_daemon.routes.resources import router as resources_router
from veltrix_daemon.routes.savings import savings_router
from veltrix_daemon.routes.secrets import router as secrets_router
from veltrix_daemon.routes.simulation import router as simulation_router
from veltrix_daemon.routes.sources import router as sources_router

logger = logging.getLogger("veltrix_daemon.app")


def _is_allowed_ingress_client(
    client_host: str, allowed_spec: str, is_test_env: bool = False
) -> bool:
    """Validate client host against loopback defaults and configured ingress allowlist.

    In production, strictly validates IP loopback or CIDR subnets. Testclient synthetic
    identity is only permitted when running in a verified test environment.
    """
    if not client_host:
        return False
    host_clean = client_host.strip()
    if is_test_env and host_clean in {"localhost", "testclient"}:
        return True

    client_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    with contextlib.suppress(ValueError):
        client_ip = ipaddress.ip_address(host_clean)
    if client_ip is not None and client_ip.is_loopback:
        return True
    for raw_pattern in allowed_spec.split(","):
        pattern = raw_pattern.strip()
        if not pattern:
            continue
        if is_test_env and pattern in {"localhost", "testclient"} and host_clean == pattern:
            return True
        if client_ip is not None:
            try:
                if "/" in pattern:
                    if client_ip in ipaddress.ip_network(pattern, strict=False):
                        return True
                else:
                    if client_ip == ipaddress.ip_address(pattern):
                        return True
            except ValueError:
                continue
    return False


def _resolve_frontend_dist(settings: Settings) -> Path | None:
    """Resolve the built frontend SPA directory across packaged and monorepo layouts."""
    candidates: list[Path] = []
    if settings.frontend_dist_dir is not None:
        candidates.append(Path(settings.frontend_dist_dir))
    candidates.append(Path(__file__).resolve().parent / "frontend_dist")
    candidates.append(Path(__file__).resolve().parent.parent.parent.parent / "frontend" / "dist")

    resolved_candidates = [c.resolve() for c in candidates]
    for candidate in resolved_candidates:
        if candidate.is_dir() and (candidate / "index.html").is_file():
            return candidate
    for candidate in resolved_candidates:
        if candidate.is_dir():
            return candidate
    return None


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a Veltrix Daemon FastAPI application instance."""
    if settings is None:
        settings = get_settings()

    # Configure structured logging
    configure_logging(settings)

    app = FastAPI(
        title="Veltrix Local Daemon",
        description="Local-First IBM Cloud FinOps and Infrastructure Optimization Platform",
        version="0.1.0",
        docs_url="/docs" if settings.env == "development" else None,
        redoc_url=None,
        lifespan=lifespan,
    )

    # Attach settings to application state and register dependency override
    app.state.settings = settings
    app.state.is_alive = False
    app.state.is_ready = False
    app.state.db_provider = None
    app.state.db = None
    app.dependency_overrides[get_settings] = lambda: settings

    # Register Middlewares
    app.add_middleware(CSRFOriginMiddleware, settings=settings)

    @app.middleware("http")
    async def request_context_middleware(
        request: Request, call_next: Callable[[Request], Any]
    ) -> Response:
        """Enrich request with correlation ID and inject security headers."""
        correlation_id = request.headers.get("X-Correlation-ID", str(uuid.uuid4()))
        request.state.correlation_id = correlation_id

        # SCN-P07-2-001: Localhost Ingress Binding Verification Guard
        client_host = request.client.host if request.client else "127.0.0.1"
        is_test_env = settings.env == "test" or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        if settings.env != "development" and not _is_allowed_ingress_client(
            client_host, settings.allowed_ingress_hosts, is_test_env=is_test_env
        ):
            logger.warning(
                "Ingress security rejection: Direct non-localhost packet from %s blocked.",
                client_host,
                extra={"correlation_id": correlation_id},
            )
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={
                    "error": "Forbidden",
                    "message": "Direct external ingress rejected. Local loopback binding only.",
                    "correlation_id": correlation_id,
                },
            )

        try:
            response: Response = await call_next(request)
        except Exception as exc:
            logger.error(
                "Unhandled application exception: %s",
                exc,
                exc_info=True,
                extra={"correlation_id": correlation_id},
            )
            response = JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={
                    "error": "InternalServerError",
                    "message": "An internal server error occurred.",
                    "correlation_id": correlation_id,
                },
            )

        # Append standard security headers
        response.headers["X-Correlation-ID"] = correlation_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    # Global Exception Handler (Direct exception mapping)
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        if isinstance(exc, HTTPException):
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail},
                headers=getattr(exc, "headers", None),
            )

        correlation_id = getattr(request.state, "correlation_id", "unknown")
        logger.error(
            "Unhandled application exception: %s",
            exc,
            exc_info=True,
            extra={"correlation_id": correlation_id},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": "InternalServerError",
                "message": "An internal server error occurred.",
                "correlation_id": correlation_id,
            },
        )

    # Register Routers
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(org_router)
    app.include_router(secrets_router)
    app.include_router(sources_router)
    app.include_router(ingestion_router)
    app.include_router(analytics_router)
    app.include_router(resources_router)
    app.include_router(simulation_router)
    app.include_router(savings_router)

    # Mount Built Frontend SPA Assets (packaged wheel assets or monorepo dev build)
    frontend_dist = _resolve_frontend_dist(settings)
    if frontend_dist is not None and frontend_dist.is_dir():
        assets_dir = frontend_dist / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

        @app.get("/", include_in_schema=False)
        async def serve_index() -> Response:
            index_file = frontend_dist / "index.html"
            if index_file.is_file():
                return FileResponse(index_file)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Frontend assets not found.",
            )

        @app.exception_handler(404)
        async def spa_404_fallback(request: Request, exc: HTTPException) -> Response:
            path = request.url.path
            clean_path = path.lstrip("/")
            if (
                clean_path.startswith("api/")
                or path in ("/healthz", "/readyz")
                or clean_path.startswith("test-")
            ):
                return JSONResponse(
                    status_code=status.HTTP_404_NOT_FOUND,
                    content={"detail": getattr(exc, "detail", f"API endpoint '{path}' not found.")},
                )
            if clean_path:
                file_path = (frontend_dist / clean_path).resolve()
                if file_path.is_relative_to(frontend_dist) and file_path.is_file():
                    return FileResponse(file_path)
            index_file = frontend_dist / "index.html"
            if index_file.is_file():
                return FileResponse(index_file)
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={"detail": getattr(exc, "detail", f"Endpoint '{path}' not found.")},
            )

    return app
