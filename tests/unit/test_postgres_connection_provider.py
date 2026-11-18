"""Unit Tests for Dual-Backend Database Provider & PostgreSQL Connection Pool (PR A1).

Validates:
- Default SQLite backend selection and backward compatibility when DATABASE_URL is unset
- PostgreSQL URL validation, normalization, TLS sslmode=require enforcement
- Pool initialization, idempotent no-duplicate-pool behavior, and clean shutdown
- Failed pool initialization cleanup and no silent fallback to SQLite
- Explicit transaction commit, rollback, exception propagation, and boundary enforcement
- Connection reuse across pooled transactions without raw connection exposure
- Secret-safe error messages, logging, and repr output
- FastAPI ASGI lifespan and dependency singleton lifecycle
"""

from __future__ import annotations

import logging
import os
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any
from unittest.mock import patch

import httpx
import psycopg
import pytest
from fastapi import Depends
from pydantic import ValidationError

from veltrix_daemon.api.dependencies import get_db, get_db_provider
from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings, load_settings_safe, mask_database_url
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseConfigurationError,
    DatabaseConnectionError,
    DatabaseManager,
    DatabaseProvider,
    DatabaseTransactionError,
    PostgresConnectionManager,
    create_auth_database_provider,
    create_database_provider,
    sanitize_db_error,
    select_database_backend,
)

SAMPLE_APP_LOGIN = "veltrix_app_login"
SAMPLE_AUTH_LOGIN = "veltrix_auth_login"
SAMPLE_SECRET = "Sup3rS3cretP@ssword99!"
SAMPLE_PG_URL = f"postgresql://{SAMPLE_APP_LOGIN}:{SAMPLE_SECRET}@db.example.com:5432/veltrix_test"
SAMPLE_AUTH_URL = (
    f"postgresql://{SAMPLE_AUTH_LOGIN}:{SAMPLE_SECRET}@db.example.com:5432/veltrix_test"
)


class _FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]] | None = None) -> None:
        self._rows = rows or []
        self._idx = 0

    def fetchone(self) -> tuple[Any, ...] | None:
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakePgConnection:
    def __init__(
        self,
        conn_id: int,
        *,
        fail_select_1: bool = False,
        current_user: str = "veltrix_app",
        session_user: str = "veltrix_app_login",
    ) -> None:
        self.conn_id = conn_id
        self.fail_select_1 = fail_select_1
        self.current_user = current_user
        self.session_user = session_user
        self.closed = False
        self.in_transaction = False
        self.events: list[str] = []
        self.executed: list[tuple[str, Any]] = []

    def close(self) -> None:
        self.closed = True

    def execute(self, query: str, params: Any = None) -> _FakeCursor:
        self.executed.append((query, params))
        norm = query.strip().upper()
        if "SET ROLE" in norm:
            target = query.strip().split()[-1].rstrip(";").strip("\"'")
            self.current_user = target
            return _FakeCursor([])
        if norm.startswith("SELECT 1"):
            if self.fail_select_1:
                return _FakeCursor([(0,)])
            return _FakeCursor([(1,)])
        if "CURRENT_USER" in norm:
            return _FakeCursor([(self.current_user, self.session_user)])
        if "PG_ROLES" in norm:
            rolname = params[0] if params else self.current_user
            return _FakeCursor([(rolname, False, False)])
        return _FakeCursor([("ok",)])

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        self.in_transaction = True
        self.events.append("BEGIN")
        try:
            yield
        except Exception:
            self.in_transaction = False
            self.events.append("ROLLBACK")
            raise
        else:
            self.in_transaction = False
            self.events.append("COMMIT")


