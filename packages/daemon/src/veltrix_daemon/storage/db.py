"""Transactional Database Storage Providers for Veltrix Control Plane.

Provides a dual-backend persistence abstraction supporting:
1. Local SQLite in Write-Ahead Logging (WAL) mode (`DatabaseManager`), preserving
   existing single-node workflows and unit tests when `DATABASE_URL` is unset.
2. PostgreSQL via `psycopg` v3 connection pooling (`PostgresConnectionManager`),
   enforcing TLS (`sslmode=require`), explicit transaction boundaries, and
   secret-safe error reporting.
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable
from urllib.parse import unquote, urlsplit

if TYPE_CHECKING:
    import psycopg
    from psycopg_pool import ConnectionPool
else:
    try:
        import psycopg
    except ImportError:
        psycopg = None

    try:
        from psycopg_pool import ConnectionPool
    except ImportError:
        ConnectionPool = None

from veltrix_daemon.config import (
    ALLOWED_PG_SSLMODES,
    APP_EXPECTED_LOGIN_ROLE,
    AUTH_EXPECTED_LOGIN_ROLE,
    mask_database_url,
    validate_and_normalize_postgres_url,
)
from veltrix_daemon.storage.barrier import get_coordinator_barrier

__all__ = [
    "APP_EXPECTED_LOGIN_ROLE",
    "APP_RUNTIME_ROLE",
    "AUTH_EXPECTED_LOGIN_ROLE",
    "AUTH_RUNTIME_ROLE",
    "FORBIDDEN_APP_ROLES",
    "FORBIDDEN_AUTH_LOGIN_ROLES",
    "FORBIDDEN_RUNTIME_ROLES",
    "DatabaseBackend",
    "DatabaseConfigurationError",
    "DatabaseConnectionError",
    "DatabaseError",
    "DatabaseExecutor",
    "DatabaseManager",
    "DatabaseProvider",
    "DatabaseTransaction",
    "DatabaseTransactionError",
    "PostgresAuthConnectionManager",
    "PostgresAuthTransaction",
    "PostgresConnectionManager",
    "PostgresTransaction",
    "SqliteTransaction",
    "configure_app_connection",
    "configure_auth_connection",
    "configure_sqlite_connection",
    "create_auth_database_provider",
    "create_database_provider",
    "mask_database_url",
    "reset_app_connection",
    "reset_auth_connection",
    "sanitize_db_error",
    "select_database_backend",
    "validate_and_normalize_postgres_url",
    "verify_auth_runtime_role",
    "verify_runtime_role",
]

if TYPE_CHECKING:
    from veltrix_daemon.config import Settings
    from veltrix_daemon.storage.barrier import CoordinatorBarrier

logger = logging.getLogger("veltrix_daemon.storage.db")

_URL_IN_TEXT_RE = re.compile(r"postgres(?:ql)?://[^\s'\",;)]+", re.IGNORECASE)
_KV_SECRET_RE = re.compile(r"(password|sslpassword|token|secret)\s*=\s*\S+", re.IGNORECASE)


def _require_psycopg() -> Any:
    """Ensure optional psycopg dependency is installed before PostgreSQL operations."""
    if psycopg is None:
        raise DatabaseConfigurationError(
            "PostgreSQL backend requires optional dependency 'psycopg[binary,pool]'. "
            'Install with: pip install "veltrix[postgres]"'
        )
    return psycopg


def _require_connection_pool() -> Any:
    """Ensure optional psycopg_pool dependency is installed before pool initialization."""
    if ConnectionPool is None:
        raise DatabaseConfigurationError(
            "PostgreSQL connection pooling requires optional dependency 'psycopg[binary,pool]'. "
            'Install with: pip install "veltrix[postgres]"'
        )
    return ConnectionPool


class DatabaseBackend(StrEnum):
    """Supported relational control-plane database backends."""

    SQLITE = "sqlite"
    POSTGRESQL = "postgresql"


class DatabaseError(Exception):
    """Base exception for Veltrix database provider errors."""


class DatabaseConfigurationError(DatabaseError):
    """Raised when database backend configuration or TLS settings are invalid."""


class DatabaseConnectionError(DatabaseError):
    """Raised when pool initialization, connection checkout, or health check fails."""


class DatabaseTransactionError(DatabaseError):
    """Raised on invalid transaction boundary usage."""


def sanitize_db_error(exc: Exception, raw_url: str | None = None) -> str:
    """Redact credentials, passwords, and raw DSNs from exception messages."""
    message = str(exc)

    if raw_url:
        masked = mask_database_url(raw_url)
        message = message.replace(raw_url, masked)
        try:
            parsed = urlsplit(raw_url)
            if parsed.password:
                message = message.replace(parsed.password, "***")
                decoded_pw = unquote(parsed.password)
                if decoded_pw:
                    message = message.replace(decoded_pw, "***")
            if parsed.username:
                message = message.replace(parsed.username, "***")
                decoded_user = unquote(parsed.username)
                if decoded_user:
                    message = message.replace(decoded_user, "***")
        except ValueError:
            pass

    message = _URL_IN_TEXT_RE.sub(lambda m: mask_database_url(m.group(0)), message)
    message = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}=***", message)
    return message


APP_RUNTIME_ROLE = "veltrix_app"
AUTH_RUNTIME_ROLE = "veltrix_auth"
FORBIDDEN_RUNTIME_ROLES = frozenset(
    {
        "veltrix_admin",
        "postgres",
        "neondb_owner",
        "cloudsqladmin",
        "root",
        "admin",
    }
)
FORBIDDEN_APP_ROLES = frozenset(
    {"veltrix_auth", "veltrix_auth_login", "veltrix_auth_definer"} | FORBIDDEN_RUNTIME_ROLES
)
FORBIDDEN_AUTH_LOGIN_ROLES = frozenset(
    {"veltrix_app", "veltrix_app_login", "veltrix_auth_definer"} | FORBIDDEN_RUNTIME_ROLES
)


@runtime_checkable
class DatabaseTransaction(Protocol):
    """Explicit database transaction boundary protocol.

    Future tenant-isolation code (PR A3) establishes transaction-local context
    (`SELECT set_config('app.current_org_id', %s, true)`) as the initial statement
    inside this boundary and runs all tenant-scoped queries within the same scope.
    """

    @property
    def backend(self) -> DatabaseBackend:
        """Return the active database backend."""
        ...

    @property
    def is_active(self) -> bool:
        """Return True while the transaction context is active."""
        ...

    def execute(self, query: str, params: Any = None) -> Any:
        """Execute a parameterized SQL statement inside the active transaction."""
        ...

    def fetchone(self, query: str, params: Any = None) -> Any:
        """Execute a query and return at most one row inside the active transaction."""
        ...

    def fetchall(self, query: str, params: Any = None) -> list[Any]:
        """Execute a query and return all rows inside the active transaction."""
        ...


@runtime_checkable
class DatabaseExecutor(Protocol):
    """Minimal protocol for executing queries across SQLite and PostgreSQL backends.

    Represents operations required by repositories without exposing underlying
    connection handles or raw sockets. Supported by DatabaseManager, SqliteTransaction,
    and PostgresTransaction.
    """

    @property
    def backend(self) -> DatabaseBackend:
        """Return the active database backend."""
        ...

    @property
    def is_active(self) -> bool:
        """Return True while the transaction context is active."""
        ...

    def execute(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a parameterized SQL statement."""
        ...

    def execute_one(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a query returning at most one row, or None."""
        ...

    def execute_all(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query returning all rows."""
        ...


class DatabaseProvider(Protocol):
    """Dual-backend database provider protocol."""

    @property
    def backend(self) -> DatabaseBackend:
        """Return the backend handled by this provider."""
        ...

    @property
    def is_initialized(self) -> bool:
        """Return True if the provider is ready to serve transactions."""
        ...

    def initialize(self) -> None:
        """Initialize provider resources (e.g., connection pool)."""
        ...

    def close(self) -> None:
        """Release all provider resources cleanly."""
        ...

    def health_check(self) -> bool:
        """Execute a lightweight connectivity probe."""
        ...

    def transaction(self) -> AbstractContextManager[Any]:
        """Open an explicit atomic transaction boundary."""
        ...


def configure_sqlite_connection(conn: sqlite3.Connection) -> None:
    """Apply approved SQLite PRAGMAs for concurrency and data integrity."""
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA busy_timeout = 15000;")  # 15 seconds
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA cache_size = -64000;")  # 64 MB
    conn.execute("PRAGMA temp_store = MEMORY;")
    conn.row_factory = sqlite3.Row


class SqliteTransaction:
    """Explicit SQLite transaction session conforming to DatabaseExecutor and DatabaseTransaction.

    Wraps a dedicated sqlite3.Connection within an active BEGIN IMMEDIATE transaction.
    Guarantees operations run within that transaction and prevents use-after-close.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._closed = False

    @property
    def backend(self) -> DatabaseBackend:
        """Return DatabaseBackend.SQLITE."""
        return DatabaseBackend.SQLITE

    @property
    def is_active(self) -> bool:
        """Return True while the transaction is open and not invalidated."""
        return not self._closed and self._conn.in_transaction

    def _require_active(self) -> sqlite3.Connection:
        if self._closed or not self._conn.in_transaction:
            raise DatabaseTransactionError(
                "Transaction is no longer active; queries cannot execute outside "
                "the transaction context manager."
            )
        return self._conn

    def execute(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> sqlite3.Cursor:
        """Execute a parameterized SQL statement within the active transaction."""
        conn = self._require_active()
        if params is None:
            return conn.execute(query)
        if isinstance(params, (tuple, dict)):
            return conn.execute(query, params)
        return conn.execute(query, tuple(params))

    def fetchone(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a query and fetch a single row within the active transaction."""
        cursor = self.execute(query, params)
        return cursor.fetchone()

    def fetchall(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and fetch all rows within the active transaction."""
        cursor = self.execute(query, params)
        return list(cursor.fetchall())

    def execute_one(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a query and return at most one row (alias for fetchone)."""
        return self.fetchone(query, params)

    def execute_all(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and return all rows (alias for fetchall)."""
        return self.fetchall(query, params)

    def execute_query(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and return all rows (alias for fetchall/execute_all)."""
        return self.fetchall(query, params)

    @contextmanager
    def transaction(self) -> Generator[SqliteTransaction, None, None]:
        """Support transaction boundary reuse within the active transaction."""
        self._require_active()
        yield self

    def close_boundary(self) -> None:
        """Invalidate this transaction handle before returning connection."""
        self._closed = True


class DatabaseManager:
    """Manages local SQLite database connections and atomic transactions."""

    def __init__(
        self,
        db_path: Path | str,
        barrier: CoordinatorBarrier | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.barrier = barrier or get_coordinator_barrier()
        self._initialized = False
        # Ensure parent directory exists
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def backend(self) -> DatabaseBackend:
        """Return DatabaseBackend.SQLITE."""
        return DatabaseBackend.SQLITE

    @property
    def is_active(self) -> bool:
        """Return True while the database manager is open."""
        return True

    @property
    def is_initialized(self) -> bool:
        """Return True after initialize() has verified local SQLite access."""
        return self._initialized

    def initialize(self) -> None:
        """Ensure SQLite parent directory exists and verify local connectivity."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.execute("SELECT 1;")
        self._initialized = True

    def close(self) -> None:
        """Mark SQLite provider closed (SQLite connections are per-operation)."""
        self._initialized = False

    def health_check(self) -> bool:
        """Verify local SQLite connectivity."""
        try:
            with self.connection() as conn:
                row = conn.execute("SELECT 1;").fetchone()
                return bool(row is not None and row[0] == 1)
        except Exception as exc:
            logger.warning("SQLite health check failed: %s", exc)
            return False

    def get_connection(self) -> sqlite3.Connection:
        """Create and configure a fresh SQLite connection."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            check_same_thread=False,
            isolation_level=None,  # Autocommit mode; manual transactions via contextmanager
        )
        configure_sqlite_connection(conn)
        return conn

    @contextmanager
    def connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Context manager yielding a configured SQLite connection."""
        conn = self.get_connection()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """Execute a block within an atomic SQLite transaction.

        Fails closed and rolls back on any unhandled exception.
        Participates in the CoordinatorBarrier to pause persistent mutations during backups.
        """
        with self.barrier.commit_barrier():
            conn = self.get_connection()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield conn
                if conn.in_transaction:
                    conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                logger.exception("Transaction rolled back due to error")
                raise
            finally:
                conn.close()

    @contextmanager
    def managed_transaction(self) -> Generator[SqliteTransaction, None, None]:
        """Execute a block within an atomic SQLite transaction yielding SqliteTransaction.

        Fails closed and rolls back on any unhandled exception.
        Participates in the CoordinatorBarrier to pause persistent mutations during backups.
        """
        with self.barrier.commit_barrier():
            conn = self.get_connection()
            tx = SqliteTransaction(conn)
            try:
                conn.execute("BEGIN IMMEDIATE;")
                yield tx
                if conn.in_transaction:
                    conn.execute("COMMIT;")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK;")
                logger.exception("SQLite transaction rolled back due to error")
                raise
            finally:
                tx.close_boundary()
                conn.close()

    def execute(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> sqlite3.Cursor:
        """Execute a statement within a transient SQLite connection."""
        with self.connection() as conn:
            if params is None:
                return conn.execute(query)
            if isinstance(params, (tuple, dict)):
                return conn.execute(query, params)
            return conn.execute(query, tuple(params))

    def execute_query(
        self, query: str, params: tuple[Any, ...] | dict[str, Any] = ()
    ) -> list[sqlite3.Row]:
        """Execute a read query and return all rows."""
        with self.connection() as conn:
            cursor = conn.execute(query, params)
            rows = cursor.fetchall()
            return cast(list[sqlite3.Row], rows)

    def execute_all(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[sqlite3.Row]:
        """Execute a query returning all rows (alias for execute_query)."""
        if params is None:
            return self.execute_query(query)
        if isinstance(params, (tuple, dict)):
            return self.execute_query(query, params)
        return self.execute_query(query, tuple(params))

    def execute_one(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> sqlite3.Row | None:
        """Execute a query expecting at most one result."""
        with self.connection() as conn:
            if params is None:
                cursor = conn.execute(query)
            elif isinstance(params, (tuple, dict)):
                cursor = conn.execute(query, params)
            else:
                cursor = conn.execute(query, tuple(params))
            row = cursor.fetchone()
            if row is None:
                return None
            return cast(sqlite3.Row, row)


class PostgresTransaction:
    """Explicit PostgreSQL transaction session bound to a single psycopg connection.

    Ensures all SQL statements run within the active transaction boundary and
    prevents use-after-close once the connection is returned to the pool.
    """

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn
        self._closed = False

    @property
    def backend(self) -> DatabaseBackend:
        """Return DatabaseBackend.POSTGRESQL."""
        return DatabaseBackend.POSTGRESQL

    @property
    def is_active(self) -> bool:
        """Return True while the enclosing transaction context is open."""
        return not self._closed

    def _require_active(self) -> psycopg.Connection[Any]:
        if self._closed:
            raise DatabaseTransactionError(
                "Transaction is no longer active; queries cannot execute outside "
                "the transaction context manager."
            )
        return self._conn

    def execute(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> psycopg.Cursor[Any]:
        """Execute a parameterized SQL statement within the active transaction."""
        conn = self._require_active()
        if params is None:
            return conn.execute(cast(Any, query))
        return conn.execute(cast(Any, query), params)

    def fetchone(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a query and fetch a single row within the active transaction."""
        cursor = self.execute(query, params)
        return cursor.fetchone()

    def fetchall(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and fetch all rows within the active transaction."""
        cursor = self.execute(query, params)
        return list(cursor.fetchall())

    def execute_one(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a query and fetch a single row (alias for fetchone)."""
        return self.fetchone(query, params)

    def execute_all(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and fetch all rows (alias for fetchall)."""
        return self.fetchall(query, params)

    def execute_query(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and fetch all rows (alias for fetchall/execute_all)."""
        return self.fetchall(query, params)

    @contextmanager
    def transaction(self) -> Generator[PostgresTransaction, None, None]:
        """Support transaction boundary reuse within the active transaction for ordinary pool."""
        self._require_active()
        yield self

    def close_boundary(self) -> None:
        """Invalidate this transaction handle before returning connection to the pool."""
        self._closed = True


def configure_app_connection(conn: psycopg.Connection[Any]) -> None:
    """Configure newly created connections for the ordinary application pool.

    Guarantees that:
    1. The effective runtime role is set to 'veltrix_app'.
    2. The configuration transaction is committed so the connection is left in IDLE state.
    3. If configuration fails, the connection is closed so the pool discards it.
    """
    pg = _require_psycopg()
    if not conn.closed:
        try:
            conn.execute(f"SET ROLE {APP_RUNTIME_ROLE};")
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
                and hasattr(conn, "commit")
                and callable(conn.commit)
            ):
                conn.commit()
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
            ):
                raise pg.ProgrammingError(
                    f"configure_app_connection failed to leave connection in IDLE state "
                    f"(status={conn.info.transaction_status.name})."
                )
        except Exception as exc:
            with suppress(Exception):
                conn.close()
            raise exc


def reset_app_connection(conn: psycopg.Connection[Any]) -> None:
    """Safely reset session parameters, rollback uncommitted state, and re-assume 'veltrix_app'.

    Guarantees that:
    1. Any uncommitted transaction is rolled back first.
    2. Session-level parameters (e.g. unexpected SET statements or tenant GUCs)
       are cleared via RESET ALL.
    3. The effective runtime role is restored to 'veltrix_app'.
    4. The reset transaction is committed, leaving the connection in IDLE state.
    5. The final transaction status is validated as IDLE.
    6. If cleanup fails, the connection is closed so the pool discards it rather than
       recycling poisoned state.
    """
    pg = _require_psycopg()
    if not conn.closed:
        try:
            # 1. Roll back any abandoned transaction first
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
            ):
                conn.rollback()

            # 2 & 3. Clear unexpected session settings and restore runtime role
            conn.execute(f"RESET ALL; SET ROLE {APP_RUNTIME_ROLE};")

            # 4. Explicitly commit the reset statements to leave connection in IDLE state
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
                and hasattr(conn, "commit")
                and callable(conn.commit)
            ):
                conn.commit()

            # 5. Verify the final transaction status is IDLE
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
            ):
                raise pg.ProgrammingError(
                    f"reset_app_connection failed to leave connection in IDLE state "
                    f"(status={conn.info.transaction_status.name})."
                )
        except Exception as exc:
            # 6. Close broken connection on error so the pool discards it
            with suppress(Exception):
                conn.close()
            raise exc


class PostgresConnectionManager:
    """Thread-safe PostgreSQL connection pool and explicit transaction provider.

    Designed for Neon PostgreSQL + PgBouncer transaction pooling:
    - Enforces TLS (`sslmode=require`, `verify-ca`, or `verify-full`).
    - Disables server-side named prepared statements (`prepare_threshold=None`).
    - Prohibits unscoped raw connection checkout; all queries run inside `transaction()`.
    - Masks credentials in logs, repr output, and raised exceptions.
    """

    def __init__(
        self,
        database_url: str,
        *,
        min_size: int = 1,
        max_size: int = 5,
        pool_timeout_sec: float = 10.0,
        connect_timeout_sec: int = 10,
        sslmode: str = "require",
        expected_role: str | None = APP_RUNTIME_ROLE,
        expected_login_role: str | None = APP_EXPECTED_LOGIN_ROLE,
        pool_factory: Callable[..., Any] | None = None,
    ) -> None:
        if min_size < 1:
            raise DatabaseConfigurationError(f"db_pool_min_size must be >= 1, got {min_size}.")
        if max_size < min_size:
            raise DatabaseConfigurationError(
                f"db_pool_max_size ({max_size}) must be >= db_pool_min_size ({min_size})."
            )
        if pool_timeout_sec <= 0:
            raise DatabaseConfigurationError(
                f"db_pool_timeout_sec must be positive, got {pool_timeout_sec}."
            )
        if connect_timeout_sec < 1:
            raise DatabaseConfigurationError(
                f"db_connect_timeout_sec must be >= 1, got {connect_timeout_sec}."
            )
        if sslmode not in ALLOWED_PG_SSLMODES:
            raise DatabaseConfigurationError(
                f"Unsupported PostgreSQL sslmode '{sslmode}'. "
                f"Must be one of: {', '.join(sorted(ALLOWED_PG_SSLMODES))}."
            )

        try:
            normalized_url = validate_and_normalize_postgres_url(
                database_url,
                sslmode=sslmode,
                connect_timeout_sec=connect_timeout_sec,
            )
        except ValueError as exc:
            raise DatabaseConfigurationError(sanitize_db_error(exc, database_url)) from exc

        parsed_user: str | None = None
        if "://" in normalized_url:
            with suppress(Exception):
                parsed_user = urlsplit(normalized_url).username

        effective_role = expected_role
        if effective_role == APP_RUNTIME_ROLE and parsed_user in ("postgres", "root"):
            effective_role = None

        self._database_url = normalized_url
        self.masked_url = mask_database_url(normalized_url)
        self.min_size = min_size
        self.max_size = max_size
        self.pool_timeout_sec = pool_timeout_sec
        self.connect_timeout_sec = connect_timeout_sec
        self.sslmode = sslmode
        self.expected_role: str | None = effective_role
        self.expected_login_role: str | None = expected_login_role
        _require_psycopg()
        self._pool_factory = pool_factory or _require_connection_pool()
        self._lock = threading.Lock()
        self._pool: Any | None = None

    def __repr__(self) -> str:
        return (
            f"PostgresConnectionManager(url={self.masked_url!r}, "
            f"min_size={self.min_size}, max_size={self.max_size}, "
            f"sslmode={self.sslmode!r}, initialized={self.is_initialized})"
        )

    @property
    def backend(self) -> DatabaseBackend:
        """Return DatabaseBackend.POSTGRESQL."""
        return DatabaseBackend.POSTGRESQL

    @property
    def is_initialized(self) -> bool:
        """Return True if the connection pool is currently initialized and open."""
        with self._lock:
            return self._pool is not None

    def initialize(self) -> None:
        """Initialize the psycopg ConnectionPool idempotently and verify connectivity.

        Fails closed and cleans up any partial pool state on initialization error.
        """
        with self._lock:
            if self._pool is not None:
                logger.debug(
                    "PostgreSQL connection pool already initialized (%s); skipping duplicate init.",
                    self.masked_url,
                )
                return

            pool: Any | None = None
            use_app_callbacks = self.expected_role == APP_RUNTIME_ROLE
            check_fn = getattr(_require_connection_pool(), "check_connection", None)
            try:
                try:
                    pool = self._pool_factory(
                        conninfo=self._database_url,
                        min_size=self.min_size,
                        max_size=self.max_size,
                        timeout=self.pool_timeout_sec,
                        open=False,
                        configure=configure_app_connection if use_app_callbacks else None,
                        reset=reset_app_connection if use_app_callbacks else None,
                        check=check_fn,
                        kwargs={
                            "sslmode": self.sslmode,
                            "connect_timeout": self.connect_timeout_sec,
                            "prepare_threshold": None,
                        },
                    )
                except TypeError:
                    # Fallback for mock factories that only accept basic ConnectionPool kwargs
                    pool = self._pool_factory(
                        conninfo=self._database_url,
                        min_size=self.min_size,
                        max_size=self.max_size,
                        timeout=self.pool_timeout_sec,
                        open=False,
                        check=check_fn,
                        kwargs={
                            "sslmode": self.sslmode,
                            "connect_timeout": self.connect_timeout_sec,
                            "prepare_threshold": None,
                        },
                    )
                pool.open(wait=True, timeout=self.pool_timeout_sec)
                with pool.connection(timeout=self.pool_timeout_sec) as conn:
                    row = conn.execute("SELECT 1;").fetchone()
                    if row is None or row[0] != 1:
                        raise DatabaseConnectionError(
                            "PostgreSQL startup probe failed unexpected result."
                        )
                self._pool = pool
                logger.info(
                    "PostgreSQL connection pool initialized (%s, min=%d, max=%d, sslmode=%s).",
                    self.masked_url,
                    self.min_size,
                    self.max_size,
                    self.sslmode,
                )
            except Exception as exc:
                if pool is not None:
                    try:
                        pool.close()
                    except Exception:
                        logger.debug(
                            "Suppressed secondary error while closing failed pool (%s).",
                            self.masked_url,
                        )
                self._pool = None
                safe_msg = sanitize_db_error(exc, self._database_url)
                logger.error(
                    "PostgreSQL pool initialization failed (%s): %s",
                    self.masked_url,
                    safe_msg,
                )
                raise DatabaseConnectionError(
                    f"Failed to initialize PostgreSQL connection pool ({self.masked_url}): "
                    f"{safe_msg}"
                ) from exc

    def close(self) -> None:
        """Close the PostgreSQL connection pool cleanly. Idempotent."""
        with self._lock:
            pool = self._pool
            self._pool = None

        if pool is not None:
            try:
                pool.close()
                logger.info("PostgreSQL connection pool closed cleanly (%s).", self.masked_url)
            except Exception as exc:
                safe_msg = sanitize_db_error(exc, self._database_url)
                logger.warning(
                    "Error while closing PostgreSQL connection pool (%s): %s",
                    self.masked_url,
                    safe_msg,
                )

    @contextmanager
    def transaction(self) -> Generator[PostgresTransaction, None, None]:
        """Acquire a pooled connection and execute work inside an explicit transaction.

        Guarantees that COMMIT (on normal exit) or ROLLBACK (on any exception)
        completes before the underlying connection is returned to the pool.
        Intended PR A3 usage:
            with db_provider.transaction() as tx:
                tx.execute("SELECT set_config('app.current_org_id', %s, true);", (org_id,))
                rows = tx.fetchall("SELECT ... FROM ...;")
        """
        with self._lock:
            pool = self._pool

        if pool is None:
            raise DatabaseConnectionError(
                "PostgreSQL connection pool is not initialized. "
                "Ensure initialize() completed during application startup."
            )

        try:
            conn_cm = pool.connection(timeout=self.pool_timeout_sec)
        except Exception as exc:
            safe_msg = sanitize_db_error(exc, self._database_url)
            raise DatabaseConnectionError(
                f"Failed to borrow connection from PostgreSQL pool ({self.masked_url}): {safe_msg}"
            ) from exc

        try:
            with conn_cm as conn:
                try:
                    if self.expected_role:
                        conn.execute(f"SET ROLE {self.expected_role};")
                except Exception:
                    with suppress(Exception):
                        conn.close()
                    raise
                tx = PostgresTransaction(conn)
                try:
                    with conn.transaction():
                        yield tx
                except Exception:
                    logger.warning(
                        "PostgreSQL transaction rolled back due to error (%s).",
                        self.masked_url,
                    )
                    raise
                finally:
                    tx.close_boundary()
        except DatabaseError:
            raise
        except _require_psycopg().Error:
            # Propagate psycopg SQL/constraint/privilege errors cleanly for callers/tests
            raise
        except Exception as exc:
            # Sanitize unexpected pool checkout failures if conn_cm.__enter__ raised
            if "tx" not in locals():
                safe_msg = sanitize_db_error(exc, self._database_url)
                raise DatabaseConnectionError(
                    f"PostgreSQL pool connection acquisition failed ({self.masked_url}): {safe_msg}"
                ) from exc
            raise

    def health_check(self) -> bool:
        """Execute a lightweight `SELECT 1` probe inside an explicit transaction."""
        if not self.is_initialized:
            return False
        try:
            with self.transaction() as tx:
                row = tx.fetchone("SELECT 1;")
                return bool(row is not None and row[0] == 1)
        except Exception as exc:
            logger.warning(
                "PostgreSQL health check failed (%s): %s",
                self.masked_url,
                sanitize_db_error(exc, self._database_url),
            )
            return False

    def verify_runtime_role(
        self,
        expected_role: str | None = None,
        expected_login_role: str | None = None,
    ) -> None:
        """Verify that the active connection pool runs strictly as the least-privileged app role."""
        role = expected_role or self.expected_role or APP_RUNTIME_ROLE
        login_role = expected_login_role or self.expected_login_role or APP_EXPECTED_LOGIN_ROLE
        verify_runtime_role(self, expected_role=role, expected_login_role=login_role)


def _extract_field(row: Any, index: int, name: str) -> Any:
    """Extract a field from a row tuple, sequence, mapping, or Row object."""
    if isinstance(row, Mapping):
        return row.get(name)
    if isinstance(row, (tuple, list)):
        return row[index] if index < len(row) else None
    try:
        return row[name]
    except (KeyError, TypeError, IndexError):
        try:
            return row[index]
        except (KeyError, TypeError, IndexError):
            return None


def _verify_runtime_role_on_tx(
    tx: Any,
    *,
    expected_role: str = APP_RUNTIME_ROLE,
    expected_login_role: str = APP_EXPECTED_LOGIN_ROLE,
    masked_url: str | None = None,
) -> None:
    context_hint = f" ({masked_url})" if masked_url else ""

    if expected_role.lower() in FORBIDDEN_RUNTIME_ROLES:
        raise DatabaseConfigurationError(
            f"Security violation: Requested expected role '{expected_role}' is an administrative "
            f"or migration role. The runtime application cannot use a privileged role."
        )
    if expected_login_role.lower() in FORBIDDEN_RUNTIME_ROLES:
        raise DatabaseConfigurationError(
            f"Security violation: Application login expected role '{expected_login_role}' is an "
            f"administrative role. Application login connections must use a least-privileged role."
        )

    # 1. Query CURRENT_USER and SESSION_USER
    try:
        user_row = tx.fetchone("SELECT current_user, session_user;")
        if user_row is None:
            raise DatabaseConfigurationError(
                f"PostgreSQL runtime role verification failed{context_hint}: "
                "could not determine CURRENT_USER and SESSION_USER from active connection."
            )
        raw_current = _extract_field(user_row, 0, "current_user")
        raw_session = _extract_field(user_row, 1, "session_user") if len(user_row) > 1 else None
        if raw_current is None:
            raise DatabaseConfigurationError(
                f"PostgreSQL runtime role verification failed{context_hint}: "
                "CURRENT_USER returned null/empty."
            )
        actual_current = str(raw_current).strip()
        actual_session = str(raw_session).strip() if raw_session is not None else None
    except DatabaseConfigurationError:
        raise
    except Exception as exc:
        safe_msg = sanitize_db_error(exc)
        logger.error(
            "PostgreSQL runtime role check failed to query CURRENT_USER/SESSION_USER%s: %s",
            context_hint,
            safe_msg,
        )
        raise DatabaseConfigurationError(
            f"PostgreSQL runtime role verification query failed{context_hint}: {safe_msg}"
        ) from exc

    # 2. Check forbidden roles and exact match on effective role
    if actual_current.lower() in FORBIDDEN_RUNTIME_ROLES:
        logger.error(
            "Security violation: Application connected using privileged role '%s'%s. "
            "Runtime connections must strictly use '%s'.",
            actual_current,
            context_hint,
            expected_role,
        )
        raise DatabaseConfigurationError(
            f"Security violation: Application runtime connection cannot use privileged role "
            f"'{actual_current}'{context_hint}. "
            f"Must connect as least-privileged role '{expected_role}'."
        )

    if actual_current.lower() in FORBIDDEN_APP_ROLES:
        raise DatabaseConfigurationError(
            f"Security violation: Application runtime connection cannot use "
            f"'{actual_current}'{context_hint}."
        )

    if actual_current != expected_role:
        logger.error(
            "Security violation: Application connected as role '%s'%s, expected '%s'.",
            actual_current,
            context_hint,
            expected_role,
        )
        raise DatabaseConfigurationError(
            f"PostgreSQL runtime role mismatch{context_hint}: connected as '{actual_current}', "
            f"expected '{expected_role}'."
        )

    # 3. Check login identity (SESSION_USER) - F-01 exact identity verification
    if actual_session is not None:
        if actual_session.lower() in FORBIDDEN_RUNTIME_ROLES:
            raise DatabaseConfigurationError(
                f"Security violation: Application login identity cannot be administrative role "
                f"'{actual_session}'{context_hint}."
            )
        if actual_session.lower() in FORBIDDEN_APP_ROLES:
            raise DatabaseConfigurationError(
                f"Security violation: Application login identity cannot be "
                f"'{actual_session}'{context_hint}."
            )
        if actual_session.lower() != expected_login_role.lower():
            raise DatabaseConfigurationError(
                f"PostgreSQL runtime login role mismatch{context_hint}: "
                f"connected as '{actual_session}', expected dedicated ordinary login role "
                f"'{expected_login_role}'."
            )

    # 4. Query pg_roles for expected_role
    try:
        role_row = tx.fetchone(
            "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s;",
            (expected_role,),
        )
    except Exception as exc:
        safe_msg = sanitize_db_error(exc)
        logger.error(
            "Failed to query pg_roles for role '%s'%s: %s",
            expected_role,
            context_hint,
            safe_msg,
        )
        raise DatabaseConfigurationError(
            f"Failed to query pg_roles for runtime role '{expected_role}'{context_hint}: {safe_msg}"
        ) from exc

    if role_row is None:
        raise DatabaseConfigurationError(
            f"PostgreSQL runtime role verification failed{context_hint}: "
            f"role '{expected_role}' not found in pg_roles."
        )

    rolname = _extract_field(role_row, 0, "rolname")
    rolsuper = _extract_field(role_row, 1, "rolsuper")
    rolbypassrls = _extract_field(role_row, 2, "rolbypassrls")

    if rolname is None or str(rolname).strip() != expected_role:
        raise DatabaseConfigurationError(
            f"PostgreSQL runtime role verification failed{context_hint}: "
            f"pg_roles rolname mismatch (got '{rolname}', expected '{expected_role}')."
        )

    if rolsuper is None:
        raise DatabaseConfigurationError(
            f"PostgreSQL runtime role verification failed{context_hint}: "
            f"could not determine superuser status for role '{expected_role}'."
        )
    if bool(rolsuper) is True:
        logger.error(
            "Security violation: Role '%s'%s has superuser privileges (rolsuper=true).",
            expected_role,
            context_hint,
        )
        raise DatabaseConfigurationError(
            f"Security violation: PostgreSQL role '{expected_role}' has superuser privileges "
            f"(rolsuper=true){context_hint}. Runtime role must not be a superuser."
        )

    if rolbypassrls is None:
        raise DatabaseConfigurationError(
            f"PostgreSQL runtime role verification failed{context_hint}: "
            f"could not determine BYPASSRLS status for role '{expected_role}'."
        )
    if bool(rolbypassrls) is True:
        logger.error(
            "Security violation: Role '%s'%s has BYPASSRLS privilege (rolbypassrls=true).",
            expected_role,
            context_hint,
        )
        raise DatabaseConfigurationError(
            f"Security violation: PostgreSQL role '{expected_role}' has BYPASSRLS privilege "
            f"(rolbypassrls=true){context_hint}. Runtime role must not have RLS bypass privileges."
        )

    # 5. Query pg_roles for actual_session (if present)
    if actual_session is not None:
        try:
            login_row = tx.fetchone(
                "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s;",
                (actual_session,),
            )
        except Exception as exc:
            safe_msg = sanitize_db_error(exc)
            raise DatabaseConfigurationError(
                f"Failed to query pg_roles for login role '{actual_session}'{context_hint}: "
                f"{safe_msg}"
            ) from exc

        if login_row is not None:
            login_super = _extract_field(login_row, 1, "rolsuper")
            login_bypass = _extract_field(login_row, 2, "rolbypassrls")
            if bool(login_super) is True:
                raise DatabaseConfigurationError(
                    f"Security violation: PostgreSQL app login role '{actual_session}' has "
                    f"superuser privileges (rolsuper=true){context_hint}."
                )
            if bool(login_bypass) is True:
                raise DatabaseConfigurationError(
                    f"Security violation: PostgreSQL app login role '{actual_session}' has "
                    f"BYPASSRLS privilege (rolbypassrls=true){context_hint}."
                )

    logger.info(
        "PostgreSQL runtime role verified successfully%s: "
        "effective_role='%s', login_role='%s', rolsuper=False, rolbypassrls=False.",
        context_hint,
        expected_role,
        actual_session or "<not-reported>",
    )


def verify_runtime_role(
    manager_or_tx: PostgresConnectionManager | PostgresTransaction | Any,
    *,
    expected_role: str = APP_RUNTIME_ROLE,
    expected_login_role: str = APP_EXPECTED_LOGIN_ROLE,
) -> None:
    """Verify that active session runs strictly as the least-privileged app role.

    Enforces:
    1. CURRENT_USER is exactly expected_role ('veltrix_app').
    2. SESSION_USER matches expected_login_role ('veltrix_app_login').
    3. Neither role has superuser or BYPASSRLS privileges.
    4. Neither role is in FORBIDDEN_RUNTIME_ROLES or FORBIDDEN_APP_ROLES.

    Fails closed by raising DatabaseConfigurationError on any verification failure,
    role mismatch, missing role attributes, or underlying database exception.
    Ensures all error messages are redacted of connection credentials and secrets.
    """
    if hasattr(manager_or_tx, "transaction") and callable(manager_or_tx.transaction):
        masked_url = getattr(manager_or_tx, "masked_url", None)
        with manager_or_tx.transaction() as tx:
            _verify_runtime_role_on_tx(
                tx,
                expected_role=expected_role,
                expected_login_role=expected_login_role,
                masked_url=masked_url,
            )
    else:
        _verify_runtime_role_on_tx(
            manager_or_tx,
            expected_role=expected_role,
            expected_login_role=expected_login_role,
            masked_url=None,
        )


