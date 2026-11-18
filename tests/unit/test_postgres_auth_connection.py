"""Unit Tests for Dedicated PostgreSQL Authentication Connection Infrastructure (PR A3.2).

Validates:
1. Separate ordinary and authentication pool construction.
2. Distinct configuration values (database_url vs auth_database_url).
3. Missing authentication URL fails closed when PostgreSQL authentication is enabled.
4. No fallback to the ordinary database URL.
5. Wrong effective role prevents startup (CURRENT_USER != 'veltrix_auth').
6. veltrix_app cannot be accepted as the authentication role (neither as CURRENT_USER nor
   SESSION_USER).
7. veltrix_auth_definer cannot be accepted as the authentication role (neither as CURRENT_USER
   nor SESSION_USER).
8. Superuser and BYPASSRLS roles are rejected on both effective and session users.
9. Authentication connection setup safely assumes the intended role (SET ROLE veltrix_auth).
10. Ordinary executors cannot access the authentication pool.
11. Authentication pool credentials are not exposed in ordinary diagnostics
    (repr, exceptions, logs).
12. Partial startup failure closes already-created pools.
13. Shutdown closes both pools safely (auth pool first, ordinary pool second).
14. SQLite-only behavior remains unchanged.
15. Connection reset and transaction cleanup prevent role state leaking between borrowers.

NOTE ON TEST CLASSIFICATION:
All tests in this module run against in-memory mocked PostgreSQL connections and mock pools.
They test application-level connection management, lifecycle integration, protocol boundaries,
and role verification assertions. They do NOT execute against a live PostgreSQL server.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from veltrix_daemon.app import create_app
from veltrix_daemon.config import (
    Settings,
    normalize_url_for_identity_check,
)
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.storage.db import (
    AUTH_RUNTIME_ROLE,
    DatabaseBackend,
    DatabaseConfigurationError,
    DatabaseConnectionError,
    DatabaseManager,
    PostgresAuthConnectionManager,
    PostgresAuthTransaction,
    PostgresConnectionManager,
    PostgresTransaction,
    create_auth_database_provider,
    create_database_provider,
    reset_auth_connection,
    verify_auth_runtime_role,
)

SAMPLE_APP_SECRET = "AppSecretPassword123!"
SAMPLE_AUTH_SECRET = "AuthSecretPassword456!"
SAMPLE_APP_URL = (
    f"postgresql://veltrix_app_login:{SAMPLE_APP_SECRET}@db.example.com:5432/veltrix_main"
)
SAMPLE_AUTH_URL = (
    f"postgresql://veltrix_auth_login:{SAMPLE_AUTH_SECRET}@db.example.com:5432/veltrix_main"
)


class _MockAuthCursor:
    """Mock cursor for PostgreSQL query results."""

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


class _MockAuthPgConnection:
    """Mock psycopg connection tracking query execution, roles, and transaction boundaries."""

    def __init__(
        self,
        *,
        current_user: str | None = AUTH_RUNTIME_ROLE,
        session_user: str | None = "veltrix_auth_login",
        rolsuper: bool | None = False,
        rolbypassrls: bool | None = False,
        login_rolsuper: bool | None = False,
        login_rolbypassrls: bool | None = False,
        role_exists: bool = True,
        fail_select_1: bool = False,
        fail_user_query: Exception | None = None,
        fail_roles_query: Exception | None = None,
        fail_reset: Exception | None = None,
        fail_set_role: Exception | None = None,
    ) -> None:
        self.current_user = current_user
        self.session_user = session_user
        self.rolsuper = rolsuper
        self.rolbypassrls = rolbypassrls
        self.login_rolsuper = login_rolsuper
        self.login_rolbypassrls = login_rolbypassrls
        self.role_exists = role_exists
        self.fail_select_1 = fail_select_1
        self.fail_user_query = fail_user_query
        self.fail_roles_query = fail_roles_query
        self.fail_reset = fail_reset
        self.fail_set_role = fail_set_role
        self.closed = False
        self.in_transaction = False
        self.executed_queries: list[tuple[str, Any]] = []

    def close(self) -> None:
        self.closed = True

    def execute(self, query: str, params: Any = None) -> _MockAuthCursor:
        self.executed_queries.append((query, params))
        norm = query.strip().upper()

        if "RESET ALL" in norm:
            if self.fail_reset is not None:
                raise self.fail_reset
            if "SET ROLE" in norm:
                target = query.strip().split()[-1].rstrip(";").strip("\"'")
                self.current_user = target
            return _MockAuthCursor([])

        if "SET ROLE" in norm:
            if self.fail_set_role is not None:
                raise self.fail_set_role
            target = query.strip().split()[-1].rstrip(";").strip("\"'")
            self.current_user = target
            return _MockAuthCursor([])

        if "SELECT CURRENT_USER, SESSION_USER" in norm:
            if self.fail_user_query is not None:
                raise self.fail_user_query
            return _MockAuthCursor([(self.current_user, self.session_user)])

        if "SELECT CURRENT_USER" in norm:
            if self.fail_user_query is not None:
                raise self.fail_user_query
            if self.current_user is None:
                return _MockAuthCursor([(None,)])
            return _MockAuthCursor([(self.current_user,)])

        if "FROM PG_ROLES" in norm:
            if self.fail_roles_query is not None:
                raise self.fail_roles_query
            if not self.role_exists:
                return _MockAuthCursor([])
            rolname = params[0] if params else self.current_user
            if rolname == self.session_user:
                return _MockAuthCursor([(rolname, self.login_rolsuper, self.login_rolbypassrls)])
            return _MockAuthCursor([(rolname, self.rolsuper, self.rolbypassrls)])

        if "SELECT 1" in norm:
            if self.fail_select_1:
                return _MockAuthCursor([(0,)])
            return _MockAuthCursor([(1,)])

        return _MockAuthCursor([("ok",)])

    def rollback(self) -> None:
        self.executed_queries.append(("ROLLBACK", None))
        self.in_transaction = False

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        self.in_transaction = True
        self.executed_queries.append(("BEGIN", None))
        try:
            yield
        except Exception:
            self.in_transaction = False
            self.executed_queries.append(("ROLLBACK", None))
            raise
        else:
            self.in_transaction = False
            self.executed_queries.append(("COMMIT", None))


class _MockAuthConnectionPool:
    """Mock connection pool recording lifecycle hooks and borrowed connections."""

    def __init__(
        self,
        conn: _MockAuthPgConnection,
        *,
        configure: Any | None = None,
        reset: Any | None = None,
    ) -> None:
        self.conn = conn
        self.configure_hook = configure
        self.reset_hook = reset
        self.is_open = False
        self.closed = False
        self.open_call_count = 0
        self.close_call_count = 0

    def open(self, wait: bool = True, timeout: float = 10.0) -> None:
        self.is_open = True
        self.open_call_count += 1
        if self.configure_hook:
            self.configure_hook(self.conn)

    def close(self) -> None:
        self.is_open = False
        self.closed = True
        self.close_call_count += 1

    @contextmanager
    def connection(self, timeout: float = 10.0) -> Generator[_MockAuthPgConnection, None, None]:
        if not self.is_open or self.closed:
            raise DatabaseConnectionError("Pool is closed.")
        try:
            yield self.conn
        finally:
            if self.reset_hook and not self.conn.closed:
                self.reset_hook(self.conn)


def _auth_pool_factory_builder(
    conn: _MockAuthPgConnection,
) -> tuple[Any, list[_MockAuthConnectionPool]]:
    pools: list[_MockAuthConnectionPool] = []

    def factory(*args: Any, **kwargs: Any) -> _MockAuthConnectionPool:
        configure = kwargs.get("configure")
        reset = kwargs.get("reset")
        pool = _MockAuthConnectionPool(conn, configure=configure, reset=reset)
        pools.append(pool)
        return pool

    return factory, pools


# ==============================================================================
# 1. Separate Ordinary and Authentication Pool Construction
# ==============================================================================


def test_separate_ordinary_and_auth_pool_construction(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 1: Verify separate construction of ordinary and authentication pools."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        database_url=SAMPLE_APP_URL,
        auth_database_url=SAMPLE_AUTH_URL,
        db_pool_min_size=2,
        db_pool_max_size=5,
        auth_db_pool_min_size=1,
        auth_db_pool_max_size=3,
    )

    app_conn = _MockAuthPgConnection(current_user="veltrix_app", session_user="veltrix_app_login")
    app_factory, app_pools = _auth_pool_factory_builder(app_conn)

    auth_conn = _MockAuthPgConnection(
        current_user="veltrix_auth", session_user="veltrix_auth_login"
    )
    auth_factory, auth_pools = _auth_pool_factory_builder(auth_conn)

    app_mgr = create_database_provider(settings, pool_factory=app_factory)
    auth_mgr = create_auth_database_provider(settings, pool_factory=auth_factory)

    assert isinstance(app_mgr, PostgresConnectionManager)
    assert isinstance(auth_mgr, PostgresAuthConnectionManager)

    # Independent pool instances
    assert cast(object, app_mgr) is not cast(object, auth_mgr)
    assert app_mgr.min_size == 2
    assert app_mgr.max_size == 5
    assert auth_mgr.min_size == 1
    assert auth_mgr.max_size == 3

    # Initialize both pools
    app_mgr.initialize()
    auth_mgr.initialize()

    assert len(app_pools) == 1
    assert len(auth_pools) == 1
    assert app_pools[0] is not auth_pools[0]
    assert app_pools[0].is_open is True
    assert auth_pools[0].is_open is True

    # Shutdown
    auth_mgr.close()
    app_mgr.close()

    assert auth_pools[0].closed is True
    assert app_pools[0].closed is True


# ==============================================================================
# 2. Distinct Configuration Values
# ==============================================================================


def test_distinct_configuration_values(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 2: Verify distinct database_url and auth_database_url configuration."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        database_url=SAMPLE_APP_URL,
        auth_database_url=SAMPLE_AUTH_URL,
    )
    assert settings.database_url is not None
    assert settings.auth_database_url is not None
    assert settings.database_url != settings.auth_database_url
    assert "veltrix_app" in settings.database_url
    assert "veltrix_auth_login" in settings.auth_database_url

    # Identical URLs fail closed immediately
    with pytest.raises(
        ValidationError,
        match="VELTRIX_AUTH_DATABASE_URL cannot be identical to VELTRIX_DATABASE_URL",
    ):
        Settings(
            env="test",
            data_dir=tmp_path / "data",
            database_url=SAMPLE_APP_URL,
            auth_database_url=SAMPLE_APP_URL,
        )


# ==============================================================================
# 3. Missing Authentication URL Fails Closed When Enabled
# ==============================================================================


def test_missing_auth_url_fails_closed_when_postgres_auth_enabled(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 3: Verify missing auth URL fails closed when postgres auth is enabled."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        database_url=SAMPLE_APP_URL,
        auth_database_url=None,
        postgres_auth_enabled=True,  # Explicitly enabled
    )

    with pytest.raises(
        DatabaseConfigurationError,
        match="PostgreSQL authentication backend requires VELTRIX_AUTH_DATABASE_URL",
    ):
        create_auth_database_provider(settings)


# ==============================================================================
# 4. No Fallback to Ordinary Database URL
# ==============================================================================


def test_no_fallback_to_ordinary_database_url(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 4: Verify auth provider never falls back to ordinary database URL."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        database_url=SAMPLE_APP_URL,
        auth_database_url=None,
        postgres_auth_enabled=True,
    )
    with pytest.raises(DatabaseConfigurationError):
        create_auth_database_provider(settings)

    # Provider is NOT constructed using the ordinary URL
    with pytest.raises(
        DatabaseConfigurationError,
        match="VELTRIX_AUTH_DATABASE_URL cannot be identical to VELTRIX_DATABASE_URL",
    ):
        # Even if someone attempts to pass the ordinary URL as auth_database_url to the factory
        settings_reused = Settings(
            env="test",
            data_dir=tmp_path / "data",
            database_url=SAMPLE_APP_URL,
            auth_database_url=SAMPLE_AUTH_URL,
        )
        # Force identical URLs at factory level
        settings_reused.auth_database_url = settings_reused.database_url
        create_auth_database_provider(settings_reused)


# ==============================================================================
# 5. Wrong Effective Role Prevents Startup
# ==============================================================================


def test_wrong_effective_role_prevents_startup() -> None:
    """[MOCKED UNIT] Test 5: Verify effective role other than veltrix_auth fails closed."""
    conn = _MockAuthPgConnection(
        current_user="unauthorized_role", session_user="veltrix_auth_login"
    )
    tx = PostgresAuthTransaction(conn)  # type: ignore[arg-type]

    with pytest.raises(
        DatabaseConfigurationError,
        match=r"PostgreSQL auth runtime role mismatch.*effective role is 'unauthorized_role'",
    ):
        verify_auth_runtime_role(tx)


# ==============================================================================
# 6. veltrix_app Cannot Be Accepted as Authentication Role
# ==============================================================================


def test_veltrix_app_rejected_as_authentication_role() -> None:
    """[MOCKED UNIT] Test 6: Verify veltrix_app is rejected as effective or session role."""
    # Case A: veltrix_app as effective role
    conn_a = _MockAuthPgConnection(current_user="veltrix_app", session_user="some_login")
    tx_a = PostgresAuthTransaction(conn_a)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match="Authentication connection effective role cannot be 'veltrix_app'",
    ):
        verify_auth_runtime_role(tx_a)

    # Case B: veltrix_app as session_user (login identity)
    conn_b = _MockAuthPgConnection(current_user="veltrix_auth", session_user="veltrix_app")
    tx_b = PostgresAuthTransaction(conn_b)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match=(
            r"Authentication connection cannot use ordinary application credentials "
            r"\('veltrix_app'\)"
        ),
    ):
        verify_auth_runtime_role(tx_b)


# ==============================================================================
# 7. veltrix_auth_definer Cannot Be Accepted as Authentication Role
# ==============================================================================


def test_veltrix_auth_definer_rejected_as_authentication_role() -> None:
    """[MOCKED UNIT] Test 7: Verify veltrix_auth_definer is rejected as role."""
    # Case A: veltrix_auth_definer as effective role
    conn_a = _MockAuthPgConnection(current_user="veltrix_auth_definer", session_user="some_login")
    tx_a = PostgresAuthTransaction(conn_a)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match="Authentication connection effective role cannot be 'veltrix_auth_definer'",
    ):
        verify_auth_runtime_role(tx_a)

    # Case B: veltrix_auth_definer as login identity
    conn_b = _MockAuthPgConnection(current_user="veltrix_auth", session_user="veltrix_auth_definer")
    tx_b = PostgresAuthTransaction(conn_b)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match=(
            r"Authentication connection cannot use definer role credentials "
            r"\('veltrix_auth_definer'\)"
        ),
    ):
        verify_auth_runtime_role(tx_b)


# ==============================================================================
# 8. Superuser and BYPASSRLS Roles Are Rejected
# ==============================================================================


def test_superuser_and_bypassrls_roles_rejected() -> None:
    """[MOCKED UNIT] Test 8: Verify superuser and BYPASSRLS privileges fail closed on auth pool."""
    # Case A: Effective role is superuser
    conn_super = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
        rolsuper=True,
        rolbypassrls=False,
    )
    tx_super = PostgresAuthTransaction(conn_super)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match="auth role 'veltrix_auth' has superuser privileges \\(rolsuper=true\\)",
    ):
        verify_auth_runtime_role(tx_super)

    # Case B: Effective role has BYPASSRLS
    conn_bypass = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
        rolsuper=False,
        rolbypassrls=True,
    )
    tx_bypass = PostgresAuthTransaction(conn_bypass)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match="auth role 'veltrix_auth' has BYPASSRLS privilege \\(rolbypassrls=true\\)",
    ):
        verify_auth_runtime_role(tx_bypass)

    # Case C: Session user is superuser
    conn_login_super = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
        rolsuper=False,
        rolbypassrls=False,
        login_rolsuper=True,
    )
    tx_login_super = PostgresAuthTransaction(conn_login_super)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match="auth login role 'veltrix_auth_login' has superuser privileges \\(rolsuper=true\\)",
    ):
        verify_auth_runtime_role(tx_login_super)

    # Case D: Session user has BYPASSRLS
    conn_login_bypass = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
        rolsuper=False,
        rolbypassrls=False,
        login_rolbypassrls=True,
    )
    tx_login_bypass = PostgresAuthTransaction(conn_login_bypass)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match=r"auth login role 'veltrix_auth_login' has BYPASSRLS privilege \(rolbypassrls=true\)",
    ):
        verify_auth_runtime_role(tx_login_bypass)


# ==============================================================================
# 9. Authentication Connection Setup Safely Assumes Intended Role
# ==============================================================================


def test_auth_connection_setup_safely_assumes_intended_role(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 9: Verify connection configuration executes SET ROLE veltrix_auth."""
    conn = _MockAuthPgConnection(current_user="initial_login", session_user="veltrix_auth_login")
    factory, _pools = _auth_pool_factory_builder(conn)

    auth_mgr = PostgresAuthConnectionManager(
        SAMPLE_AUTH_URL,
        pool_factory=factory,
    )
    auth_mgr.initialize()

    # Pool configure hook executed SET ROLE veltrix_auth;
    assert any("SET ROLE veltrix_auth" in q[0] for q in conn.executed_queries)
    assert conn.current_user == "veltrix_auth"

    # Transaction checkout also ensures role is set
    with auth_mgr.transaction() as tx:
        assert tx.is_active is True
        row = tx.fetchone("SELECT 1;")
        assert row == (1,)

    auth_mgr.close()


# ==============================================================================
# 10. Ordinary Executors Cannot Access Authentication Pool
# ==============================================================================


def test_ordinary_executors_cannot_access_auth_pool(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 10: Verify ordinary DatabaseExecutor instances cannot access auth pool."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        database_url=SAMPLE_APP_URL,
        auth_database_url=SAMPLE_AUTH_URL,
    )
    app_conn = _MockAuthPgConnection(current_user="veltrix_app", session_user="veltrix_app_login")
    auth_conn = _MockAuthPgConnection(
        current_user="veltrix_auth", session_user="veltrix_auth_login"
    )
    app_factory, _ = _auth_pool_factory_builder(app_conn)
    auth_factory, _ = _auth_pool_factory_builder(auth_conn)

    app_mgr = create_database_provider(settings, pool_factory=app_factory)
    auth_mgr = create_auth_database_provider(settings, pool_factory=auth_factory)

    assert not hasattr(app_mgr, "auth_database_url")
    assert not hasattr(app_mgr, "_auth_pool")
    assert not hasattr(app_mgr, "is_auth_provider")

    assert getattr(auth_mgr, "is_auth_provider", False) is True

    # App transaction cannot access auth transaction
    app_mgr.initialize()
    with app_mgr.transaction() as app_tx:
        assert isinstance(app_tx, PostgresTransaction)
        assert not hasattr(app_tx, "is_auth_transaction")

    app_mgr.close()


# ==============================================================================
# 11. Authentication Pool Credentials Not Exposed in Diagnostics
# ==============================================================================


def test_auth_pool_credentials_not_exposed_in_diagnostics() -> None:
    """[MOCKED UNIT] Test 11: Verify credentials and passwords are redacted in repr and errors."""
    auth_mgr = PostgresAuthConnectionManager(SAMPLE_AUTH_URL)

    repr_str = repr(auth_mgr)
    assert SAMPLE_AUTH_SECRET not in repr_str
    assert "***:***@" in repr_str

    # Configuration error must redact credentials
    bad_url = f"postgresql://veltrix_user:{SAMPLE_AUTH_SECRET}@bad_host:99999/db"
    with pytest.raises(DatabaseConfigurationError) as exc_info:
        PostgresAuthConnectionManager(bad_url)

    assert SAMPLE_AUTH_SECRET not in str(exc_info.value)


# ==============================================================================
# 12. Partial Startup Failure Closes Already-Created Pools
# ==============================================================================


@pytest.mark.asyncio
async def test_partial_startup_failure_closes_already_created_pools(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 12: Verify startup failure in auth pool closes already-opened app pool."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
        database_url=SAMPLE_APP_URL,
        auth_database_url=SAMPLE_AUTH_URL,
        postgres_auth_enabled=True,
    )
    app = create_app(settings)

    # Ordinary app connection succeeds
    app_conn = _MockAuthPgConnection(current_user="veltrix_app", session_user="veltrix_app_login")
    app_factory, app_pools = _auth_pool_factory_builder(app_conn)
    app_mgr = create_database_provider(settings, pool_factory=app_factory)
    app.state.db_provider = app_mgr

    # Auth connection role check FAILS (e.g. login identity is superuser)
    bad_auth_conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
        login_rolsuper=True,
    )
    auth_factory, auth_pools = _auth_pool_factory_builder(bad_auth_conn)
    auth_mgr = create_auth_database_provider(settings, pool_factory=auth_factory)
    app.state.auth_db_provider = auth_mgr

    with pytest.raises(
        DatabaseConfigurationError,
        match="auth login role 'veltrix_auth_login' has superuser privileges",
    ):
        async with lifespan(app):
            pass

    # Verify both pools are cleanly closed and no resources leaked
    assert app_pools[0].closed is True
    assert auth_pools[0].closed is True
    assert getattr(app.state, "is_ready", False) is False
    assert not settings.pid_file.exists()