class _FakePool:
    def __init__(
        self,
        *,
        conninfo: str,
        min_size: int,
        max_size: int,
        timeout: float,
        open: bool,  # noqa: A002
        check: Any,
        kwargs: dict[str, Any],
        fail_on_open: Exception | None = None,
        fail_on_checkout: Exception | None = None,
        fail_select_1: bool = False,
    ) -> None:
        self.conninfo = conninfo
        self.min_size = min_size
        self.max_size = max_size
        self.timeout = timeout
        self.open_arg = open
        self.check = check
        self.kwargs = kwargs
        self.fail_on_open = fail_on_open
        self.fail_on_checkout = fail_on_checkout
        self.fail_select_1 = fail_select_1

        self.is_open = False
        self.closed_count = 0
        self.open_calls = 0
        is_auth = "veltrix_auth" in conninfo
        user = "veltrix_auth" if is_auth else "veltrix_app"
        login = "veltrix_auth_login" if is_auth else "veltrix_app_login"
        self.available: list[_FakePgConnection] = [
            _FakePgConnection(1, fail_select_1=fail_select_1, current_user=user, session_user=login)
        ]
        self.checked_out: set[int] = set()

    def open(self, wait: bool = False, timeout: float = 30.0) -> None:
        self.open_calls += 1
        if self.fail_on_open is not None:
            raise self.fail_on_open
        self.is_open = True

    def close(self) -> None:
        self.is_open = False
        self.closed_count += 1

    @contextmanager
    def connection(self, timeout: float = 10.0) -> Generator[_FakePgConnection, None, None]:
        if self.fail_on_checkout is not None:
            raise self.fail_on_checkout
        if not self.available:
            raise RuntimeError("No fake connections available")
        conn = self.available.pop(0)
        self.checked_out.add(conn.conn_id)
        try:
            yield conn
        finally:
            self.checked_out.remove(conn.conn_id)
            assert not conn.in_transaction, "Connection returned to pool with active transaction"
            self.available.append(conn)


class _PoolFactoryRecorder:
    def __init__(
        self,
        *,
        fail_on_open: Exception | None = None,
        fail_on_checkout: Exception | None = None,
        fail_select_1: bool = False,
    ) -> None:
        self.fail_on_open = fail_on_open
        self.fail_on_checkout = fail_on_checkout
        self.fail_select_1 = fail_select_1
        self.pools: list[_FakePool] = []

    def __call__(self, **kwargs: Any) -> _FakePool:
        pool = _FakePool(
            conninfo=kwargs["conninfo"],
            min_size=kwargs["min_size"],
            max_size=kwargs["max_size"],
            timeout=kwargs["timeout"],
            open=kwargs["open"],
            check=kwargs["check"],
            kwargs=kwargs["kwargs"],
            fail_on_open=self.fail_on_open,
            fail_on_checkout=self.fail_on_checkout,
            fail_select_1=self.fail_select_1,
        )
        self.pools.append(pool)
        return pool


# ==============================================================================
# 1. Backend Selection & SQLite Compatibility
# ==============================================================================


def test_default_backend_is_sqlite_when_database_url_unset(tmp_path: Path) -> None:
    """Verify SQLite remains the default backend when DATABASE_URL is absent or blank."""
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("DATABASE_URL", None)
        os.environ.pop("VELTRIX_DATABASE_URL", None)
        settings = Settings(env="test", data_dir=tmp_path)
        assert settings.database_url is None
        assert select_database_backend(settings) == DatabaseBackend.SQLITE

        provider = create_database_provider(settings)
        assert isinstance(provider, DatabaseManager)
        assert provider.backend == DatabaseBackend.SQLITE
        provider.initialize()
        assert provider.is_initialized is True
        assert provider.health_check() is True
        provider.close()
        assert provider.is_initialized is False


def test_whitespace_database_url_falls_back_to_sqlite(tmp_path: Path) -> None:
    """Verify empty or whitespace-only DATABASE_URL resolves cleanly to SQLite."""
    with patch.dict(os.environ, {"DATABASE_URL": "   "}):
        settings = Settings(env="test", data_dir=tmp_path)
        assert settings.database_url is None
        assert select_database_backend(settings) == DatabaseBackend.SQLITE


def test_sqlite_transaction_commit_and_rollback(tmp_path: Path) -> None:
    """Preserve existing SQLite transaction commit and rollback semantics."""
    db = DatabaseManager(tmp_path / "compat.db")
    with db.transaction() as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT NOT NULL);")
        conn.execute("INSERT INTO items (val) VALUES (?);", ("committed",))

    with pytest.raises(RuntimeError, match="abort"), db.transaction() as conn:
        conn.execute("INSERT INTO items (val) VALUES (?);", ("rolled_back",))
        raise RuntimeError("abort")

    rows = db.execute_query("SELECT val FROM items;")
    assert [r["val"] for r in rows] == ["committed"]


# ==============================================================================
# 2. PostgreSQL Backend Selection, URL Validation & TLS Enforcement
# ==============================================================================


def test_postgres_backend_selection_via_database_url(tmp_path: Path) -> None:
    """Verify DATABASE_URL and VELTRIX_DATABASE_URL select PostgreSQL and enforce sslmode."""
    with patch.dict(os.environ, {"DATABASE_URL": SAMPLE_PG_URL}):
        settings = Settings(env="test", data_dir=tmp_path)
        assert select_database_backend(settings) == DatabaseBackend.POSTGRESQL
        assert settings.database_url is not None
        assert "sslmode=require" in settings.database_url

    alt_url = f"postgres://{SAMPLE_APP_LOGIN}:{SAMPLE_SECRET}@ep-test.neon.tech/neondb"
    with patch.dict(os.environ, {"VELTRIX_DATABASE_URL": alt_url}):
        settings_alt = Settings(env="test", data_dir=tmp_path)
        assert select_database_backend(settings_alt) == DatabaseBackend.POSTGRESQL
        assert settings_alt.database_url is not None
        assert settings_alt.database_url.startswith("postgresql://")
        assert "sslmode=require" in settings_alt.database_url


@pytest.mark.parametrize(
    "bad_url",
    [
        "mysql://user:pass@localhost:3306/veltrix",
        "http://localhost:5432/veltrix",
        "not-a-valid-url",
        "postgresql:///missing_host",
        "postgresql://user:pass@localhost:5432/",
        "postgresql://user:pass@localhost:99999/veltrix",
        f"postgresql://user:{SAMPLE_SECRET}@db.example.com/veltrix?sslmode=disable",
        f"postgresql://user:{SAMPLE_SECRET}@db.example.com/veltrix?sslmode=allow",
        f"postgresql://user:{SAMPLE_SECRET}@db.example.com/veltrix?sslmode=prefer",
        f"postgresql://user:{SAMPLE_SECRET}@db.example.com/veltrix?sslmode=",
    ],
)
def test_invalid_or_insecure_postgres_urls_rejected_without_secret_leak(
    bad_url: str, tmp_path: Path
) -> None:
    """Verify invalid URLs and non-TLS sslmodes fail validation with secret-safe messages."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(env="test", data_dir=tmp_path, database_url=bad_url)
    assert SAMPLE_SECRET not in str(exc_info.value)

    with pytest.raises(DatabaseConfigurationError) as cfg_exc:
        PostgresConnectionManager(bad_url)
    assert SAMPLE_SECRET not in str(cfg_exc.value)


def test_invalid_pool_bounds_rejected(tmp_path: Path) -> None:
    """Verify invalid pool sizes and timeouts are rejected cleanly."""
    with pytest.raises(ValidationError):
        Settings(env="test", data_dir=tmp_path, db_pool_min_size=4, db_pool_max_size=2)

    with pytest.raises(ValidationError):
        Settings(env="test", data_dir=tmp_path, db_pool_timeout_sec=0)

    with pytest.raises(DatabaseConfigurationError):
        PostgresConnectionManager(SAMPLE_PG_URL, min_size=5, max_size=2)


def test_explicit_postgres_env_failure_does_not_fall_back_to_sqlite() -> None:
    """Ensure load_settings_safe fails closed if DATABASE_URL is explicitly set but invalid."""
    insecure_url = f"postgresql://user:{SAMPLE_SECRET}@db.example.com/veltrix?sslmode=disable"
    with (
        patch.dict(os.environ, {"DATABASE_URL": insecure_url}),
        pytest.raises(ValidationError),
    ):
        load_settings_safe()


# ==============================================================================
# 3. Pool Lifecycle, Transaction Boundaries & Secret Safety
# ==============================================================================


def test_postgres_pool_lifecycle_and_no_duplicate_init(tmp_path: Path) -> None:
    """Verify pool opens once with TLS + prepare_threshold=None, probes SELECT 1, and closes."""
    recorder = _PoolFactoryRecorder()
    settings = Settings(
        env="test",
        data_dir=tmp_path,
        database_url=SAMPLE_PG_URL,
        db_pool_min_size=2,
        db_pool_max_size=5,
        db_pool_timeout_sec=7.5,
        db_connect_timeout_sec=12,
    )
    provider = create_database_provider(settings, pool_factory=recorder)
    assert isinstance(provider, PostgresConnectionManager)
    assert not bool(provider.is_initialized)

    # Do not expose unscoped raw connection checkout
    assert not hasattr(provider, "get_connection")
    assert not hasattr(provider, "connection")

    provider.initialize()
    provider.initialize()  # Idempotent second call must not create a duplicate pool

    assert len(recorder.pools) == 1
    pool = recorder.pools[0]
    assert pool.open_calls == 1
    assert pool.is_open is True
    assert pool.min_size == 2
    assert pool.max_size == 5
    assert pool.timeout == 7.5
    assert pool.kwargs["sslmode"] == "require"
    assert pool.kwargs["connect_timeout"] == 12
    assert pool.kwargs["prepare_threshold"] is None

    assert bool(provider.is_initialized)
    assert provider.health_check() is True

    provider.close()
    provider.close()  # Idempotent close
    assert pool.closed_count == 1
    assert not bool(provider.is_initialized)
    assert provider.health_check() is False


def test_failed_pool_initialization_cleans_up_partial_pool_and_redacts_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify failed pool init closes partial pool, preserves secrets, and raises."""
    raw_driver_error = psycopg.OperationalError(
        f"connection failed for {SAMPLE_PG_URL} password={SAMPLE_SECRET}"
    )
    recorder = _PoolFactoryRecorder(fail_on_open=raw_driver_error)
    mgr = PostgresConnectionManager(SAMPLE_PG_URL, pool_factory=recorder)

    with caplog.at_level(logging.ERROR), pytest.raises(DatabaseConnectionError) as exc_info:
        mgr.initialize()

    assert SAMPLE_SECRET not in str(exc_info.value)
    assert SAMPLE_SECRET not in caplog.text
    assert "***:***@db.example.com:5432/veltrix_test" in str(exc_info.value)
    assert mgr.is_initialized is False
    assert len(recorder.pools) == 1
    assert recorder.pools[0].closed_count == 1


