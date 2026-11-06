"""Liveness and Readiness Health Probes for Veltrix Daemon.

Provides /healthz (process liveness) and /readyz (initialization readiness)
endpoints adhering to SCN-P07-005.
"""

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, Response, status

router = APIRouter(tags=["Health & Diagnostics"])


@router.get(
    "/healthz",
    status_code=status.HTTP_200_OK,
    response_model=None,
    summary="Process Liveness Probe",
    description="Confirms that the FastAPI daemon process is alive and responding.",
)
async def liveness(request: Request) -> Response | dict[str, Any]:
    """Lightweight liveness probe with zero external I/O or database overhead."""
    is_alive: bool = getattr(request.app.state, "is_alive", True)
    if not is_alive:
        return Response(
            content='{"status":"terminating"}',
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            media_type="application/json",
        )

    return {
        "status": "ok",
        "app": "veltrix",
        "version": "0.1.0",
        "timestamp": datetime.now(UTC).isoformat(),
    }


@router.get(
    "/readyz",
    response_model=None,
    summary="Application Readiness Probe",
    description="Reports whether Veltrix Daemon startup gates and initialization are complete.",
)
async def readiness(request: Request, response: Response) -> dict[str, Any]:
    """Readiness probe evaluating operational readiness state."""
    is_ready: bool = getattr(request.app.state, "is_ready", False)

    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {
            "status": "not_ready",
            "app": "veltrix",
            "reason": "Daemon initialization in progress or failed",
            "timestamp": datetime.now(UTC).isoformat(),
        }

    settings = getattr(request.app.state, "settings", None)
    profile = settings.profile if settings else "standard"
    env = settings.env if settings else "development"

    return {
        "status": "ready",
        "app": "veltrix",
        "version": "0.1.0",
        "environment": env,
        "profile": profile,
        "timestamp": datetime.now(UTC).isoformat(),
    }