# ==============================================================================
# 13. Shutdown Closes Both Pools
# ==============================================================================


@pytest.mark.asyncio
async def test_shutdown_closes_both_pools(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 13: Verify daemon shutdown closes both pools in correct sequence."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
        database_url=SAMPLE_APP_URL,
        auth_database_url=SAMPLE_AUTH_URL,
        postgres_auth_enabled=True,
    )
    app = create_app(settings)

    app_conn = _MockAuthPgConnection(current_user="veltrix_app", session_user="veltrix_app_login")
    app_factory, app_pools = _auth_pool_factory_builder(app_conn)
    app_mgr = create_database_provider(settings, pool_factory=app_factory)
    app.state.db_provider = app_mgr

    auth_conn = _MockAuthPgConnection(
        current_user="veltrix_auth", session_user="veltrix_auth_login"
    )
    auth_factory, auth_pools = _auth_pool_factory_builder(auth_conn)
    auth_mgr = create_auth_database_provider(settings, pool_factory=auth_factory)
    assert auth_mgr is not None
    app.state.auth_db_provider = auth_mgr

    close_order: list[str] = []
    orig_auth_close = auth_mgr.close
    orig_app_close = app_mgr.close

    def tracking_auth_close() -> None:
        close_order.append("auth")
        orig_auth_close()

    def tracking_app_close() -> None:
        close_order.append("app")
        orig_app_close()

    auth_mgr.close = tracking_auth_close  # type: ignore[method-assign]
    app_mgr.close = tracking_app_close  # type: ignore[method-assign]

    async with lifespan(app):
        assert app.state.is_ready is True
        assert app.state.is_alive is True

    # Auth pool closed first, app pool closed second
    assert close_order == ["auth", "app"]
    assert app_pools[0].closed is True
    assert auth_pools[0].closed is True
    assert app.state.db_provider is None
    assert app.state.auth_db_provider is None