def test_failed_startup_probe_cleans_up_partial_pool() -> None:
    """Verify pool is closed and left uninitialized if startup SELECT 1 probe fails."""
    recorder = _PoolFactoryRecorder(fail_select_1=True)
    mgr = PostgresConnectionManager(SAMPLE_PG_URL, pool_factory=recorder)

    with pytest.raises(DatabaseConnectionError, match="startup probe"):
        mgr.initialize()

    assert mgr.is_initialized is False
    assert recorder.pools[0].closed_count == 1


def test_postgres_transaction_commit_rollback_and_reuse() -> None:
    """Verify explicit transaction commit, rollback on exception, and clean connection reuse."""
    recorder = _PoolFactoryRecorder()
    mgr = PostgresConnectionManager(SAMPLE_PG_URL, pool_factory=recorder)

    # Calling transaction before initialize must fail closed
    with pytest.raises(DatabaseConnectionError, match="not initialized"), mgr.transaction():
        pass

    mgr.initialize()
    pool = recorder.pools[0]
    conn = pool.available[0]
    conn.events.clear()  # Clear startup probe

    # 1. Commit transaction & check boundary enforcement
    with mgr.transaction() as tx:
        assert tx.backend == DatabaseBackend.POSTGRESQL
        assert bool(tx.is_active)
        row = tx.fetchone("SELECT %s::int;", (42,))
        assert row == ("ok",)

    assert not bool(tx.is_active)
    assert conn.events == ["BEGIN", "COMMIT"]
    assert len(pool.checked_out) == 0

    with pytest.raises(DatabaseTransactionError, match="no longer active"):
        tx.execute("SELECT 1;")

    # 2. Exception causes rollback and propagates original exception
    with pytest.raises(ValueError, match="domain failure"), mgr.transaction() as tx2:
        tx2.execute("INSERT INTO dummy VALUES (1);")
        raise ValueError("domain failure")

    assert tx2.is_active is False
    assert conn.events == ["BEGIN", "COMMIT", "BEGIN", "ROLLBACK"]
    assert len(pool.checked_out) == 0

    # 3. Connection reuse after rollback works cleanly
    with mgr.transaction() as tx3:
        rows = tx3.fetchall("SELECT 1;")
        assert rows == [(1,)]

    assert conn.events[-2:] == ["BEGIN", "COMMIT"]
    mgr.close()


