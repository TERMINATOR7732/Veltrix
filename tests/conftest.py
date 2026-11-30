"""Pytest Global Fixtures for Veltrix Test Suite."""

import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan


@pytest.fixture(scope="session", autouse=True)
def ensure_synthetic_datasets() -> None:
    """Ensure the 22-dataset synthetic library exists before scenario test execution."""
    manifest = Path("data/synthetic/manifests/library_manifest.json")
    if not manifest.exists():
        gen_script = Path("scripts/generate_synthetic_datasets.py")
        if gen_script.exists():
            subprocess.run([sys.executable, str(gen_script)], check=True)


@pytest.fixture(autouse=True)
def reset_rate_limiter() -> None:
    """Reset rate limiter state before every test to prevent cross-test leakage."""
    from veltrix_daemon.security.rate_limiter import default_auth_rate_limiter

    default_auth_rate_limiter.reset()


@pytest.fixture
def temp_dir(tmp_path: Path) -> Path:
    """Provide a deterministic temporary directory for isolated file operations."""
    return tmp_path


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Generate isolated test settings pointing to temporary file paths."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        env="test",
        profile="standard",
        host="127.0.0.1",
        port=8000,
        ingress_host="127.0.0.1",
        ingress_port=8080,
        max_body_size_mb=100,
        log_level="DEBUG",
        log_format="json",
        data_dir=data_dir,
        lakehouse_dir=data_dir / "lakehouse",
        sqlite_path=data_dir / "veltrix_test.db",
        pid_file=tmp_path / "test_daemon.pid",
        master_key_secret="test_master_key_secret_for_unit_tests_only",
        jwt_secret="test_jwt_secret_for_unit_tests_only",
        graceful_shutdown_timeout_sec=5,
    )


@pytest.fixture
def app(test_settings: Settings) -> FastAPI:
    """Create a test FastAPI application instance."""
    return create_app(test_settings)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide an asynchronous HTTP client for testing the FastAPI application."""
    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac
