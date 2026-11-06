"""Unit Tests for Health and Readiness Endpoints (SCN-P07-005)."""

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.routes.health import router


@pytest.mark.asyncio
async def test_healthz_liveness_endpoint() -> None:
    """Verify /healthz returns 200 OK and expected JSON schema."""
    test_app = FastAPI()
    test_app.state.is_alive = True
    test_app.include_router(router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app),
        base_url="http://127.0.0.1:8000",
    ) as ac:
        response = await ac.get("/healthz")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["app"] == "veltrix"
        assert data["version"] == "0.1.0"
        assert "timestamp" in data


@pytest.mark.asyncio
async def test_readyz_endpoint_ready() -> None:
    """Verify /readyz returns 200 OK when daemon is ready."""
    test_app = FastAPI()
    test_app.state.is_ready = True
    test_app.include_router(router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app),
        base_url="http://127.0.0.1:8000",
    ) as ac:
        response = await ac.get("/readyz")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ready"
        assert data["app"] == "veltrix"


@pytest.mark.asyncio
async def test_readyz_endpoint_not_ready() -> None:
    """Verify /readyz returns 503 when daemon is not yet ready."""
    test_app = FastAPI()
    test_app.state.is_ready = False
    test_app.include_router(router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app),
        base_url="http://127.0.0.1:8000",
    ) as ac:
        response = await ac.get("/readyz")
        assert response.status_code == 503
        data = response.json()
        assert data["status"] == "not_ready"
        assert "reason" in data