def test_secret_masking_and_sanitization_helpers() -> None:
    """Verify URL masking, error sanitization, and manager repr never expose credentials."""
    url_with_token = (
        f"postgresql://admin:{SAMPLE_SECRET}@ep-cool.neon.tech:5432/neondb"
        "?sslmode=require&token=secret_tok_123"
    )
    masked = mask_database_url(url_with_token)
    assert SAMPLE_SECRET not in masked
    assert "secret_tok_123" not in masked
    assert "admin" not in masked
    assert "sslmode=require" in masked

    mgr = PostgresConnectionManager(url_with_token)
    assert SAMPLE_SECRET not in repr(mgr)
    assert "secret_tok_123" not in repr(mgr)

    err = RuntimeError(f"auth failed: {url_with_token} password={SAMPLE_SECRET}")
    cleaned = sanitize_db_error(err, url_with_token)
    assert SAMPLE_SECRET not in cleaned
    assert "secret_tok_123" not in cleaned


# ==============================================================================
# 4. FastAPI Lifespan & Dependency Integration
# ==============================================================================


@pytest.mark.asyncio
async def test_lifespan_initializes_and_closes_postgres_pool_without_sqlite_fallback(
    tmp_path: Path,
) -> None:
    """Verify lifespan opens PostgreSQL pool once, closes on shutdown, and rejects get_db."""
    recorder = _PoolFactoryRecorder()
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
        database_url=SAMPLE_PG_URL,
        auth_database_url=SAMPLE_AUTH_URL,
    )
    app = create_app(settings)

    # Pre-inject managers using the fake pool factory so no real network call occurs
    pg_mgr = create_database_provider(settings, pool_factory=recorder)
    app.state.db_provider = pg_mgr
    auth_mgr = create_auth_database_provider(settings, pool_factory=recorder)
    app.state.auth_db_provider = auth_mgr

    @app.get("/_test_provider")
    async def check_provider(
        provider: Annotated[DatabaseProvider, Depends(get_db_provider)],
    ) -> dict[str, str]:
        return {"backend": provider.backend.value}

    @app.get("/_test_sqlite_dep")
    async def check_sqlite_dep(
        db: Annotated[DatabaseManager, Depends(get_db)],
    ) -> dict[str, str]:
        return {"backend": db.backend.value}

    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        assert len(recorder.pools) == 2
        assert all(p.is_open for p in recorder.pools)

        r1 = await ac.get("/_test_provider")
        assert r1.status_code == 200
        assert r1.json() == {"backend": "postgresql"}

        # Existing SQLite-only routes must fail closed (503) rather than falling back to SQLite
        r2 = await ac.get("/_test_sqlite_dep")
        assert r2.status_code == 503
        assert not (tmp_path / "data" / "veltrix.db").exists()

    # Shutdown must cleanly close both pools and release PID lockfile
    assert all(p.closed_count == 1 for p in recorder.pools)
    assert app.state.db_provider is None
    assert app.state.auth_db_provider is None
    assert not settings.pid_file.exists()


@pytest.mark.asyncio
async def test_lifespan_postgres_startup_failure_does_not_fallback_and_releases_pid(
    tmp_path: Path,
) -> None:
    """Verify failed PostgreSQL startup fails closed, cleans PID lock, and avoids SQLite."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
        database_url=SAMPLE_PG_URL,
        auth_database_url=SAMPLE_AUTH_URL,
    )
    app = create_app(settings)
    recorder = _PoolFactoryRecorder(fail_on_open=psycopg.OperationalError("connection refused"))

    with (
        patch(
            "veltrix_daemon.storage.db.ConnectionPool",
            side_effect=recorder,
        ),
        pytest.raises(DatabaseConnectionError),
    ):
        async with lifespan(app):
            pass

    assert not settings.pid_file.exists()
    assert not (tmp_path / "data" / "veltrix.db").exists()
    assert app.state.is_ready is False
    assert app.state.is_alive is False


@pytest.mark.asyncio
async def test_lifespan_sqlite_get_db_returns_singleton_instance(tmp_path: Path) -> None:
    """Verify SQLite DatabaseManager is initialized as app-scoped singleton across requests."""
    settings = Settings(
        env="test",
        data_dir=tmp_path / "data",
        pid_file=tmp_path / "daemon.pid",
    )
    app = create_app(settings)
    seen_ids: list[int] = []

    @app.get("/_test_sqlite_id")
    async def check_sqlite_id(db: Annotated[DatabaseManager, Depends(get_db)]) -> dict[str, int]:
        seen_ids.append(id(db))
        return {"id": id(db)}

    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        r1 = await ac.get("/_test_sqlite_id")
        r2 = await ac.get("/_test_sqlite_id")
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert seen_ids[0] == seen_ids[1]
