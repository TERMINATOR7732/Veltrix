"""Unit Tests for Disposable PostgreSQL CI Safety Guards.

Verifies the 8 fail-closed safety checks implemented in scripts/verify_disposable_postgres.py:
1. Environment check (CI=true, GITHUB_ACTIONS=true)
2. Host check (strictly localhost or 127.0.0.1)
3. Database name check (strictly veltrix_a3_test)
4. Port check (strictly 5432)
5. Workflow provenance check
6. Anti-production / Anti-Neon environment scan
7. Clean database validation (zero pre-existing tables)
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from scripts.verify_disposable_postgres import (
    DisposableSafetyError,
    verify_anti_production_environment,
    verify_ci_environment,
    verify_clean_database,
    verify_disposable_dsn,
    verify_server_identity_and_boundary,
    verify_workflow_provenance,
)


def test_verify_ci_environment_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    verify_ci_environment()


def test_verify_ci_environment_fails_when_not_in_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("VELTRIX_ALLOW_LOCAL_SAFETY_TEST", raising=False)

    with pytest.raises(DisposableSafetyError, match="must run within GitHub Actions"):
        verify_ci_environment()


def test_verify_anti_production_environment_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TEST_VAR", "harmless_local_string")
    verify_anti_production_environment()


@pytest.mark.parametrize(
    "prohibited_val",
    [
        "postgresql://user:pass@ep-cool-butterfly.us-east-2.aws.neon.tech/neondb",
        "https://my-app.neondb.net",
        "postgresql://admin:secret@prod-db.123456789012.rds.amazonaws.com:5432/db",
        "https://test.supabase.co",
    ],
)
def test_verify_anti_production_environment_detects_remote_tokens(
    prohibited_val: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("UNSAFE_URL", prohibited_val)
    with pytest.raises(DisposableSafetyError, match="contains prohibited remote/production token"):
        verify_anti_production_environment()


def test_verify_workflow_provenance_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_RUN_ID", "123456789")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("VELTRIX_CI_PROVENANCE_TOKEN", "veltrix_ci_run_123456789_1")
    verify_workflow_provenance()


def test_verify_workflow_provenance_fails_when_token_mismatched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_RUN_ID", "123456789")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("VELTRIX_CI_PROVENANCE_TOKEN", "tampered_user_provided_token")
    monkeypatch.delenv("VELTRIX_ALLOW_LOCAL_SAFETY_TEST", raising=False)

    with pytest.raises(DisposableSafetyError, match="VELTRIX_CI_PROVENANCE_TOKEN mismatch"):
        verify_workflow_provenance()


def test_verify_disposable_dsn_success() -> None:
    valid_url = "postgresql://postgres:secret@localhost:5432/veltrix_a3_test?sslmode=require"
    verify_disposable_dsn(valid_url)

    valid_ip_url = "postgresql://postgres:secret@127.0.0.1:5432/veltrix_a3_test"
    verify_disposable_dsn(valid_ip_url)


def test_verify_disposable_dsn_rejects_remote_host() -> None:
    remote_url = "postgresql://postgres:secret@database.internal.company.com:5432/veltrix_a3_test"
    with pytest.raises(
        DisposableSafetyError, match=r"strictly constrained to 'localhost' or '127\.0\.0\.1'"
    ):
        verify_disposable_dsn(remote_url)


def test_verify_disposable_dsn_rejects_wrong_db_name() -> None:
    wrong_db = "postgresql://postgres:secret@localhost:5432/veltrix_production"
    with pytest.raises(DisposableSafetyError, match="Must exactly equal 'veltrix_a3_test'"):
        verify_disposable_dsn(wrong_db)

    # Substring match alone must not pass
    wrong_db2 = "postgresql://postgres:secret@localhost:5432/veltrix_a3_test_production"
    with pytest.raises(DisposableSafetyError, match="Must exactly equal 'veltrix_a3_test'"):
        verify_disposable_dsn(wrong_db2)


def test_verify_disposable_dsn_rejects_wrong_port() -> None:
    wrong_port = "postgresql://postgres:secret@localhost:5433/veltrix_a3_test"
    with pytest.raises(DisposableSafetyError, match=r"target port is 5433\. Expected 5432"):
        verify_disposable_dsn(wrong_port)


def test_verify_clean_database_success() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    # Row count 0 for tables, None for schema_migrations
    mock_cur.fetchone.side_effect = [(0,), None]

    with patch("psycopg.connect", return_value=mock_conn):
        verify_clean_database("postgresql://postgres:pass@localhost:5432/veltrix_a3_test")

    assert mock_cur.execute.call_count == 2


def test_verify_clean_database_fails_when_preexisting_tables_detected() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    # Pre-existing tables detected: count 5
    mock_cur.fetchone.side_effect = [(5,)]

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match="already contains 5 tables"),
    ):
        verify_clean_database("postgresql://postgres:pass@localhost:5432/veltrix_a3_test")


@pytest.mark.parametrize(
    "server_addr",
    [
        "127.0.0.1",
        "::1",
        "172.17.0.2",
        "172.18.0.3",
        "10.0.0.5",
        "192.168.1.100",
        None,
    ],
)
def test_verify_server_identity_and_boundary_success(server_addr: str | None) -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (
        "PostgreSQL 16.3 on x86_64-pc-linux-musl, compiled by gcc, 64-bit",
        "veltrix_a3_test",
        server_addr,
        5432,
    )

    with patch("psycopg.connect", return_value=mock_conn):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )

    assert mock_cur.execute.call_count == 1


def test_verify_server_identity_and_boundary_rejects_wrong_major_version() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (
        "PostgreSQL 15.2 on x86_64-pc-linux-gnu",
        "veltrix_a3_test",
        "127.0.0.1",
        5432,
    )

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match=r"major version is not PostgreSQL 16"),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )


def test_verify_server_identity_and_boundary_rejects_non_postgres_engine() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (
        "MySQL 8.0.32",
        "veltrix_a3_test",
        "127.0.0.1",
        5432,
    )

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match="server engine is not PostgreSQL"),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )


def test_verify_server_identity_and_boundary_rejects_wrong_database() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (
        "PostgreSQL 16.1",
        "wrong_database_name",
        "127.0.0.1",
        5432,
    )

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match=r"Must exactly equal 'veltrix_a3_test'"),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )


def test_verify_server_identity_and_boundary_rejects_wrong_port() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (
        "PostgreSQL 16.1",
        "veltrix_a3_test",
        "127.0.0.1",
        5433,
    )

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match=r"server-reported port is 5433\. Expected 5432"),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )


def test_verify_server_identity_and_boundary_rejects_public_ip() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (
        "PostgreSQL 16.1",
        "veltrix_a3_test",
        "93.184.216.34",  # Public routable IP (e.g. example.com)
        5432,
    )

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match="public or untrusted network endpoint"),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )


def test_verify_server_identity_and_boundary_rejects_invalid_ip_format() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = (
        "PostgreSQL 16.1",
        "veltrix_a3_test",
        "not-an-ip-address",
        5432,
    )

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match="Invalid server IP address format"),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )


def test_verify_server_identity_and_boundary_rejects_missing_metadata() -> None:
    mock_conn = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_cur = MagicMock()
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_cur.fetchone.return_value = None

    with (
        patch("psycopg.connect", return_value=mock_conn),
        pytest.raises(DisposableSafetyError, match="Failed to retrieve server metadata"),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )


def test_verify_server_identity_and_boundary_handles_connection_error() -> None:
    import psycopg

    with (
        patch("psycopg.connect", side_effect=psycopg.OperationalError("Connection refused")),
        pytest.raises(
            DisposableSafetyError,
            match="Failed to connect to disposable database to verify server identity",
        ),
    ):
        verify_server_identity_and_boundary(
            "postgresql://postgres:pass@localhost:5432/veltrix_a3_test"
        )
