"""Unit Tests for PostgreSQL Runtime Role Verification and DatabaseExecutor Protocol (PR A3.1).

Tests in this module validate:
- Fail-closed runtime role check (CURRENT_USER == 'veltrix_app', rolsuper/rolbypassrls False).
- Rejection of administrative, migration, superuser, and RLS-bypass roles.
- Fail-closed handling on query failures, missing catalog metadata, or disconnected sessions.
- Redaction of credentials and secret material from error messages and logs.
- Safe integration with the FastAPI application lifecycle (startup aborts, resources clean up).
- Dual-backend conformance to the `DatabaseExecutor` and `DatabaseTransaction` protocols.
- Explicit transaction semantics (commit, rollback, invalidation) across SQLite and PostgreSQL.

NOTE ON TEST CLASSIFICATION:
All tests in this file that verify PostgreSQL role checking or transaction behavior execute
against mocked or simulated connection objects. They validate the application-level enforcement
logic and protocol contracts. They do NOT constitute proof of live PostgreSQL engine verification,
which is gated behind disposable live instances in later stages.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.storage.db import (
    APP_RUNTIME_ROLE,
    FORBIDDEN_RUNTIME_ROLES,
    DatabaseBackend,
    DatabaseConfigurationError,
    DatabaseExecutor,
    DatabaseManager,
    DatabaseTransaction,
    DatabaseTransactionError,
    PostgresConnectionManager,
    PostgresTransaction,
    verify_runtime_role,
)

SAMPLE_SECRET = "SuperSecretRoleP@ssword99!"
SAMPLE_PG_URL = f"postgresql://veltrix_app_login:{SAMPLE_SECRET}@db.example.com:5432/veltrix_test"
SAMPLE_AUTH_URL = (
    f"postgresql://veltrix_auth_login:{SAMPLE_SECRET}@db.example.com:5432/veltrix_test"
)


class _MockCursor:
    """Mock cursor returning predefined rows for query execution."""

    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []
        self._idx = 0

    def fetchone(self) -> Any:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> list[Any]:
        return list(self._rows)


class _MockPgConnection:
    """Mock psycopg connection simulating query execution and transactions."""

    def __init__(
        self,
        *,
        current_user: str | None = APP_RUNTIME_ROLE,
        session_user: str | None = "veltrix_app_login",
        rolsuper: bool | None = False,
        rolbypassrls: bool | None = False,
        login_rolsuper: bool | None = False,
        login_rolbypassrls: bool | None = False,
        role_exists: bool = True,
        fail_user_query: Exception | None = None,
        fail_roles_query: Exception | None = None,
    ) -> None:
        self.current_user = current_user
        self.session_user = session_user
        self.rolsuper = rolsuper
        self.rolbypassrls = rolbypassrls
        self.login_rolsuper = login_rolsuper
        self.login_rolbypassrls = login_rolbypassrls
        self.role_exists = role_exists
        self.fail_user_query = fail_user_query
        self.fail_roles_query = fail_roles_query
        self.in_transaction = False
        self.executed_queries: list[tuple[str, Any]] = []

    def execute(self, query: str, params: Any = None) -> _MockCursor:
        self.executed_queries.append((query, params))
        norm = query.strip().upper()

        if "SELECT CURRENT_USER, SESSION_USER" in norm:
            if self.fail_user_query is not None:
                raise self.fail_user_query
            return _MockCursor([(self.current_user, self.session_user)])

        if "SELECT CURRENT_USER" in norm:
            if self.fail_user_query is not None:
                raise self.fail_user_query
            if self.current_user is None:
                return _MockCursor([(None,)])
            return _MockCursor([(self.current_user,)])

        if "FROM PG_ROLES" in norm:
            if self.fail_roles_query is not None:
                raise self.fail_roles_query
            if not self.role_exists:
                return _MockCursor([])
            # Return rolname, rolsuper, rolbypassrls
            rolname = params[0] if params else self.current_user
            if rolname == self.session_user:
                return _MockCursor([(rolname, self.login_rolsuper, self.login_rolbypassrls)])
            return _MockCursor([(rolname, self.rolsuper, self.rolbypassrls)])

        if "SELECT 1" in norm:
            return _MockCursor([(1,)])

        return _MockCursor([("ok",)])

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        self.in_transaction = True
        try:
            yield
        except Exception:
            self.in_transaction = False
            raise
        else:
            self.in_transaction = False


class _MockPool:
    """Mock psycopg_pool.ConnectionPool for lifecycle and manager testing."""

    def __init__(self, conn: _MockPgConnection) -> None:
        self._conn = conn
        self.is_open = False
        self.closed = False

    def open(self, wait: bool = True, timeout: float = 10.0) -> None:
        self.is_open = True

    def close(self) -> None:
        self.closed = True
        self.is_open = False

    @contextmanager
    def connection(self, timeout: float = 10.0) -> Generator[_MockPgConnection, None, None]:
        yield self._conn


# ==============================================================================
# Pillar 1: Runtime Role Verification (Mocked Unit Tests)
# ==============================================================================


def test_runtime_role_verification_accepts_valid_app_role() -> None:
    """[MOCKED UNIT] Verify that exact veltrix_app role with safe attributes passes."""
    conn = _MockPgConnection(
        current_user="veltrix_app",
        rolsuper=False,
        rolbypassrls=False,
        role_exists=True,
    )
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    # Must succeed cleanly without raising
    verify_runtime_role(tx)


def test_runtime_role_verification_rejects_unexpected_user() -> None:
    """[MOCKED UNIT] Verify that any unexpected role name is rejected."""
    conn = _MockPgConnection(current_user="other_app_user")
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(DatabaseConfigurationError, match="PostgreSQL runtime role mismatch"):
        verify_runtime_role(tx)


@pytest.mark.parametrize("forbidden_role", sorted(FORBIDDEN_RUNTIME_ROLES))
def test_runtime_role_verification_rejects_forbidden_admin_roles(forbidden_role: str) -> None:
    """[MOCKED UNIT] Verify that administrative, owner, or migration roles are rejected."""
    conn = _MockPgConnection(current_user=forbidden_role)
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(
        DatabaseConfigurationError,
        match="Security violation: Application runtime connection cannot use privileged role",
    ):
        verify_runtime_role(tx)


def test_runtime_role_verification_rejects_superuser() -> None:
    """[MOCKED UNIT] Verify that a role with rolsuper=True is strictly rejected."""
    conn = _MockPgConnection(
        current_user="veltrix_app",
        rolsuper=True,
        rolbypassrls=False,
    )
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(
        DatabaseConfigurationError,
        match="has superuser privileges \\(rolsuper=true\\)",
    ):
        verify_runtime_role(tx)


def test_runtime_role_verification_rejects_bypassrls() -> None:
    """[MOCKED UNIT] Verify that a role with rolbypassrls=True is strictly rejected."""
    conn = _MockPgConnection(
        current_user="veltrix_app",
        rolsuper=False,
        rolbypassrls=True,
    )
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(
        DatabaseConfigurationError,
        match="has BYPASSRLS privilege \\(rolbypassrls=true\\)",
    ):
        verify_runtime_role(tx)


def test_runtime_role_verification_rejects_missing_role_in_pg_roles() -> None:
    """[MOCKED UNIT] Verify fail-closed when role record is not found in pg_roles."""
    conn = _MockPgConnection(
        current_user="veltrix_app",
        role_exists=False,
    )
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(DatabaseConfigurationError, match="not found in pg_roles"):
        verify_runtime_role(tx)


def test_runtime_role_verification_rejects_unverifiable_attributes() -> None:
    """[MOCKED UNIT] Verify fail-closed when rolsuper or rolbypassrls are null."""
    conn = _MockPgConnection(
        current_user="veltrix_app",
        rolsuper=None,
        rolbypassrls=False,
    )
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(
        DatabaseConfigurationError,
        match="could not determine superuser status",
    ):
        verify_runtime_role(tx)


def test_runtime_role_verification_handles_database_query_error() -> None:
    """[MOCKED UNIT] Verify fail-closed when database raises an operational error."""
    db_err = psycopg.OperationalError("server closed the connection unexpectedly")
    conn = _MockPgConnection(fail_user_query=db_err)
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(
        DatabaseConfigurationError,
        match="PostgreSQL runtime role verification query failed",
    ):
        verify_runtime_role(tx)


def test_runtime_role_verification_redacts_credentials_in_diagnostics() -> None:
    """[MOCKED UNIT] Verify error diagnostics never reveal credentials or connection strings."""
    secret_leak_msg = f"FATAL: password auth failed for user at {SAMPLE_PG_URL}"
    db_err = psycopg.OperationalError(secret_leak_msg)
    conn = _MockPgConnection(fail_user_query=db_err)
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(DatabaseConfigurationError) as exc_info:
        verify_runtime_role(tx)

    err_str = str(exc_info.value)
    assert SAMPLE_SECRET not in err_str
    assert "postgresql://***:***@" in err_str


def test_runtime_role_verification_via_connection_manager() -> None:
    """[MOCKED UNIT] Verify verify_runtime_role works on PostgresConnectionManager directly."""
    conn = _MockPgConnection(current_user="veltrix_app", rolsuper=False, rolbypassrls=False)
    pool = _MockPool(conn)

    manager = PostgresConnectionManager(
        database_url=SAMPLE_PG_URL,
        pool_factory=lambda **kw: pool,
    )
    manager.initialize()

    # Must execute within a pooled transaction and pass
    manager.verify_runtime_role()
    manager.close()


def test_runtime_role_verification_rejects_forbidden_expected_role() -> None:
    """[MOCKED UNIT] Verify that requesting verification against an admin role fails closed."""
    conn = _MockPgConnection(current_user="veltrix_admin")
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(
        DatabaseConfigurationError,
        match="Requested expected role 'veltrix_admin' is an administrative or migration role",
    ):
        verify_runtime_role(tx, expected_role="veltrix_admin")


# ==============================================================================
# Pillar 2: Lifecycle Integration & Failure Handling (Mocked Unit Tests)
# ==============================================================================


async def test_lifecycle_startup_fails_closed_on_role_verification_error(
    tmp_path: Path,
) -> None:
    """[MOCKED UNIT] Verify daemon startup aborts when PostgreSQL role verification fails."""
    # Simulate a database running as superuser
    conn = _MockPgConnection(current_user="veltrix_app", rolsuper=True, rolbypassrls=False)
    pool = _MockPool(conn)

    settings = Settings(
        env="test",
        profile="standard",
        data_dir=tmp_path / "data",
        database_url=SAMPLE_PG_URL,
        auth_database_url=SAMPLE_AUTH_URL,
    )
    app = create_app(settings)

    manager = PostgresConnectionManager(
        database_url=SAMPLE_PG_URL,
        pool_factory=lambda **kw: pool,
    )
    app.state.db_provider = manager

    # Lifespan startup must raise DatabaseConfigurationError
    with pytest.raises(
        DatabaseConfigurationError,
        match="has superuser privileges \\(rolsuper=true\\)",
    ):
        async with lifespan(app):
            pass

    # Verify fail-closed: readiness is False and pool was closed in cleanup
    assert getattr(app.state, "is_ready", False) is False
    assert pool.closed is True


async def test_lifecycle_sqlite_startup_unaffected_by_role_checks(tmp_path: Path) -> None:
    """[UNIT] Verify SQLite startup behavior remains 100% operational and unchanged."""
    settings = Settings(
        env="test",
        profile="standard",
        data_dir=tmp_path / "data",
        database_url=None,  # SQLite mode
    )
    app = create_app(settings)

    async with lifespan(app):
        assert app.state.is_ready is True
        assert app.state.is_alive is True
        assert app.state.db_backend == DatabaseBackend.SQLITE
        assert isinstance(app.state.db, DatabaseManager)


# ==============================================================================
# Pillar 3: DatabaseExecutor Protocol Conformance
# ==============================================================================


def test_database_manager_implements_database_executor(tmp_path: Path) -> None:
    """[UNIT] Verify that SQLite DatabaseManager satisfies DatabaseExecutor protocol."""
    db_path = tmp_path / "test_exec.db"
    manager = DatabaseManager(db_path=db_path)
    manager.initialize()

    # Protocol conformance assertion
    assert isinstance(manager, DatabaseExecutor)
    assert manager.backend == DatabaseBackend.SQLITE

    # Test execute
    manager.execute("CREATE TABLE test_items (id INTEGER PRIMARY KEY, name TEXT);")
    manager.execute("INSERT INTO test_items (name) VALUES (?);", ("alpha",))
    manager.execute("INSERT INTO test_items (name) VALUES (?);", ("beta",))

    # Test execute_one
    row = manager.execute_one("SELECT name FROM test_items WHERE id = ?;", (1,))
    assert row is not None
    assert row["name"] == "alpha"

    # Test execute_all
    rows = manager.execute_all("SELECT name FROM test_items ORDER BY id ASC;")
    assert len(rows) == 2
    assert [r["name"] for r in rows] == ["alpha", "beta"]

    manager.close()


def test_sqlite_transaction_implements_executor_and_transaction(tmp_path: Path) -> None:
    """[UNIT] Verify SqliteTransaction satisfies DatabaseExecutor and DatabaseTransaction."""
    db_path = tmp_path / "test_sqlite_tx.db"
    manager = DatabaseManager(db_path=db_path)
    manager.initialize()
    manager.execute("CREATE TABLE test_ledger (id INTEGER PRIMARY KEY, note TEXT);")

    with manager.managed_transaction() as tx:
        assert isinstance(tx, DatabaseExecutor)
        assert isinstance(tx, DatabaseTransaction)
        assert tx.backend == DatabaseBackend.SQLITE
        assert tx.is_active

        tx.execute("INSERT INTO test_ledger (note) VALUES (?);", ("entry 1",))
        one = tx.execute_one("SELECT note FROM test_ledger WHERE id = ?;", (1,))
        assert one is not None
        assert one["note"] == "entry 1"

        all_rows = tx.execute_all("SELECT note FROM test_ledger;")
        assert len(all_rows) == 1

    # Verify changes committed
    persisted = manager.execute_all("SELECT note FROM test_ledger;")
    assert len(persisted) == 1

    # Verify transaction handle is invalidated after close
    tx_active_after_close = bool(tx.is_active)
    assert tx_active_after_close is False
    with pytest.raises(DatabaseTransactionError, match="Transaction is no longer active"):
        tx.execute("SELECT 1;")


def test_sqlite_transaction_rollback_on_exception(tmp_path: Path) -> None:
    """[UNIT] Verify SqliteTransaction rolls back atomic mutations on unhandled error."""
    db_path = tmp_path / "test_rollback.db"
    manager = DatabaseManager(db_path=db_path)
    manager.initialize()
    manager.execute("CREATE TABLE accounts (id INTEGER PRIMARY KEY, balance INTEGER);")
    manager.execute("INSERT INTO accounts (id, balance) VALUES (1, 100);")

    with (
        pytest.raises(RuntimeError, match="Simulated business logic failure"),
        manager.managed_transaction() as tx,
    ):
        tx.execute("UPDATE accounts SET balance = balance + 50 WHERE id = 1;")
        raise RuntimeError("Simulated business logic failure")

    # Balance must remain unmutated (100, not 150)
    row = manager.execute_one("SELECT balance FROM accounts WHERE id = 1;")
    assert row is not None
    assert row["balance"] == 100


def test_postgres_transaction_implements_executor_and_transaction() -> None:
    """[MOCKED UNIT] Verify PostgresTransaction satisfies DatabaseExecutor & DatabaseTransaction."""
    conn = _MockPgConnection()
    tx = PostgresTransaction(conn)  # type: ignore[arg-type]

    assert isinstance(tx, DatabaseExecutor)
    assert isinstance(tx, DatabaseTransaction)
    assert tx.backend == DatabaseBackend.POSTGRESQL
    assert tx.is_active

    # Test execute, execute_one, execute_all
    tx.execute("SELECT 1;")
    one = tx.execute_one("SELECT 1;")
    assert one == (1,)

    all_rows = tx.execute_all("SELECT 1;")
    assert all_rows == [(1,)]

    # Test boundary invalidation
    tx.close_boundary()
    tx_active_after_close = bool(tx.is_active)
    assert tx_active_after_close is False
    with pytest.raises(DatabaseTransactionError, match="Transaction is no longer active"):
        tx.execute("SELECT 1;")
