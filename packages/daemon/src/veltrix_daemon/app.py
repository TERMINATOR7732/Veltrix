"""FastAPI Application Factory for Veltrix Daemon.

Assembles application middleware, routes, exception handlers, and security guards.
"""

import logging
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request, Response, status
from fastapi.responses import JSONResponse

from veltrix_daemon.config import Settings, get_settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.logging import configure_logging
from veltrix_daemon.routes.health import router as health_router

logger = logging.getLogger("veltrix_daemon.app")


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

    # Attach settings to application state
    app.state.settings = settings
    app.state.is_alive = False
    app.state.is_ready = False

    # Register Middlewares
    @app.middleware("http")
    async def request_context_middleware(
        request: Request, call_next: Callable[[Request], Any]
    ) -> Response:
        """Enrich request with correlation ID and inject security headers."""
        correlation_id = request.headers.get("X-Correlation-ID", str(uuid.uuid4()))
        request.state.correlation_id = correlation_id

        # SCN-P07-2-001: Localhost Ingress Binding Verification Guard
        client_host = request.client.host if request.client else "127.0.0.1"
        if settings.env != "development":
            allowed_loopbacks = {"127.0.0.1", "::1", "localhost", "testclient"}
            if client_host not in allowed_loopbacks:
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

    return app
