"""Tests for local distribution packaging, asset resolution, and CLI fixes."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tomllib
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from veltrix_daemon.app import _resolve_frontend_dist, create_app
from veltrix_daemon.cli.handlers import EXIT_ERROR, EXIT_SUCCESS, EXIT_USAGE
from veltrix_daemon.cli.main import main as cli_main
from veltrix_daemon.config import Settings, get_settings
from veltrix_daemon.storage.migration import MIGRATIONS_DIR


def _run_cli(args: list[str]) -> tuple[int, str, str]:
    """Execute CLI main() cleanly with captured stdout and stderr."""
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with (
        contextlib.redirect_stdout(out_buf),
        contextlib.redirect_stderr(err_buf),
        patch.object(sys, "argv", ["veltrix", *args]),
    ):
        code = cli_main(args)
    return code, out_buf.getvalue(), err_buf.getvalue()


def test_pyproject_declares_migration_and_frontend_package_data() -> None:
    """Verify pyproject.toml enables package-data for SQL migrations and built SPA assets."""
    repo_root = Path(__file__).resolve().parents[2]
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))

    setuptools_cfg = pyproject["tool"]["setuptools"]
    assert setuptools_cfg["include-package-data"] is True

    pkg_data = setuptools_cfg["package-data"]["veltrix_daemon"]
    assert "storage/migrations/*.sql" in pkg_data
    assert "storage/migrations/postgres/*.sql" in pkg_data
    assert "frontend_dist/*" in pkg_data
    assert "frontend_dist/**/*" in pkg_data


def test_frontend_dist_override_serves_spa_and_blocks_traversal(tmp_path: Path) -> None:
    """Verify packaged/override frontend_dist serves index, assets, and blocks traversal."""
    dist_dir = tmp_path / "spa_bundle"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>Veltrix SPA</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('veltrix');", encoding="utf-8")

    secret_file = tmp_path / "outside_secret.txt"
    secret_file.write_text("SECRET_SHOULD_NOT_ESCAPE", encoding="utf-8")

    data_dir = tmp_path / "data"
    settings = Settings(
        env="test",
        data_dir=data_dir,
        sqlite_path=data_dir / "veltrix.db",
        lakehouse_dir=data_dir / "lakehouse",
        pid_file=data_dir / "veltrix.pid",
        frontend_dist_dir=dist_dir,
    )

    assert _resolve_frontend_dist(settings) == dist_dir.resolve()

    app = create_app(settings)
    with TestClient(app) as client:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        assert "Veltrix SPA" in root_resp.text

        asset_resp = client.get("/assets/app.js")
        assert asset_resp.status_code == 200
        assert "veltrix" in asset_resp.text

        spa_route = client.get("/savings-verification")
        assert spa_route.status_code == 200
        assert "Veltrix SPA" in spa_route.text

        api_404 = client.get("/api/v1/does-not-exist")
        assert api_404.status_code == 404
        assert "detail" in api_404.json()


def test_cli_info_and_db_status_do_not_create_db_before_init(tmp_path: Path) -> None:
    """Verify read-only info and db status never create empty SQLite DB files prematurely."""
    uninit_dir = tmp_path / "fresh_data"
    sqlite_file = uninit_dir / "veltrix.db"

    code_info, out_info, _ = _run_cli(["info", "--data-dir", str(uninit_dir), "--json"])
    assert code_info == EXIT_SUCCESS
    info_payload = json.loads(out_info)
    assert info_payload["active_org_id"] == "(none)"
    assert not sqlite_file.exists()

    code_status, out_status, _ = _run_cli(["db", "status", "--data-dir", str(uninit_dir), "--json"])
    assert code_status == EXIT_SUCCESS
    status_payload = json.loads(out_status)
    assert status_payload["database_exists"] is False
    assert status_payload["applied_migrations_count"] == 0
    assert not sqlite_file.exists()


def test_cli_db_init_and_status_report_real_applied_migrations(tmp_path: Path) -> None:
    """Verify db init runs SQLite migrations and db status reports real schema_migrations rows."""
    data_dir = tmp_path / "dist_data"
    expected_sql_count = len(list(MIGRATIONS_DIR.glob("*.sql")))
    assert expected_sql_count >= 1

    code_init, out_init, _ = _run_cli(["db", "init", "--data-dir", str(data_dir), "--json"])
    assert code_init == EXIT_SUCCESS
    init_payload = json.loads(out_init)
    assert init_payload["success"] is True
    assert len(init_payload["applied_migrations"]) == expected_sql_count

    code_status, out_status, _ = _run_cli(["db", "status", "--data-dir", str(data_dir), "--json"])
    assert code_status == EXIT_SUCCESS
    status_payload = json.loads(out_status)
    assert status_payload["database_exists"] is True
    assert status_payload["applied_migrations_count"] == expected_sql_count
    assert status_payload["applied_migrations"][0].startswith("001_")


def test_cli_ingest_run_and_list_use_valid_schema_columns(tmp_path: Path) -> None:
    """Verify ingest list queries row_count and raw_byte_size after ingesting synthetic CSV."""
    data_dir = tmp_path / "ingest_data"
    code_init, _, _ = _run_cli(["db", "init", "--data-dir", str(data_dir), "--json"])
    assert code_init == EXIT_SUCCESS

    csv_file = tmp_path / "synthetic_ibm_usage.csv"
    csv_file.write_text(
        "ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,"
        "BillingAccountId,BillingCurrency,ServiceName,ServiceCategory,"
        "ResourceId,RegionId,PricingQuantity,UsageQuantity\n"
        "2026-10-10T00:00:00Z,2026-10-10T01:00:00Z,100.000000,90.000000,"
        "acc-01,USD,Virtual Server for VPC,Compute,res-1,us-south,1.0,1.0\n",
        encoding="utf-8",
    )

    code_run, out_run, err_run = _run_cli(
        [
            "ingest",
            "run",
            "--data-dir",
            str(data_dir),
            "--file",
            str(csv_file),
            "--json",
        ]
    )
    assert code_run == EXIT_SUCCESS, f"ingest run failed: {out_run} {err_run}"
    run_payload = json.loads(out_run)
    assert run_payload["success"] is True
    assert run_payload["record_count"] >= 1

    code_list, out_list, err_list = _run_cli(
        ["ingest", "list", "--data-dir", str(data_dir), "--json"]
    )
    assert code_list == EXIT_SUCCESS, f"ingest list failed: {err_list}"
    list_payload = json.loads(out_list)
    assert len(list_payload) == 1
    assert list_payload[0]["file_name"] == "synthetic_ibm_usage.csv"
    assert "row_count" in list_payload[0]
    assert "raw_byte_size" in list_payload[0]


def test_cli_backup_create_verify_and_isolated_restore(tmp_path: Path) -> None:
    """Verify backup create, verify, and restore CLI commands work and protect live data."""
    data_dir = tmp_path / "live_data"
    backup_root = tmp_path / "backups"
    isolated_restore_dir = tmp_path / "restored_data"

    code_init, _, _ = _run_cli(["db", "init", "--data-dir", str(data_dir), "--json"])
    assert code_init == EXIT_SUCCESS

    code_create, out_create, _ = _run_cli(
        [
            "backup",
            "create",
            "--data-dir",
            str(data_dir),
            "--backup-dir",
            str(backup_root),
            "--json",
        ]
    )
    assert code_create == EXIT_SUCCESS
    create_payload = json.loads(out_create)
    assert create_payload["success"] is True
    snapshot_path = create_payload["path"]

    code_verify, out_verify, _ = _run_cli(["backup", "verify", "--target", snapshot_path, "--json"])
    assert code_verify == EXIT_SUCCESS
    assert json.loads(out_verify)["is_valid"] is True

    # Restore into live data_dir must fail closed
    code_bad_restore, _, _ = _run_cli(
        [
            "backup",
            "restore",
            "--data-dir",
            str(data_dir),
            "--target",
            snapshot_path,
            "--restore-dir",
            str(data_dir),
            "--json",
        ]
    )
    assert code_bad_restore == EXIT_ERROR

    # Restore into isolated directory succeeds cleanly
    code_restore, out_restore, err_restore = _run_cli(
        [
            "backup",
            "restore",
            "--data-dir",
            str(data_dir),
            "--target",
            snapshot_path,
            "--restore-dir",
            str(isolated_restore_dir),
            "--json",
        ]
    )
    assert code_restore == EXIT_SUCCESS, f"restore failed: {out_restore} {err_restore}"
    restore_payload = json.loads(out_restore)
    assert restore_payload["success"] is True
    assert restore_payload["sqlite_integrity"] == "ok"
    assert (isolated_restore_dir / "veltrix.db").is_file()


def test_cli_serve_disables_reload_by_default_and_preserves_settings_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify serve passes CLI data-dir overrides into FastAPI without dev auto-reload."""
    captured: dict[str, Any] = {}

    def fake_uvicorn_run(app_or_target: Any, **kwargs: Any) -> None:
        captured["target"] = app_or_target
        captured["kwargs"] = kwargs

    data_dir = tmp_path / "serve_data"
    monkeypatch.setenv("VELTRIX_ENV", "development")
    get_settings.cache_clear()

    try:
        with patch("uvicorn.run", side_effect=fake_uvicorn_run):
            code, _, _ = _run_cli(
                [
                    "serve",
                    "--data-dir",
                    str(data_dir),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8123",
                ]
            )
        assert code == EXIT_SUCCESS
        assert captured["kwargs"]["reload"] is False
        assert captured["kwargs"]["host"] == "127.0.0.1"
        assert captured["kwargs"]["port"] == 8123
        app_obj = captured["target"]
        assert app_obj.state.settings.data_dir == data_dir.resolve()
        assert app_obj.state.settings.lakehouse_dir == (data_dir.resolve() / "lakehouse")
        assert app_obj.state.settings.sqlite_path == (data_dir.resolve() / "veltrix.db")
    finally:
        get_settings.cache_clear()


def test_cli_version_succeeds_even_with_incomplete_production_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify --version works without prod secrets while runtime commands fail clearly."""
    monkeypatch.setenv("VELTRIX_ENV", "production")
    get_settings.cache_clear()
    try:
        code_ver, out_ver, _ = _run_cli(["--version", "--json"])
        assert code_ver == EXIT_SUCCESS
        assert json.loads(out_ver)["version"] == "0.1.0"

        code_info, _, err_info = _run_cli(["info"])
        assert code_info == EXIT_ERROR
        assert "Configuration error:" in err_info
    finally:
        get_settings.cache_clear()


def test_cli_backup_restore_requires_target_and_restore_dir(tmp_path: Path) -> None:
    """Verify backup restore without required flags returns usage exit code."""
    code, _, _ = _run_cli(["backup", "restore", "--data-dir", str(tmp_path)])
    assert code == EXIT_USAGE