# ==============================================================================
# 14. SQLite-Only Behavior Remains Unchanged
# ==============================================================================


@pytest.mark.asyncio
async def test_sqlite_only_behavior_remains_unchanged(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 14: Verify SQLite startup and lifecycle are completely untouched."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        database_url=None,
        auth_database_url=None,
    )
    app = create_app(settings)

    # Provider is SQLite DatabaseManager; auth provider is None
    provider = create_database_provider(settings)
    auth_provider = create_auth_database_provider(settings)

    assert isinstance(provider, DatabaseManager)
    assert auth_provider is None

    async with lifespan(app):
        assert app.state.is_ready is True
        assert app.state.db_backend == DatabaseBackend.SQLITE
        assert isinstance(app.state.db, DatabaseManager)
        assert getattr(app.state, "auth_db_provider", None) is None


# ==============================================================================
# 15. Connection Reset and Transaction Cleanup Prevent Role Leaking
# ==============================================================================


def test_connection_reset_and_transaction_cleanup_prevent_role_leaking(
    tmp_path: Path,
) -> None:
    """[MOCKED UNIT] Test 15: Verify reset hook re-establishes veltrix_auth and purges state."""
    conn = _MockAuthPgConnection(current_user="veltrix_auth", session_user="veltrix_auth_login")

    # Borrower A manipulates session state
    conn.execute("SET LOCAL timezone = 'UTC';")
    conn.execute("SET ROLE some_other_role;")
    assert conn.current_user == "some_other_role"

    # Returning connection to the pool triggers reset_auth_connection
    reset_auth_connection(conn)  # type: ignore[arg-type]

    # Verify RESET ALL and SET ROLE veltrix_auth were executed
    assert ("RESET ALL; SET ROLE veltrix_auth;", None) in conn.executed_queries
    assert conn.current_user == "veltrix_auth"


# ==============================================================================
# 16. F-01 Exact Login Identity Verification Tests
# ==============================================================================


def test_auth_runtime_role_verification_exact_login_match() -> None:
    """[MOCKED UNIT] Test 16a: Verify exact session_user matches expected login identity."""
    conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
    )
    tx = PostgresAuthTransaction(conn)  # type: ignore[arg-type]
    verify_auth_runtime_role(tx)  # Succeeds without error


def test_auth_runtime_role_verification_rejects_arbitrary_login_role() -> None:
    """[MOCKED UNIT] Test 16b: Reject arbitrary login role even if current_user is veltrix_auth."""
    conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="some_other_login",
    )
    tx = PostgresAuthTransaction(conn)  # type: ignore[arg-type]
    with pytest.raises(
        DatabaseConfigurationError,
        match="login user is 'some_other_login', expected 'veltrix_auth_login'",
    ):
        verify_auth_runtime_role(tx)


@pytest.mark.parametrize(
    "forbidden_role",
    [
        "veltrix_app",
        "veltrix_app_login",
        "veltrix_auth_definer",
        "postgres",
        "veltrix_admin",
    ],
)
def test_auth_runtime_role_verification_rejects_forbidden_login_roles(forbidden_role: str) -> None:
    """[MOCKED UNIT] Test 16c: Reject forbidden and administrative login identities on auth pool."""
    conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user=forbidden_role,
    )
    tx = PostgresAuthTransaction(conn)  # type: ignore[arg-type]
    with pytest.raises(DatabaseConfigurationError):
        verify_auth_runtime_role(tx)


def test_settings_login_role_validation_rules(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 16d: Verify settings validate expected login roles."""
    # Blank login role rejected
    with pytest.raises(ValidationError, match="db_expected_login_role cannot be empty"):
        Settings(env="test", data_dir=tmp_path / "data", db_expected_login_role="")

    with pytest.raises(ValidationError, match="auth_db_expected_login_role cannot be empty"):
        Settings(env="test", data_dir=tmp_path / "data", auth_db_expected_login_role="  ")

    # Identical login roles rejected
    with pytest.raises(ValidationError, match="cannot be identical to db_expected_login_role"):
        Settings(
            env="test",
            data_dir=tmp_path / "data",
            db_expected_login_role="custom_role",
            auth_db_expected_login_role="custom_role",
        )

    # Forbidden administrative login role rejected
    with pytest.raises(ValidationError, match="cannot be administrative role"):
        Settings(
            env="test",
            data_dir=tmp_path / "data",
            db_expected_login_role="postgres",
        )

    # Application login role configured as auth role rejected
    with pytest.raises(ValidationError, match="cannot be authentication role"):
        Settings(
            env="test",
            data_dir=tmp_path / "data",
            db_expected_login_role="veltrix_auth_login",
        )

    # Auth login role configured as app role rejected
    with pytest.raises(ValidationError, match="cannot be application role"):
        Settings(
            env="test",
            data_dir=tmp_path / "data",
            auth_db_expected_login_role="veltrix_app_login",
        )


# ==============================================================================
# 17. F-02 Fail-Closed Invariant Startup Tests
# ==============================================================================


def test_postgres_auth_enabled_false_rejected_when_database_url_set(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 17a: Reject postgres_auth_enabled=False when database_url is set."""
    with pytest.raises(
        ValidationError,
        match="postgres_auth_enabled cannot be False when database_url is configured",
    ):
        Settings(
            env="test",
            data_dir=tmp_path / "data",
            database_url=SAMPLE_APP_URL,
            postgres_auth_enabled=False,
        )


def test_production_mode_requires_auth_database_url_at_settings(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 17b: Production mode requires auth_database_url at settings validation."""
    with pytest.raises(
        ValidationError,
        match=r"VELTRIX_AUTH_DATABASE_URL must be configured",
    ):
        Settings(
            env="production",
            data_dir=tmp_path / "data",
            master_key_secret="a" * 64,
            jwt_secret="b" * 64,
            bootstrap_admin_password="ProductionAdminPassword123!",
            database_url=SAMPLE_APP_URL,
            auth_database_url=None,
        )


@pytest.mark.asyncio
async def test_development_mode_lifespan_aborts_without_auth_database_url(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 17c: In development mode, lifespan fails closed if auth URL missing."""
    settings = Settings(
        env="development",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
        database_url=SAMPLE_APP_URL,
        auth_database_url=None,
    )
    app = create_app(settings)
    app_conn = _MockAuthPgConnection(current_user="veltrix_app", session_user="veltrix_app_login")
    app_factory, app_pools = _auth_pool_factory_builder(app_conn)
    app_mgr = create_database_provider(settings, pool_factory=app_factory)
    app.state.db_provider = app_mgr

    with pytest.raises(
        DatabaseConfigurationError,
        match=r"VELTRIX_AUTH_DATABASE_URL.*mandatory",
    ):
        async with lifespan(app):
            pass

    # Verify fail-closed invariant: app pool closed, PID released, not ready
    assert app_pools[0].closed is True
    assert not settings.pid_file.exists()
    assert getattr(app.state, "is_ready", False) is False


@pytest.mark.asyncio
async def test_test_mode_lifespan_aborts_without_auth_database_url(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 17d: In test mode, lifespan fails closed if auth URL missing."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
        database_url=SAMPLE_APP_URL,
        auth_database_url=None,
    )
    app = create_app(settings)
    app_conn = _MockAuthPgConnection(current_user="veltrix_app", session_user="veltrix_app_login")
    app_factory, app_pools = _auth_pool_factory_builder(app_conn)
    app_mgr = create_database_provider(settings, pool_factory=app_factory)
    app.state.db_provider = app_mgr

    with pytest.raises(
        DatabaseConfigurationError,
        match=r"VELTRIX_AUTH_DATABASE_URL.*mandatory",
    ):
        async with lifespan(app):
            pass

    assert app_pools[0].closed is True
    assert not settings.pid_file.exists()
    assert getattr(app.state, "is_ready", False) is False


# ==============================================================================
# 18. F-03 Identity & Endpoint Collision Detection Tests
# ==============================================================================


def test_endpoint_collision_normalization() -> None:
    """[MOCKED UNIT] Test 18a: Verify URL normalization handles default port and query ordering."""
    norm1 = normalize_url_for_identity_check(
        "postgresql://user:pass@db.example.com/veltrix?b=2&a=1"
    )
    norm2 = normalize_url_for_identity_check(
        "postgresql://user:pass@DB.EXAMPLE.COM:5432/VELTRIX?a=1&b=2"
    )

    assert norm1["host"] == "db.example.com"
    assert norm1["port"] == 5432
    assert norm1["db"] == "veltrix"
    assert norm1["query"] == [("a", ["1"]), ("b", ["2"])]

    assert norm2["host"] == "db.example.com"
    assert norm2["port"] == 5432
    assert norm2["db"] == "veltrix"
    assert norm2["query"] == [("a", ["1"]), ("b", ["2"])]

    # Both normalized dictionaries are identical across representations
    assert norm1 == norm2


def test_identical_usernames_across_urls_rejected(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 18b: Reject identical usernames on app and auth URLs."""
    url_app = "postgresql://same_login:pass@host1.example.com:5432/main"
    url_auth = "postgresql://same_login:pass@host2.example.com:5432/auth_db"

    # Attempting to configure same username for both pools must fail validation
    with pytest.raises(ValidationError):
        Settings(
            env="test",
            data_dir=tmp_path / "data",
            database_url=url_app,
            auth_database_url=url_auth,
            db_expected_login_role="same_login",
            auth_db_expected_login_role="same_login",
        )


def test_distinct_login_roles_on_same_database_accepted(tmp_path: Path) -> None:
    """[MOCKED UNIT] Test 18c: Accept distinct login roles on same database endpoint."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        database_url=SAMPLE_APP_URL,
        auth_database_url=SAMPLE_AUTH_URL,
    )
    assert settings.database_url is not None
    assert settings.auth_database_url is not None
    assert "veltrix_app_login" in settings.database_url
    assert "veltrix_auth_login" in settings.auth_database_url


# ==============================================================================
# 19. F-04 Connection Reset Failure, Cleanup Without Suppression & Recovery Tests
# ==============================================================================


def test_auth_transaction_reset_failure_closes_conn_and_raises() -> None:
    """[MOCKED UNIT] Test 19a: Reset failure during transaction cleanup closes conn and raises."""
    conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
    )
    factory, _pools = _auth_pool_factory_builder(conn)
    auth_mgr = PostgresAuthConnectionManager(SAMPLE_AUTH_URL, pool_factory=factory)
    auth_mgr.initialize()

    # Inject reset failure after pool initialize to trigger during transaction return cleanup
    conn.fail_reset = RuntimeError("connection reset failed abruptly")

    with (
        pytest.raises(
            DatabaseConnectionError,
            match="Failed to reset auth connection on return to pool",
        ),
        auth_mgr.transaction(),
    ):
        pass

    # Assert broken connection was closed so pool discards it
    assert conn.closed is True


def test_auth_transaction_preserves_original_tx_error_when_reset_fails() -> None:
    """[MOCKED UNIT] Test 19b: Original tx error preserved when cleanup reset also fails."""
    conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
    )
    factory, _pools = _auth_pool_factory_builder(conn)
    auth_mgr = PostgresAuthConnectionManager(SAMPLE_AUTH_URL, pool_factory=factory)
    auth_mgr.initialize()

    # Inject reset failure after pool initialize
    conn.fail_reset = RuntimeError("connection reset failed abruptly")

    with (
        pytest.raises(
            ZeroDivisionError,
            match="original business logic error",
        ),
        auth_mgr.transaction(),
    ):
        raise ZeroDivisionError("original business logic error")

    # Connection must still be closed to discard broken state
    assert conn.closed is True


