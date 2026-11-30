"""Release candidate qualification tests for production config safety and metadata."""

from __future__ import annotations

import contextlib
import io
import json
import logging
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from veltrix_daemon.app import create_app
from veltrix_daemon.cli.handlers import EXIT_ERROR, EXIT_SUCCESS
from veltrix_daemon.cli.main import main as cli_main
from veltrix_daemon.config import Settings, get_settings, load_settings_safe


def _run_cli(args: list[str]) -> tuple[int, str, str]:
    """Run CLI main() with captured stdout and stderr."""
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with (
        contextlib.redirect_stdout(out_buf),
        contextlib.redirect_stderr(err_buf),
        patch.object(sys, "argv", ["veltrix", *args]),
    ):
        code = cli_main(args)
    return code, out_buf.getvalue(), err_buf.getvalue()


def test_production_rejects_missing_and_weak_master_key_without_leaking(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify missing or weak VELTRIX_MASTER_KEY_SECRET fails closed without leaking secrets."""
    monkeypatch.setenv("VELTRIX_ENV", "production")
    monkeypatch.delenv("VELTRIX_MASTER_KEY_SECRET", raising=False)
    monkeypatch.setenv("VELTRIX_JWT_SECRET", "disposable-test-jwt-secret-value-at-least-32-chars")
    monkeypatch.setenv("VELTRIX_BOOTSTRAP_ADMIN_PASSWORD", "DisposableAdmin!2026#Safe")
    get_settings.cache_clear()

    try:
        with caplog.at_level(logging.CRITICAL):
            with pytest.raises(ValueError, match="VELTRIX_MASTER_KEY_SECRET"):
                load_settings_safe()
            code, out, err = _run_cli(["info"])
            assert code == EXIT_ERROR
            assert "VELTRIX_MASTER_KEY_SECRET" in err
            assert "development_master_key_secret_not_for_prod" not in out
            assert "development_master_key_secret_not_for_prod" not in err

        # Weak short secret must fail closed and never echo back in errors or logs
        weak_master = "weak-master-sentinel-99"
        monkeypatch.setenv("VELTRIX_MASTER_KEY_SECRET", weak_master)
        get_settings.cache_clear()
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ValueError, match="at least 32 characters"):
                load_settings_safe()
            code2, out2, err2 = _run_cli(["info"])
            assert code2 == EXIT_ERROR
            combined = out2 + err2 + caplog.text
            assert weak_master not in combined
    finally:
        get_settings.cache_clear()


def test_production_rejects_missing_and_weak_jwt_secret_without_leaking(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify missing or weak VELTRIX_JWT_SECRET fails closed without leaking secrets."""
    monkeypatch.setenv("VELTRIX_ENV", "production")
    monkeypatch.setenv("VELTRIX_MASTER_KEY_SECRET", "disposable-test-master-key-value-32chars-min")
    monkeypatch.delenv("VELTRIX_JWT_SECRET", raising=False)
    monkeypatch.setenv("VELTRIX_BOOTSTRAP_ADMIN_PASSWORD", "DisposableAdmin!2026#Safe")
    get_settings.cache_clear()

    try:
        with pytest.raises(ValueError, match="VELTRIX_JWT_SECRET"):
            load_settings_safe()
        code, _, err = _run_cli(["info"])
        assert code == EXIT_ERROR
        assert "VELTRIX_JWT_SECRET" in err

        weak_jwt = "weak-jwt-sentinel-88"
        monkeypatch.setenv("VELTRIX_JWT_SECRET", weak_jwt)
        get_settings.cache_clear()
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ValueError, match="at least 32 characters"):
                load_settings_safe()
            code2, out2, err2 = _run_cli(["info"])
            assert code2 == EXIT_ERROR
            combined = out2 + err2 + caplog.text
            assert weak_jwt not in combined
    finally:
        get_settings.cache_clear()


