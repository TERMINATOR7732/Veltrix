"""Unit Tests for SQLite Schema Migration Engine (FIND-MS02-07).

Validates:
- Statement parsing and comment stripping.
- Atomic execution and automatic transaction rollback on partial failure.
- Version tracking and idempotency.
"""

from pathlib import Path

import pytest

from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import (
    MigrationError,
    run_migrations,
    split_sql_statements,
)


def test_split_sql_statements() -> None:
    """Verify statement splitter separates discrete statements and ignores SQL comments."""
    raw_sql = """
    -- This is a comment at the top
    CREATE TABLE table_a (id INTEGER PRIMARY KEY);

    -- Another comment
    CREATE TABLE table_b (
        id TEXT,
        name TEXT
    );
    """
    stmts = split_sql_statements(raw_sql)
    assert len(stmts) == 2
    assert "CREATE TABLE table_a" in stmts[0]
    assert "CREATE TABLE table_b" in stmts[1]


def test_migration_atomicity_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify deliberate failure in a migration file causes complete transaction rollback."""
    test_db_path = tmp_path / "migration_atomicity_test.db"
    db = DatabaseManager(test_db_path)

    # Mock migration file that creates a table and then triggers a SQL syntax error
    mock_dir = tmp_path / "mock_migrations"
    mock_dir.mkdir(parents=True, exist_ok=True)

    faulty_sql = """
    CREATE TABLE test_rollback_table (id INTEGER PRIMARY KEY);
    INVALID SQL SYNTAX THAT CAUSES FAILURE;
    """
    (mock_dir / "001_faulty.sql").write_text(faulty_sql, encoding="utf-8")

    monkeypatch.setattr(
        "veltrix_daemon.storage.migration.get_migration_files",
        lambda: [(1, "faulty", mock_dir / "001_faulty.sql")],
    )

    with pytest.raises(MigrationError, match="Migration 001 failed"):
        run_migrations(db)

    # Verify that test_rollback_table does NOT exist (was rolled back atomically)
    with db.connection() as conn:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='test_rollback_table';"
        )
        assert cursor.fetchone() is None

        # Verify schema_migrations has no applied migration records
        table_cur = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_migrations';"
        )
        if table_cur.fetchone() is not None:
            versions = conn.execute("SELECT version FROM schema_migrations;").fetchall()
            assert len(versions) == 0


def test_run_migrations_idempotency(tmp_path: Path) -> None:
    """Verify standard migrations apply cleanly and subsequent runs are no-ops."""
    test_db_path = tmp_path / "migration_idempotent_test.db"
    db = DatabaseManager(test_db_path)

    # First run applies migration 001
    applied1 = run_migrations(db)
    assert 1 in applied1

    # Second run finds no pending migrations
    applied2 = run_migrations(db)
    assert len(applied2) == 0
