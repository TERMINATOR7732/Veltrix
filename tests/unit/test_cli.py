"""Unit tests for Veltrix CLI, Terminal Utilities, and Operator TUI."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from veltrix_daemon.cli.handlers import EXIT_SUCCESS, EXIT_USAGE
from veltrix_daemon.cli.main import main
from veltrix_daemon.cli.parser import create_parser
from veltrix_daemon.cli.terminal import (
    format_table,
    redact_secrets,
)
from veltrix_daemon.cli.tui import OperatorTUI, run_tui
from veltrix_daemon.config import Settings
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


@pytest.fixture
def test_cli_settings(tmp_path: Path) -> Settings:
    """Fixture providing isolated temporary settings and database for CLI testing."""
    data_dir = tmp_path / "cli_test_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    sqlite_path = data_dir / "test_cli.db"

    # Initialize and migrate database
    db = DatabaseManager(sqlite_path)
    db.initialize()
    run_migrations(db)

    # Seed an organization
    db.execute(
        "INSERT OR IGNORE INTO organizations "
        "(id, name, slug, default_currency, status, created_at, updated_at) "
        "VALUES ('org-cli-test', 'CLI Test Org', 'cli-test', 'USD', 'ACTIVE', "
        "'2026-11-09T00:00:00', '2026-11-09T00:00:00')"
    )
    db.close()

    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=sqlite_path,
        pid_file=data_dir / "test.pid",
        host="127.0.0.1",
        port=8000,
        master_key_secret="test_master_key_32bytes_passphrase!",
        jwt_secret="test_jwt_secret_32bytes_passphrase!",
        bootstrap_admin_email="operator@acme.internal",
        bootstrap_admin_password="MasterPassword123!",
        bootstrap_admin_org="CLI Test Org",
    )


def run_cli_capture(argv: list[str]) -> tuple[int, str, str]:
    """Helper to run CLI and capture stdout/stderr."""
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        code = main(argv)
    return code, out_buf.getvalue(), err_buf.getvalue()


# --- CLI Parser & Global Flags ---


def test_cli_parser_creation() -> None:
    """Verify CLI parser builds valid subcommands and options."""
    parser = create_parser()
    assert parser.prog == "veltrix"


def test_cli_empty_args_shows_help() -> None:
    """Verify empty CLI invocation prints help and returns 0."""
    code, stdout, _ = run_cli_capture([])
    assert code == EXIT_SUCCESS
    assert "usage: veltrix" in stdout
    assert "Command to execute" in stdout


def test_cli_global_version_flag() -> None:
    """Verify veltrix -V and veltrix --version return 0 and version info."""
    code, stdout, _ = run_cli_capture(["--version"])
    assert code == EXIT_SUCCESS
    assert "0.1.0" in stdout
    assert "Veltrix FinOps Operator Workstation" in stdout


def test_cli_invalid_command() -> None:
    """Verify unknown command returns exit code 2."""
    code, _, _stderr = run_cli_capture(["unknown_cmd_xyz"])
    assert code == EXIT_USAGE


# --- Subcommand Tests ---


def test_cli_version_subcommand() -> None:
    """Verify 'version' subcommand output."""
    code, stdout, _ = run_cli_capture(["version"])
    assert code == EXIT_SUCCESS
    assert "APPLIANCE IDENTITY & VERSION" in stdout
    assert "0.1.0" in stdout


def test_cli_version_json() -> None:
    """Verify 'version --json' outputs valid JSON structure."""
    code, stdout, _ = run_cli_capture(["version", "--json"])
    assert code == EXIT_SUCCESS
    data = json.loads(stdout)
    assert data["version"] == "0.1.0"
    assert data["application"] == "Veltrix FinOps Operator Workstation"
    assert "Strictly ₹0" in data["budget"]


def test_cli_info_stdout_and_json(test_cli_settings: Settings) -> None:
    """Verify 'info' subcommand reports configuration and active organization."""
    args = [
        "info",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
    ]
    code, stdout, _ = run_cli_capture(args)
    assert code == EXIT_SUCCESS
    assert "CONFIGURATION & ENVIRONMENT DIAGNOSTICS" in stdout.upper()

    # JSON mode
    code, stdout, _ = run_cli_capture([*args, "--json"])
    assert code == EXIT_SUCCESS
    data = json.loads(stdout)
    assert data["environment"] in ("development", "test")
    assert "test_cli.db" in data["sqlite_path"]


def test_cli_status_health(test_cli_settings: Settings) -> None:
    """Verify 'status' probe checks storage, db, and lakehouse."""
    args = [
        "status",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
    ]
    code, stdout, _ = run_cli_capture(args)
    assert code == EXIT_SUCCESS
    assert "SYSTEM HEALTH & DIAGNOSTIC PROBES" in stdout.upper()
    assert "OPERATIONAL" in stdout

    # JSON mode
    code, stdout, _ = run_cli_capture([*args, "--json"])
    assert code == EXIT_SUCCESS
    data = json.loads(stdout)
    assert data["overall_health"] == "HEALTHY"
    assert data["database"]["ok"] is True


def test_cli_db_status_and_migrate(test_cli_settings: Settings) -> None:
    """Verify db status and migrate commands."""
    args = [
        "db",
        "status",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
    ]
    code, stdout, _ = run_cli_capture(args)
    assert code == EXIT_SUCCESS
    assert "DATABASE STATUS & SCHEMA INVENTORY" in stdout.upper()
    assert "organizations" in stdout

    # migrate
    args_mig = [
        "db",
        "migrate",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
    ]
    code, stdout, _ = run_cli_capture(args_mig)
    assert code == EXIT_SUCCESS
    assert "DATABASE MIGRATION" in stdout.upper()


def test_cli_spend_summary_and_anomalies(test_cli_settings: Settings) -> None:
    """Verify spend summary and anomaly inspection."""
    args = [
        "spend",
        "summary",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args)
    assert code == EXIT_SUCCESS
    assert "SPEND SLICING & DIMENSION OLAP" in stdout.upper()

    # anomalies
    args_anom = [
        "spend",
        "anomalies",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args_anom)
    assert code == EXIT_SUCCESS
    assert "SPEND ANOMALY INVESTIGATION" in stdout.upper()


def test_cli_resources_inventory_and_rightsizing(test_cli_settings: Settings) -> None:
    """Verify resources inventory and rightsizing recommendation display."""
    args_inv = [
        "resources",
        "inventory",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args_inv)
    assert code == EXIT_SUCCESS
    assert "DISCOVERED CLOUD INVENTORY" in stdout.upper()

    args_rec = [
        "resources",
        "rightsizing",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args_rec)
    assert code == EXIT_SUCCESS
    assert "RIGHTSIZING RECOMMENDATIONS" in stdout.upper()
    assert "34.5%" in stdout or "Rec ID" in stdout


def test_cli_simulate_counterfactual_and_binpacking(test_cli_settings: Settings) -> None:
    """Verify counterfactual simulation and bin-packing consolidation."""
    args_sim = [
        "simulate",
        "counterfactual",
        "--vcpus",
        "8",
        "--ram-gib",
        "32",
        "--surge",
        "1.2",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args_sim)
    assert code == EXIT_SUCCESS
    assert "COUNTERFACTUAL SIMULATION SANDBOX" in stdout.upper()
    assert "Target Architecture" in stdout

    # binpacking
    args_bin = [
        "simulate",
        "binpacking",
        "--nodes",
        "6",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args_bin)
    assert code == EXIT_SUCCESS
    assert "BFD-LEX CONTAINER CLUSTER BIN-PACKING" in stdout.upper()
    assert "Optimized Nodes Required" in stdout


def test_cli_savings_ledger_and_audit(test_cli_settings: Settings) -> None:
    """Verify cryptographic ledger and replay audit subcommands."""
    args_led = [
        "savings",
        "ledger",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args_led)
    assert code == EXIT_SUCCESS
    assert "APPEND-ONLY CRYPTOGRAPHIC LEDGER" in stdout.upper()

    args_aud = [
        "savings",
        "audit",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
        "--org-id",
        "org-cli-test",
    ]
    code, stdout, _ = run_cli_capture(args_aud)
    assert code == EXIT_SUCCESS
    assert "CRYPTOGRAPHIC LEDGER REPLAY AUDIT" in stdout.upper()
    assert "VALID" in stdout or "Verified" in stdout


def test_cli_ingest_missing_file_error(test_cli_settings: Settings) -> None:
    """Verify ingest command with nonexistent file returns usage exit code."""
    args = [
        "ingest",
        "run",
        "--file",
        "nonexistent_file_path_1234.csv",
        "--data-dir",
        str(test_cli_settings.data_dir),
        "--sqlite-path",
        str(test_cli_settings.sqlite_path),
    ]
    code, _, stderr = run_cli_capture(args)
    assert code == EXIT_USAGE
    assert "not found" in stderr


# --- Secret Redaction & Formatting ---


def test_secret_redaction_rules() -> None:
    """Verify sensitive keys and tokens are redacted."""
    sensitive_dict = {
        "user_id": "usr-123",
        "api_key": "secret-ibm-cloud-api-key-9999",
        "password": "MasterPassword123!",
        "jwt_secret": "my-very-secret-jwt-key",
        "nested": {
            "token": "sensitive-bearer-token-val",
            "org_id": "org-safe-id",
        },
    }
    redacted = redact_secrets(sensitive_dict)
    assert redacted["user_id"] == "usr-123"
    assert redacted["api_key"] == "********"
    assert redacted["password"] == "********"
    assert redacted["jwt_secret"] == "********"
    assert redacted["nested"]["token"] == "********"
    assert redacted["nested"]["org_id"] == "org-safe-id"

    # Bearer header in string
    str_val = "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.test.sig"
    assert "Bearer ********" in redact_secrets(str_val)


def test_terminal_table_formatting() -> None:
    """Verify table formatter aligns columns and respects widths."""
    headers = ["Service", "Cost", "Status"]
    rows = [
        ["Virtual Servers", "$42,500.00", "ACTIVE"],
        ["Object Storage", "$18,200.00", "ACTIVE"],
    ]
    tbl = format_table(headers, rows, alignments=["left", "right", "left"])
    assert "Service" in tbl
    assert "$42,500.00" in tbl


# --- Operator TUI Tests ---


def test_tui_render_all_panels(test_cli_settings: Settings) -> None:
    """Verify all 6 TUI views render clean formatted output."""
    tui = OperatorTUI(settings=test_cli_settings, org_id="org-cli-test")

    for panel_key in ["1", "2", "3", "4", "5", "6"]:
        rendered = tui.render(panel_key)
        assert "VELTRIX — TERMINAL OPERATOR WORKSTATION" in rendered
        assert "Tenant Org: org-cli-test" in rendered
        assert len(rendered) > 100

    tui.db.close()


def test_tui_run_once_batch_mode(test_cli_settings: Settings) -> None:
    """Verify run_tui in non-interactive batch mode exits cleanly with 0."""
    out_buf = io.StringIO()
    with redirect_stdout(out_buf):
        exit_code = run_tui(
            settings=test_cli_settings,
            org_id="org-cli-test",
            initial_panel="1",
            non_interactive=True,
        )
    assert exit_code == 0
    assert "OPERATIONAL FINANCIAL TELEMETRY RIBBON" in out_buf.getvalue()