def test_production_rejects_default_bootstrap_password(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify production rejects default or weak bootstrap admin passwords."""
    monkeypatch.setenv("VELTRIX_ENV", "production")
    monkeypatch.setenv("VELTRIX_MASTER_KEY_SECRET", "disposable-test-master-key-value-32chars-min")
    monkeypatch.setenv("VELTRIX_JWT_SECRET", "disposable-test-jwt-secret-value-at-least-32-chars")
    monkeypatch.delenv("VELTRIX_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    get_settings.cache_clear()

    try:
        with pytest.raises(ValueError, match="VELTRIX_BOOTSTRAP_ADMIN_PASSWORD"):
            load_settings_safe()

        weak_pw = "ShortPw1!"
        monkeypatch.setenv("VELTRIX_BOOTSTRAP_ADMIN_PASSWORD", weak_pw)
        get_settings.cache_clear()
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            with pytest.raises(ValueError, match="at least 12 characters"):
                load_settings_safe()
            assert weak_pw not in caplog.text
    finally:
        get_settings.cache_clear()


def test_production_valid_disposable_secrets_start_and_redact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify valid production config permits startup and never leaks secrets anywhere."""
    master_secret = "rc-disposable-master-key-sentinel-0001-min32"
    jwt_secret = "rc-disposable-jwt-signing-sentinel-0002-min32"
    admin_pw = "RcDisposable!Pass2026#"
    data_dir = tmp_path / "prod_data"

    monkeypatch.setenv("VELTRIX_ENV", "production")
    monkeypatch.setenv("VELTRIX_MASTER_KEY_SECRET", master_secret)
    monkeypatch.setenv("VELTRIX_JWT_SECRET", jwt_secret)
    monkeypatch.setenv("VELTRIX_BOOTSTRAP_ADMIN_PASSWORD", admin_pw)
    monkeypatch.setenv("VELTRIX_DATA_DIR", str(data_dir))
    get_settings.cache_clear()

    try:
        with caplog.at_level(logging.DEBUG):
            code_init, out_init, err_init = _run_cli(["db", "init", "--json"])
            assert code_init == EXIT_SUCCESS, err_init

            code_info, out_info, err_info = _run_cli(["info", "--json"])
            assert code_info == EXIT_SUCCESS, err_info
            assert json.loads(out_info)["environment"] == "production"

            code_stat, out_stat, err_stat = _run_cli(["status", "--json"])
            assert code_stat == EXIT_SUCCESS, err_stat
            assert json.loads(out_stat)["overall_health"] == "HEALTHY"

            prod_settings = get_settings()
            app = create_app(prod_settings)
            with TestClient(app) as client:
                hz = client.get("/healthz")
                rz = client.get("/readyz")
                assert hz.status_code == 200
                assert rz.status_code == 200
                assert rz.json()["environment"] == "production"

                combined_outputs = "\n".join(
                    [
                        out_init,
                        err_init,
                        out_info,
                        err_info,
                        out_stat,
                        err_stat,
                        hz.text,
                        rz.text,
                        caplog.text,
                    ]
                )
                for secret_val in (master_secret, jwt_secret, admin_pw):
                    assert secret_val not in combined_outputs
    finally:
        get_settings.cache_clear()


def test_safe_informational_commands_usable_without_production_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify --version, version, and --help work in prod mode without secrets while serve fails."""
    monkeypatch.setenv("VELTRIX_ENV", "production")
    monkeypatch.delenv("VELTRIX_MASTER_KEY_SECRET", raising=False)
    monkeypatch.delenv("VELTRIX_JWT_SECRET", raising=False)
    monkeypatch.delenv("VELTRIX_BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    get_settings.cache_clear()

    try:
        c_flag, out_flag, _ = _run_cli(["--version", "--json"])
        assert c_flag == EXIT_SUCCESS
        assert json.loads(out_flag)["version"] == "0.1.0"

        c_sub, out_sub, _ = _run_cli(["version", "--json"])
        assert c_sub == EXIT_SUCCESS
        assert json.loads(out_sub)["version"] == "0.1.0"

        c_help, out_help, _ = _run_cli(["--help"])
        assert c_help == EXIT_SUCCESS
        assert "usage: veltrix" in out_help.lower()

        c_serve, _, err_serve = _run_cli(["serve"])
        assert c_serve == EXIT_ERROR
        assert "Configuration error:" in err_serve
    finally:
        get_settings.cache_clear()


def test_load_settings_safe_never_falls_back_to_dev_defaults_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify corrupted config in production fails closed instead of using dev defaults."""
    monkeypatch.setenv("VELTRIX_ENV", "production")
    monkeypatch.setenv("VELTRIX_PORT", "not_an_integer")
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            load_settings_safe()
        assert Settings.model_fields["env"].default == "development"
    finally:
        get_settings.cache_clear()


def test_package_metadata_completeness() -> None:
    """Verify pyproject.toml defines required version, Python range, license, scripts, deps."""
    repo_root = Path(__file__).resolve().parents[2]
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["name"] == "veltrix"
    assert project["version"] == "0.1.0"
    assert project["requires-python"] == ">=3.12"
    assert project["license"] == "MIT"
    assert project["scripts"]["veltrix"] == "veltrix_daemon.cli.main:main"
    assert len(project["dependencies"]) == 10
    assert "postgres" in project["optional-dependencies"]
    assert "dev" in project["optional-dependencies"]
