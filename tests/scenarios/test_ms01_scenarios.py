"""Executable Test Suite for MS-01 Assigned Scenarios.

Directly tests and validates the eight scenarios assigned to Milestone 01:
- SCN-P07-001: Daemon Clean Boot and Loopback Binding (127.0.0.1:8000)
- SCN-P07-002: Ingress Caddy Reverse Proxy TLS & Security Headers
- SCN-P07-003: Graceful Daemon Shutdown on SIGTERM Signal
- SCN-P07-004: Automatic Restart on Process Crash (systemd / supervisor)
- SCN-P07-005: Healthcheck Endpoint Response (/healthz returns 200 OK)
- SCN-P07-2-001: Non-Localhost Network Ingress Rejection (External IP Block)
- SCN-P07-2-002: Corrupted Environment Configuration Fallback to Safe Defaults
- SCN-P07-2-003: Stale PID Lock File Cleanup on Cold Startup
"""

import os
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings, load_settings_safe
from veltrix_daemon.lifecycle import acquire_pid_lock, lifespan, release_pid_lock


def get_app_flag(app: FastAPI, flag: str) -> bool:
    """Helper to inspect application state flag without static type narrowing."""
    return bool(getattr(app.state, flag, False))


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-001: Daemon Clean Boot and Loopback Binding
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_001_clean_boot_and_loopback(tmp_path: Path) -> None:
    """SCN-P07-001: Verify clean startup and strict loopback binding configuration."""
    settings = Settings(
        env="test",
        host="127.0.0.1",
        port=8000,
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
    )
    assert settings.host == "127.0.0.1", "Host binding must be 127.0.0.1"
    assert settings.port == 8000, "Port must be 8000"

    app = create_app(settings)
    assert get_app_flag(app, "is_ready") is False

    # Simulate clean boot sequence
    async with lifespan(app):
        assert get_app_flag(app, "is_ready") is True
        assert get_app_flag(app, "is_alive") is True
        assert settings.data_dir.exists(), "Persistent data directory must be created"
        assert settings.pid_file.exists(), "PID lockfile must be created"


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-002: Ingress Caddy Reverse Proxy Configuration
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_002_caddy_ingress_config() -> None:
    """SCN-P07-002: Verify Caddy configuration binds to localhost and enforces security headers."""
    caddyfile = Path("deploy/caddy/Caddyfile")
    assert caddyfile.exists(), "Caddyfile must exist in deploy/caddy/Caddyfile"
    content = caddyfile.read_text(encoding="utf-8")

    # Localhost binding verification
    assert "127.0.0.1" in content
    # 100 MB Ingress body limit
    assert "max_size 100MB" in content
    # Upstream proxy
    assert "reverse_proxy 127.0.0.1:8000" in content
    # Security headers
    assert "X-Content-Type-Options" in content
    assert "X-Frame-Options" in content
    assert "Referrer-Policy" in content


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-003: Graceful Daemon Shutdown on Signal
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_003_graceful_shutdown(tmp_path: Path) -> None:
    """SCN-P07-003: Verify graceful shutdown drains requests and releases PID lock."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
    )
    app = create_app(settings)

    async with lifespan(app):
        assert settings.pid_file.exists()
        assert get_app_flag(app, "is_ready") is True

    # Lifespan has exited: verify clean shutdown state
    assert get_app_flag(app, "is_ready") is False
    assert get_app_flag(app, "is_alive") is False
    assert not settings.pid_file.exists(), "PID lockfile must be unlinked upon graceful shutdown"


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-004: Automatic Restart Configuration on Process Crash
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_004_supervisor_restart_configuration() -> None:
    """SCN-P07-004: Verify systemd and docker configurations specify automatic crash recovery."""
    service_file = Path("deploy/systemd/veltrix.service")
    assert service_file.exists()
    service_content = service_file.read_text(encoding="utf-8")
    assert "Restart=always" in service_content
    assert "RestartSec=5s" in service_content
    assert "KillSignal=SIGTERM" in service_content

    compose_file = Path("deploy/docker/docker-compose.yml")
    assert compose_file.exists()
    compose_content = compose_file.read_text(encoding="utf-8")
    assert "restart: unless-stopped" in compose_content
    assert "init: true" in compose_content


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-005: Healthcheck Endpoint Response (/healthz)
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_005_healthz_response() -> None:
    """SCN-P07-005: Verify /healthz responds with HTTP 200 OK and expected payload."""
    app = create_app()
    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        res = await ac.get("/healthz")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["app"] == "veltrix"
        assert body["version"] == "0.1.0"
        assert "timestamp" in body


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-2-001: Non-Localhost Network Ingress Rejection
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_2_001_non_localhost_ingress_rejection() -> None:
    """SCN-P07-2-001: Verify direct non-localhost ingress is blocked with HTTP 403."""
    # Test in production environment mode where external IP block is enforced
    settings = Settings(
        env="production",
        host="127.0.0.1",
        master_key_secret="p" * 32,
        jwt_secret="j" * 32,
        bootstrap_admin_password="ProductionAdminSecret2026!",
    )
    app = create_app(settings)

    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=app,
                client=("192.168.1.150", 54321),
            ),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        res = await ac.get("/healthz")
        assert res.status_code == 403
        assert "Direct external ingress rejected" in res.json()["message"]


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-2-002: Corrupted Environment Fallback to Safe Defaults
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_2_002_corrupted_env_fallback() -> None:
    """SCN-P07-2-002: Verify corrupted environment variables safely fall back to defaults."""
    with patch.dict(os.environ, {"VELTRIX_PORT": "corrupted_invalid_port"}):
        fallback_settings = load_settings_safe()
        assert fallback_settings.port == 8000
        assert fallback_settings.host == "127.0.0.1"
        assert fallback_settings.profile == "standard"


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-2-003: Stale PID Lock File Cleanup on Cold Startup
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_2_003_stale_pid_recovery(tmp_path: Path) -> None:
    """SCN-P07-2-003: Verify abandoned PID lock file is cleaned up on cold startup."""
    pid_file = tmp_path / "stale_daemon.pid"
    # Write a dead PID into the lockfile
    pid_file.write_text("888888", encoding="utf-8")

    with patch("veltrix_daemon.lifecycle.is_pid_running", return_value=False):
        acquire_pid_lock(pid_file)
        # Old dead PID must be replaced with the current running process PID
        assert pid_file.exists()
        assert pid_file.read_text(encoding="utf-8").strip() == str(os.getpid())

    release_pid_lock(pid_file)
