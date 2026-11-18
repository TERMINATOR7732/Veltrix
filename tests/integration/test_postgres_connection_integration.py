"""PostgreSQL Connection Provider Integration Tests (PR A1).

These tests execute against an explicitly configured, disposable PostgreSQL
test instance supplied via `VELTRIX_TEST_POSTGRES_URL`. They are skipped
automatically when no test DSN is provided so PR A1 never touches production or
existing Neon databases without explicit configuration.
"""

from __future__ import annotations

import os
from collections.abc import Generator

import pytest

from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseConnectionError,
    DatabaseTransactionError,
    PostgresConnectionManager,
)

TEST_PG_URL = os.environ.get("VELTRIX_TEST_POSTGRES_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_PG_URL,
    reason=(
        "VELTRIX_TEST_POSTGRES_URL not set; PostgreSQL integration tests "
        "require an explicit disposable PostgreSQL test DSN."
    ),
)


@pytest.fixture
def pg_manager() -> Generator[PostgresConnectionManager, None, None]:
    """Initialize and cleanly tear down a PostgresConnectionManager for integration tests."""
    mgr = PostgresConnectionManager(
        TEST_PG_URL,
        min_size=1,
        max_size=2,
        pool_timeout_sec=10.0,
        connect_timeout_sec=10,
        sslmode="require",
    )
    mgr.initialize()
    try:
        yield mgr
    finally:
        mgr.close()


def test_pg_pool_initialization_health_and_tls(pg_manager: PostgresConnectionManager) -> None:
    """Verify real PostgreSQL pool connects over TLS and responds to health checks."""
    assert pg_manager.backend == DatabaseBackend.POSTGRESQL
    assert pg_manager.is_initialized is True
    assert pg_manager.health_check() is True

    with pg_manager.transaction() as tx:
        ssl_row = tx.fetchone("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid();")
        assert ssl_row is not None
        assert ssl_row[0] is True


def test_pg_transaction_commit_and_rollback_isolation(
    pg_manager: PostgresConnectionManager,
) -> None:
    """Verify transaction commit and rollback semantics against a live PostgreSQL instance."""
    with pg_manager.transaction() as tx:
        tx.execute("CREATE TEMP TABLE pr_a1_tx_check (val TEXT NOT NULL) ON COMMIT DROP;")
        tx.execute("INSERT INTO pr_a1_tx_check (val) VALUES (%s);", ("committed",))
        row = tx.fetchone("SELECT val FROM pr_a1_tx_check;")
        assert row == ("committed",)

    assert tx.is_active is False
    with pytest.raises(DatabaseTransactionError):
        tx.execute("SELECT 1;")

    with pytest.raises(RuntimeError, match="trigger rollback"), pg_manager.transaction() as tx2:
        tx2.execute("CREATE TEMP TABLE pr_a1_rollback_check (val TEXT NOT NULL) ON COMMIT DROP;")
        tx2.execute("INSERT INTO pr_a1_rollback_check (val) VALUES (%s);", ("aborted",))
        raise RuntimeError("trigger rollback")


def test_pg_connection_reuse_and_clean_shutdown() -> None:
    """Verify connection pool reuses backend connections cleanly and shuts down safely."""
    mgr = PostgresConnectionManager(TEST_PG_URL, min_size=1, max_size=1)
    mgr.initialize()
    try:
        with mgr.transaction() as tx1:
            pid1 = tx1.fetchone("SELECT pg_backend_pid();")[0]
        with mgr.transaction() as tx2:
            pid2 = tx2.fetchone("SELECT pg_backend_pid();")[0]
        assert pid1 == pid2
    finally:
        mgr.close()

    assert mgr.is_initialized is False
    with pytest.raises(DatabaseConnectionError), mgr.transaction():
        pass
