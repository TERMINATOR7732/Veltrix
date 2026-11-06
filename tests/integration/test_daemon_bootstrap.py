"""Integration Tests for Daemon Application Bootstrap and Lifecycle."""

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan


def get_app_flag(app: FastAPI, flag: str) -> bool:
    """Helper to inspect application state flag without static type narrowing."""
    return bool(getattr(app.state, flag, False))


@pytest.mark.asyncio
async def test_application_bootstrap_and_lifespan(tmp_path: Path) -> None:
    """Verify application boots, initializes state, and shuts down cleanly."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "app.pid",
    )
    app = create_app(settings)

    # Before lifespan
    assert get_app_flag(app, "is_alive") is False
    assert get_app_flag(app, "is_ready") is False

    # During lifespan
    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        assert get_app_flag(app, "is_alive") is True
        assert get_app_flag(app, "is_ready") is True
        assert settings.data_dir.exists()
        assert settings.pid_file.exists()

        res = await ac.get("/healthz")
        assert res.status_code == 200
        assert "X-Correlation-ID" in res.headers
        assert res.headers["X-Content-Type-Options"] == "nosniff"
        assert res.headers["X-Frame-Options"] == "DENY"

    # After lifespan (graceful shutdown complete)
    assert get_app_flag(app, "is_ready") is False
    assert not settings.pid_file.exists()


@pytest.mark.asyncio
async def test_unhandled_exception_sanitization(test_settings: Settings) -> None:
    """Verify unhandled exceptions return sanitized 500 responses without leaking traces."""
    app = create_app(test_settings)

    # Add a route that deliberately throws an unhandled error
    @app.get("/test-error")
    async def error_route() -> None:
        raise RuntimeError("Sensitive internal database connection string: db://user:pass@host")

    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        res = await ac.get("/test-error")
        assert res.status_code == 500
        data = res.json()
        assert data["error"] == "InternalServerError"
        # Verify the sensitive error text is NOT leaked in the HTTP response
        assert "pass@host" not in res.text
        assert "correlation_id" in data