def test_reset_auth_connection_closes_broken_connection_on_error() -> None:
    """[MOCKED UNIT] Test 19c: Pool reset hook closes broken connection before re-raising."""
    conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
        fail_reset=RuntimeError("socket reset failed"),
    )
    with pytest.raises(RuntimeError, match="socket reset failed"):
        reset_auth_connection(conn)  # type: ignore[arg-type]

    assert conn.closed is True


def test_checkout_set_role_failure_closes_conn_and_raises() -> None:
    """[MOCKED UNIT] Test 19d: Failure during checkout SET ROLE closes conn and raises."""
    conn = _MockAuthPgConnection(
        current_user="veltrix_auth",
        session_user="veltrix_auth_login",
    )
    factory, _pools = _auth_pool_factory_builder(conn)
    auth_mgr = PostgresAuthConnectionManager(SAMPLE_AUTH_URL, pool_factory=factory)
    auth_mgr.initialize()

    # Inject SET ROLE failure after initialization to trigger during transaction checkout
    conn.fail_set_role = RuntimeError("permission denied for SET ROLE on checkout")

    with (
        pytest.raises(
            DatabaseConnectionError,
            match="Failed to set auth role 'veltrix_auth' on checkout",
        ),
        auth_mgr.transaction(),
    ):
        pass

    assert conn.closed is True