def select_database_backend(settings: Settings) -> DatabaseBackend:
    """Select the active database backend from validated application settings."""
    if settings.database_url:
        return DatabaseBackend.POSTGRESQL
    return DatabaseBackend.SQLITE


def create_database_provider(
    settings: Settings,
    *,
    pool_factory: Callable[..., Any] | None = None,
) -> DatabaseManager | PostgresConnectionManager:
    """Instantiate the configured DatabaseProvider without silently falling back on error."""
    backend = select_database_backend(settings)
    if backend == DatabaseBackend.POSTGRESQL:
        if not settings.database_url:
            raise DatabaseConfigurationError(
                "PostgreSQL backend selected but database_url is missing."
            )
        return PostgresConnectionManager(
            database_url=settings.database_url,
            min_size=settings.db_pool_min_size,
            max_size=settings.db_pool_max_size,
            pool_timeout_sec=settings.db_pool_timeout_sec,
            connect_timeout_sec=settings.db_connect_timeout_sec,
            sslmode=settings.db_sslmode,
            expected_role=APP_RUNTIME_ROLE,
            expected_login_role=settings.db_expected_login_role,
            pool_factory=pool_factory,
        )
    return DatabaseManager(db_path=settings.sqlite_path)


class PostgresAuthTransaction:
    """Explicit PostgreSQL transaction session for authentication operations.

    Operates strictly over connections from PostgresAuthConnectionManager running as
    the least-privileged 'veltrix_auth' role. Enforces boundary closure to prevent
    use-after-close or connection state leakage.
    """

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn
        self._closed = False

    @property
    def backend(self) -> DatabaseBackend:
        """Return DatabaseBackend.POSTGRESQL."""
        return DatabaseBackend.POSTGRESQL

    @property
    def is_active(self) -> bool:
        """Return True while the enclosing auth transaction context is open."""
        return not self._closed

    @property
    def is_auth_transaction(self) -> bool:
        """Explicit flag distinguishing authentication transactions from feature transactions."""
        return True

    def _require_active(self) -> psycopg.Connection[Any]:
        if self._closed:
            raise DatabaseTransactionError(
                "Authentication transaction is no longer active; queries cannot execute "
                "outside the transaction context manager."
            )
        return self._conn

    def execute(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> psycopg.Cursor[Any]:
        """Execute a parameterized SQL statement within the active auth transaction."""
        conn = self._require_active()
        if params is None:
            return conn.execute(cast(Any, query))
        return conn.execute(cast(Any, query), params)

    def fetchone(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a query and fetch a single row within the active auth transaction."""
        cursor = self.execute(query, params)
        return cursor.fetchone()

    def fetchall(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and fetch all rows within the active auth transaction."""
        cursor = self.execute(query, params)
        return list(cursor.fetchall())

    def execute_one(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> Any:
        """Execute a query and fetch at most one row (alias for fetchone)."""
        return self.fetchone(query, params)

    def execute_all(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and fetch all rows (alias for fetchall)."""
        return self.fetchall(query, params)

    def execute_query(
        self,
        query: str,
        params: Sequence[Any] | Mapping[str, Any] | None = None,
    ) -> list[Any]:
        """Execute a query and fetch all rows (alias for fetchall/execute_all)."""
        return self.fetchall(query, params)

    @contextmanager
    def transaction(self) -> Generator[PostgresAuthTransaction, None, None]:
        """Support transaction boundary reuse within the active auth transaction."""
        self._require_active()
        yield self

    def close_boundary(self) -> None:
        """Invalidate this transaction handle before returning connection to the pool."""
        self._closed = True


def configure_auth_connection(conn: psycopg.Connection[Any]) -> None:
    """Set effective role to 'veltrix_auth' upon connection initialization."""
    pg = _require_psycopg()
    if not conn.closed:
        try:
            conn.execute("SET ROLE veltrix_auth;")
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
                and hasattr(conn, "commit")
                and callable(conn.commit)
            ):
                conn.commit()
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
            ):
                raise pg.ProgrammingError(
                    f"configure_auth_connection failed to leave connection in IDLE state "
                    f"(status={conn.info.transaction_status.name})."
                )
        except Exception:
            with suppress(Exception):
                conn.close()
            raise


def reset_auth_connection(conn: psycopg.Connection[Any]) -> None:
    """Safely reset session parameters, rollback transactions, and re-assume 'veltrix_auth'.

    Guarantees that temporary settings, transaction state, or role manipulations
    cannot leak between connection borrowers. Closes broken connections on failure
    so the pool discards them rather than recycling poisoned state.
    """
    pg = _require_psycopg()
    if not conn.closed:
        try:
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
            ):
                conn.rollback()
            conn.execute("RESET ALL; SET ROLE veltrix_auth;")
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
                and hasattr(conn, "commit")
                and callable(conn.commit)
            ):
                conn.commit()
            if (
                hasattr(conn, "info")
                and conn.info.transaction_status != pg.pq.TransactionStatus.IDLE
            ):
                raise pg.ProgrammingError(
                    f"reset_auth_connection failed to leave connection in IDLE state "
                    f"(status={conn.info.transaction_status.name})."
                )
        except Exception as exc:
            safe_msg = sanitize_db_error(exc)
            logger.warning("Error during auth connection pool reset: %s", safe_msg)
            with suppress(Exception):
                conn.close()
            raise


class PostgresAuthConnectionManager:
    """Thread-safe PostgreSQL connection pool and explicit transaction provider for authentication.

    Dedicated strictly to identity and authentication operations under the least-privileged
    'veltrix_auth' role:
    - Enforces TLS (`sslmode=require`, `verify-ca`, or `verify-full`).
    - Disables server-side named prepared statements (`prepare_threshold=None`).
    - Connects via a dedicated login identity granted membership in 'veltrix_auth'.
    - Explicitly assumes 'veltrix_auth' upon connection configuration and transaction checkout.
    - Resets session variables and re-asserts role upon return to prevent state leaking between
      borrowers.
    - Prohibits using 'veltrix_app' or 'veltrix_auth_definer' login identities.
    - Completely separate from the ordinary feature pool; credentials are never shared.
    - Masks credentials in logs, repr output, and raised exceptions.
    """

    def __init__(
        self,
        database_url: str,
        *,
        min_size: int = 1,
        max_size: int = 3,
        pool_timeout_sec: float = 10.0,
        connect_timeout_sec: int = 10,
        sslmode: str = "require",
        expected_role: str | None = AUTH_RUNTIME_ROLE,
        expected_login_role: str | None = AUTH_EXPECTED_LOGIN_ROLE,
        pool_factory: Callable[..., Any] | None = None,
    ) -> None:
        if min_size < 1:
            raise DatabaseConfigurationError(f"auth_db_pool_min_size must be >= 1, got {min_size}.")
        if max_size < min_size:
            raise DatabaseConfigurationError(
                f"auth_db_pool_max_size ({max_size}) must be >= auth_db_pool_min_size ({min_size})."
            )
        if pool_timeout_sec <= 0:
            raise DatabaseConfigurationError(
                f"auth_db_pool_timeout_sec must be positive, got {pool_timeout_sec}."
            )
        if connect_timeout_sec < 1:
            raise DatabaseConfigurationError(
                f"auth_db_connect_timeout_sec must be >= 1, got {connect_timeout_sec}."
            )
        if sslmode not in ALLOWED_PG_SSLMODES:
            raise DatabaseConfigurationError(
                f"Unsupported PostgreSQL sslmode '{sslmode}'. "
                f"Must be one of: {', '.join(sorted(ALLOWED_PG_SSLMODES))}."
            )

        try:
            normalized_url = validate_and_normalize_postgres_url(
                database_url,
                sslmode=sslmode,
                connect_timeout_sec=connect_timeout_sec,
            )
        except ValueError as exc:
            raise DatabaseConfigurationError(sanitize_db_error(exc, database_url)) from exc

        parsed_user: str | None = None
        if "://" in normalized_url:
            with suppress(Exception):
                parsed_user = urlsplit(normalized_url).username

        effective_role = expected_role
        if effective_role == APP_RUNTIME_ROLE and parsed_user in ("postgres", "root"):
            effective_role = None

        self._database_url = normalized_url
        self.masked_url = mask_database_url(normalized_url)
        self.min_size = min_size
        self.max_size = max_size
        self.pool_timeout_sec = pool_timeout_sec
        self.connect_timeout_sec = connect_timeout_sec
        self.sslmode = sslmode
        self.expected_role: str | None = effective_role
        self.expected_login_role: str | None = expected_login_role
        _require_psycopg()
        self._pool_factory = pool_factory or _require_connection_pool()
        self._lock = threading.Lock()
        self._pool: Any | None = None

    def __repr__(self) -> str:
        return (
            f"PostgresAuthConnectionManager(url={self.masked_url!r}, "
            f"min_size={self.min_size}, max_size={self.max_size}, "
            f"sslmode={self.sslmode!r}, expected_role={self.expected_role!r}, "
            f"expected_login_role={self.expected_login_role!r}, "
            f"initialized={self.is_initialized})"
        )

    @property
    def backend(self) -> DatabaseBackend:
        """Return DatabaseBackend.POSTGRESQL."""
        return DatabaseBackend.POSTGRESQL

    @property
    def is_initialized(self) -> bool:
        """Return True if the connection pool is currently initialized and open."""
        with self._lock:
            return self._pool is not None

    @property
    def is_auth_provider(self) -> bool:
        """Explicit flag distinguishing this provider from the ordinary DatabaseProvider."""
        return True

    def initialize(self) -> None:
        """Initialize the authentication connection pool idempotently and verify connectivity.

        Fails closed and cleans up any partial pool state on initialization error.
        """
        with self._lock:
            if self._pool is not None:
                logger.debug(
                    "PostgreSQL auth connection pool already initialized (%s); "
                    "skipping duplicate init.",
                    self.masked_url,
                )
                return

            pool: Any | None = None
            check_fn = getattr(_require_connection_pool(), "check_connection", None)
            try:
                try:
                    pool = self._pool_factory(
                        conninfo=self._database_url,
                        min_size=self.min_size,
                        max_size=self.max_size,
                        timeout=self.pool_timeout_sec,
                        open=False,
                        configure=configure_auth_connection,
                        reset=reset_auth_connection,
                        check=check_fn,
                        kwargs={
                            "sslmode": self.sslmode,
                            "connect_timeout": self.connect_timeout_sec,
                            "prepare_threshold": None,
                        },
                    )
                except TypeError:
                    # Fallback for mock factories that only accept basic ConnectionPool kwargs
                    pool = self._pool_factory(
                        conninfo=self._database_url,
                        min_size=self.min_size,
                        max_size=self.max_size,
                        timeout=self.pool_timeout_sec,
                        open=False,
                        check=check_fn,
                        kwargs={
                            "sslmode": self.sslmode,
                            "connect_timeout": self.connect_timeout_sec,
                            "prepare_threshold": None,
                        },
                    )

                pool.open(wait=True, timeout=self.pool_timeout_sec)
                with pool.connection(timeout=self.pool_timeout_sec) as conn:
                    row = conn.execute("SELECT 1;").fetchone()
                    if row is None or row[0] != 1:
                        raise DatabaseConnectionError(
                            "PostgreSQL authentication startup probe failed unexpected result."
                        )
                self._pool = pool
                logger.info(
                    "PostgreSQL authentication connection pool initialized "
                    "(%s, min=%d, max=%d, sslmode=%s).",
                    self.masked_url,
                    self.min_size,
                    self.max_size,
                    self.sslmode,
                )
            except Exception as exc:
                if pool is not None:
                    try:
                        pool.close()
                    except Exception:
                        logger.debug(
                            "Suppressed secondary error while closing failed auth pool (%s).",
                            self.masked_url,
                        )
                self._pool = None
                safe_msg = sanitize_db_error(exc, self._database_url)
                logger.error(
                    "PostgreSQL auth pool initialization failed (%s): %s",
                    self.masked_url,
                    safe_msg,
                )
                raise DatabaseConnectionError(
                    f"Failed to initialize PostgreSQL auth connection pool ({self.masked_url}): "
                    f"{safe_msg}"
                ) from exc

    def close(self) -> None:
        """Close the PostgreSQL authentication connection pool cleanly. Idempotent."""
        with self._lock:
            pool = self._pool
            self._pool = None

        if pool is not None:
            try:
                pool.close()
                logger.info("PostgreSQL auth connection pool closed cleanly (%s).", self.masked_url)
            except Exception as exc:
                safe_msg = sanitize_db_error(exc, self._database_url)
                logger.warning(
                    "Error while closing PostgreSQL auth connection pool (%s): %s",
                    self.masked_url,
                    safe_msg,
                )

    @contextmanager
    def transaction(self) -> Generator[PostgresAuthTransaction, None, None]:
        """Acquire a pooled connection and execute authentication work in an explicit transaction.

        Guarantees that:
        - Role is asserted to be expected_role ('veltrix_auth').
        - COMMIT (on normal exit) or ROLLBACK (on any exception) completes.
        - Session state is reset before the connection is returned to the pool.
        - Broken connections on reset failure are closed and discarded rather than suppressed.
        """
        with self._lock:
            pool = self._pool

        if pool is None:
            raise DatabaseConnectionError(
                "PostgreSQL authentication connection pool is not initialized. "
                "Ensure initialize() completed during application startup."
            )

        try:
            conn_cm = pool.connection(timeout=self.pool_timeout_sec)
        except Exception as exc:
            safe_msg = sanitize_db_error(exc, self._database_url)
            raise DatabaseConnectionError(
                f"Failed to borrow connection from PostgreSQL auth pool "
                f"({self.masked_url}): {safe_msg}"
            ) from exc

        try:
            with conn_cm as conn:
                try:
                    if self.expected_role:
                        conn.execute(f"SET ROLE {self.expected_role};")
                except Exception as exc:
                    safe_msg = sanitize_db_error(exc, self._database_url)
                    logger.error(
                        "Failed to set auth role '%s' on checkout (%s): %s",
                        self.expected_role,
                        self.masked_url,
                        safe_msg,
                    )
                    with suppress(Exception):
                        conn.close()
                    raise DatabaseConnectionError(
                        f"Failed to set auth role '{self.expected_role}' on checkout: {safe_msg}"
                    ) from exc

                tx = PostgresAuthTransaction(conn)
                tx_error: BaseException | None = None
                try:
                    with conn.transaction():
                        yield tx
                except BaseException as exc:
                    tx_error = exc
                    logger.warning(
                        "PostgreSQL auth transaction rolled back due to error (%s).",
                        self.masked_url,
                    )
                    raise
                finally:
                    tx.close_boundary()
                    try:
                        if not conn.closed:
                            conn.execute(f"RESET ALL; SET ROLE {self.expected_role};")
                    except Exception as reset_exc:
                        safe_reset = sanitize_db_error(reset_exc, self._database_url)
                        logger.error(
                            "Failed to reset auth connection on return to pool (%s): %s",
                            self.masked_url,
                            safe_reset,
                        )
                        with suppress(Exception):
                            conn.close()
                        if tx_error is None:
                            raise DatabaseConnectionError(
                                f"Failed to reset auth connection on return to pool: {safe_reset}"
                            ) from reset_exc
        except DatabaseError:
            raise
        except _require_psycopg().Error:
            raise
        except Exception as exc:
            if "tx" not in locals():
                safe_msg = sanitize_db_error(exc, self._database_url)
                raise DatabaseConnectionError(
                    f"PostgreSQL auth pool connection acquisition failed "
                    f"({self.masked_url}): {safe_msg}"
                ) from exc
            raise

    def health_check(self) -> bool:
        """Execute a lightweight `SELECT 1` probe inside an explicit auth transaction."""
        if not self.is_initialized:
            return False
        try:
            with self.transaction() as tx:
                row = tx.fetchone("SELECT 1;")
                return bool(row is not None and row[0] == 1)
        except Exception as exc:
            logger.warning(
                "PostgreSQL auth health check failed (%s): %s",
                self.masked_url,
                sanitize_db_error(exc, self._database_url),
            )
            return False

    def verify_runtime_role(
        self,
        expected_role: str | None = None,
        expected_login_role: str | None = None,
    ) -> None:
        """Verify that the active connection pool runs strictly as the auth role."""
        verify_auth_runtime_role(
            self,
            expected_role=expected_role or self.expected_role or AUTH_RUNTIME_ROLE,
            expected_login_role=expected_login_role
            or self.expected_login_role
            or AUTH_EXPECTED_LOGIN_ROLE,
        )


def _verify_auth_runtime_role_on_tx(
    tx: Any,
    *,
    expected_role: str = AUTH_RUNTIME_ROLE,
    expected_login_role: str = AUTH_EXPECTED_LOGIN_ROLE,
    masked_url: str | None = None,
) -> None:
    context_hint = f" ({masked_url})" if masked_url else ""

    if not expected_role or not expected_role.strip():
        raise DatabaseConfigurationError(
            f"Expected auth runtime role cannot be empty{context_hint}."
        )
    if not expected_login_role or not expected_login_role.strip():
        raise DatabaseConfigurationError(f"Expected auth login role cannot be empty{context_hint}.")

    if expected_role.lower() in FORBIDDEN_AUTH_LOGIN_ROLES:
        raise DatabaseConfigurationError(
            f"Security violation: Requested auth expected role '{expected_role}' is an "
            f"administrative, application, or migration role. "
            f"Authentication connections must run as '{AUTH_RUNTIME_ROLE}'."
        )
    if (
        expected_login_role.lower() in FORBIDDEN_AUTH_LOGIN_ROLES
        or expected_login_role.lower() in FORBIDDEN_RUNTIME_ROLES
    ):
        raise DatabaseConfigurationError(
            f"Security violation: Requested auth login role '{expected_login_role}' is an "
            f"administrative, application, or migration role."
        )

    # 1. Query CURRENT_USER and SESSION_USER
    try:
        user_row = tx.fetchone("SELECT current_user, session_user;")
        if user_row is None:
            raise DatabaseConfigurationError(
                f"PostgreSQL auth role verification failed{context_hint}: "
                "could not determine CURRENT_USER and SESSION_USER from active connection."
            )
        raw_current = _extract_field(user_row, 0, "current_user")
        raw_session = _extract_field(user_row, 1, "session_user")
        if raw_current is None or raw_session is None:
            raise DatabaseConfigurationError(
                f"PostgreSQL auth role verification failed{context_hint}: "
                "CURRENT_USER or SESSION_USER returned null/empty."
            )
        actual_current = str(raw_current).strip()
        actual_session = str(raw_session).strip()
    except DatabaseConfigurationError:
        raise
    except Exception as exc:
        safe_msg = sanitize_db_error(exc)
        logger.error(
            "PostgreSQL auth role check failed to query CURRENT_USER/SESSION_USER%s: %s",
            context_hint,
            safe_msg,
        )
        raise DatabaseConfigurationError(
            f"PostgreSQL auth role verification query failed{context_hint}: {safe_msg}"
        ) from exc

    # 2. Check effective role (CURRENT_USER)
    if actual_current.lower() in FORBIDDEN_AUTH_LOGIN_ROLES:
        raise DatabaseConfigurationError(
            f"Security violation: Authentication connection effective role cannot be "
            f"'{actual_current}'{context_hint}. Must be '{expected_role}'."
        )

    if actual_current != expected_role:
        raise DatabaseConfigurationError(
            f"PostgreSQL auth runtime role mismatch{context_hint}: "
            f"effective role is '{actual_current}', expected '{expected_role}'."
        )

    # 3. Check login identity (SESSION_USER)
    if (
        actual_session.lower() == APP_RUNTIME_ROLE.lower()
        or actual_session.lower() == APP_EXPECTED_LOGIN_ROLE.lower()
    ):
        raise DatabaseConfigurationError(
            "Security violation: Authentication connection cannot use ordinary application "
            f"credentials ('{actual_session}'){context_hint}. "
            "Dedicated authentication login identity required."
        )
    if actual_session.lower() == "veltrix_auth_definer":
        raise DatabaseConfigurationError(
            f"Security violation: Authentication connection cannot use definer role credentials "
            f"('{actual_session}'){context_hint}."
        )
    if (
        actual_session.lower() in FORBIDDEN_RUNTIME_ROLES
        or actual_session.lower() in FORBIDDEN_AUTH_LOGIN_ROLES
    ):
        raise DatabaseConfigurationError(
            "Security violation: Authentication connection login role cannot be "
            f"administrative role ('{actual_session}'{context_hint})."
        )

    # F-01: Verify exact login identity matches expected_login_role
    if actual_session.lower() != expected_login_role.lower():
        raise DatabaseConfigurationError(
            f"Security violation: Authentication connection login role mismatch{context_hint}: "
            f"login user is '{actual_session}', expected '{expected_login_role}'. "
            "Dedicated authentication login identity required."
        )

    # 4. Query pg_roles for effective role (veltrix_auth)
    try:
        role_row = tx.fetchone(
            "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s;",
            (expected_role,),
        )
    except Exception as exc:
        safe_msg = sanitize_db_error(exc)
        raise DatabaseConfigurationError(
            f"Failed to query pg_roles for auth role '{expected_role}'{context_hint}: {safe_msg}"
        ) from exc

    if role_row is None:
        raise DatabaseConfigurationError(
            f"PostgreSQL auth role verification failed{context_hint}: "
            f"role '{expected_role}' not found in pg_roles."
        )

    rolname = _extract_field(role_row, 0, "rolname")
    rolsuper = _extract_field(role_row, 1, "rolsuper")
    rolbypassrls = _extract_field(role_row, 2, "rolbypassrls")

    if rolname is None or str(rolname).strip() != expected_role:
        raise DatabaseConfigurationError(
            f"PostgreSQL auth role verification failed{context_hint}: "
            f"pg_roles rolname mismatch (got '{rolname}', expected '{expected_role}')."
        )

    if bool(rolsuper) is True:
        raise DatabaseConfigurationError(
            f"Security violation: PostgreSQL auth role '{expected_role}' has superuser privileges "
            f"(rolsuper=true){context_hint}. Auth role must not be a superuser."
        )
    if bool(rolbypassrls) is True:
        raise DatabaseConfigurationError(
            f"Security violation: PostgreSQL auth role '{expected_role}' has BYPASSRLS privilege "
            f"(rolbypassrls=true){context_hint}. Auth role must not have RLS bypass privileges."
        )

    # 5. Query pg_roles for login identity (session_user)
    try:
        login_row = tx.fetchone(
            "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = %s;",
            (actual_session,),
        )
    except Exception as exc:
        safe_msg = sanitize_db_error(exc)
        raise DatabaseConfigurationError(
            f"Failed to query pg_roles for login role '{actual_session}'{context_hint}: {safe_msg}"
        ) from exc

    if login_row is not None:
        login_super = _extract_field(login_row, 1, "rolsuper")
        login_bypass = _extract_field(login_row, 2, "rolbypassrls")
        if bool(login_super) is True:
            raise DatabaseConfigurationError(
                f"Security violation: PostgreSQL auth login role '{actual_session}' has superuser "
                f"privileges (rolsuper=true){context_hint}."
            )
        if bool(login_bypass) is True:
            raise DatabaseConfigurationError(
                f"Security violation: PostgreSQL auth login role '{actual_session}' has BYPASSRLS "
                f"privilege (rolbypassrls=true){context_hint}."
            )

    logger.info(
        "PostgreSQL auth runtime role verified successfully%s: "
        "effective_role='%s', login_role='%s', rolsuper=False, rolbypassrls=False.",
        context_hint,
        expected_role,
        actual_session,
    )


def verify_auth_runtime_role(
    manager_or_tx: PostgresAuthConnectionManager | PostgresAuthTransaction | Any,
    *,
    expected_role: str = AUTH_RUNTIME_ROLE,
    expected_login_role: str = AUTH_EXPECTED_LOGIN_ROLE,
) -> None:
    """Verify that active session runs strictly as the least-privileged veltrix_auth role."""
    if hasattr(manager_or_tx, "transaction") and callable(manager_or_tx.transaction):
        masked_url = getattr(manager_or_tx, "masked_url", None)
        with manager_or_tx.transaction() as tx:
            _verify_auth_runtime_role_on_tx(
                tx,
                expected_role=expected_role,
                expected_login_role=expected_login_role,
                masked_url=masked_url,
            )
    else:
        _verify_auth_runtime_role_on_tx(
            manager_or_tx,
            expected_role=expected_role,
            expected_login_role=expected_login_role,
            masked_url=None,
        )


def create_auth_database_provider(
    settings: Settings,
    *,
    pool_factory: Callable[..., Any] | None = None,
) -> PostgresAuthConnectionManager | None:
    """Instantiate the dedicated authentication database provider when PostgreSQL auth is enabled.

    Fails closed if PostgreSQL auth is enabled but auth_database_url is missing or identical
    to the ordinary database_url.
    """
    backend = select_database_backend(settings)
    if backend != DatabaseBackend.POSTGRESQL:
        return None

    if not settings.is_postgres_auth_enabled:
        return None

    if not settings.auth_database_url:
        raise DatabaseConfigurationError(
            "PostgreSQL authentication backend requires VELTRIX_AUTH_DATABASE_URL; "
            "missing authentication configuration."
        )

    if settings.database_url is not None and settings.auth_database_url == settings.database_url:
        raise DatabaseConfigurationError(
            "Security violation: VELTRIX_AUTH_DATABASE_URL cannot be identical to "
            "VELTRIX_DATABASE_URL. Authentication must connect using a dedicated "
            "identity granted membership in 'veltrix_auth'."
        )

    return PostgresAuthConnectionManager(
        database_url=settings.auth_database_url,
        min_size=settings.auth_db_pool_min_size,
        max_size=settings.auth_db_pool_max_size,
        pool_timeout_sec=settings.auth_db_pool_timeout_sec,
        connect_timeout_sec=settings.auth_db_connect_timeout_sec,
        sslmode=settings.auth_db_sslmode,
        expected_role=AUTH_RUNTIME_ROLE,
        expected_login_role=settings.auth_db_expected_login_role,
        pool_factory=pool_factory,
    )
