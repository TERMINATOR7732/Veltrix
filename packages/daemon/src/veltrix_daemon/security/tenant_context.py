"""Transaction-scoped Tenant Context and Request Lifecycle Management for Veltrix.

Enforces PostgreSQL transaction-local tenant isolation:
- Parameterized execution of `SELECT set_config('app.current_org_id', %s, true);`
- Fail-closed validation of tenant UUID format preventing injection and directory traversal.
- Zero context leakage across connection pool checkouts (`is_local = true`).
- Single unambiguous transaction owner for request lifecycle:
  COMMIT on normal completion (HTTP 2xx/3xx), ROLLBACK on error, exception, or cancellation.
- Complete dual-backend compatibility preserving SQLite behavior without `set_config`.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from veltrix_daemon.security.models import TenantContext
from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseConnectionError,
    DatabaseError,
    DatabaseExecutor,
    DatabaseProvider,
    PostgresTransaction,
    SqliteTransaction,
    sanitize_db_error,
)

logger = logging.getLogger("veltrix_daemon.security.tenant_context")


class TenantContextError(Exception):
    """Base exception for tenant context and transaction lifecycle errors."""


class InvalidTenantIdError(TenantContextError):
    """Raised when an organization ID is not a valid UUID format."""


class TenantMembershipVerificationError(TenantContextError):
    """Raised when user does not hold verified active membership in target organization."""


class TenantContextEstablishmentError(TenantContextError):
    """Raised when establishing transaction-local tenant context fails on database."""


def validate_tenant_uuid(org_id: str | None) -> str:
    """Validate that an organization ID is a well-formed canonical UUID.

    Fails closed on None, empty string, path traversal sequences, or non-UUID strings.
    """
    if not org_id:
        raise InvalidTenantIdError("Missing organization ID; cannot establish tenant context.")

    raw_val = str(org_id).strip()
    try:
        parsed = uuid.UUID(raw_val)
        return str(parsed)
    except (ValueError, AttributeError, TypeError) as exc:
        raise InvalidTenantIdError(
            f"Invalid organization ID format '{raw_val}'. Must be a valid UUID."
        ) from exc


def verify_transaction_connection(tx: Any, repo: Any) -> bool:
    """Verify that a repository is associated with the active request transaction."""
    if repo is None or tx is None:
        return False
    repo_db = getattr(repo, "db", None)
    if repo_db is tx:
        return True
    if hasattr(repo, "_tx"):
        # Repositories configured with tx directly
        return getattr(repo, "db", None) is tx
    return False


@contextmanager
def tenant_transaction_boundary(
    db_provider: DatabaseProvider | Any,
    tenant_context: TenantContext,
) -> Generator[DatabaseExecutor, None, None]:
    """Execute a code block inside an explicit tenant-scoped database transaction.

    Lifecycle guarantees:
    1. Pre-condition: tenant_context MUST have a valid organization UUID.
    2. In PostgreSQL:
       - Borrows a connection from `db_provider.transaction()`
       - Injects `SELECT set_config('app.current_org_id', %s, true);` with `is_local=true`
       - Yields the transaction executor `PostgresTransaction`
       - COMMITS on clean exit
       - ROLLS BACK on any exception or cancellation
       - Closes transaction boundary before returning to pool
       - Because `is_local=true`, parameter reverts immediately upon transaction finish
    3. In SQLite:
       - Borrows from `db_provider.managed_transaction()`
       - Yields `SqliteTransaction`
       - Does NOT execute `set_config`
       - COMMITS on clean exit
       - ROLLS BACK on exception or cancellation
    4. Error safety:
       - Cleanup failures are logged sanitized and never mask the original application exception.
    """
    if not tenant_context or not tenant_context.organization_id:
        raise TenantContextEstablishmentError(
            "Cannot open tenant transaction without active TenantContext and organization_id."
        )

    # Validate UUID format strictly before any database touch
    canonical_org_id = validate_tenant_uuid(tenant_context.organization_id)

    backend = getattr(db_provider, "backend", DatabaseBackend.SQLITE)

    if backend == DatabaseBackend.POSTGRESQL:
        # PostgreSQL Path
        masked_url = getattr(db_provider, "masked_url", "postgresql://...")
        tx_handle: PostgresTransaction | None = None
        try:
            with db_provider.transaction() as tx:
                tx_handle = tx
                # Execute transaction-local context injection
                try:
                    tx.execute(
                        "SELECT set_config('app.current_org_id', %s, true);",
                        (canonical_org_id,),
                    )
                except Exception as exc:
                    safe_msg = sanitize_db_error(exc)
                    logger.error(
                        "Failed to set transaction-local tenant context for org %s: %s",
                        canonical_org_id,
                        safe_msg,
                    )
                    raise TenantContextEstablishmentError(
                        f"Database error while establishing tenant context: {safe_msg}"
                    ) from exc

                yield tx
        except (TenantContextError, DatabaseError):
            raise
        except Exception:
            # Let caller/FastAPI exception handlers handle domain/HTTP exceptions
            raise
        finally:
            if tx_handle is not None and hasattr(tx_handle, "close_boundary"):
                try:
                    tx_handle.close_boundary()
                except Exception as cleanup_exc:
                    logger.warning(
                        "Error closing transaction boundary (%s): %s",
                        masked_url,
                        sanitize_db_error(cleanup_exc),
                    )

    else:
        # SQLite Path
        if hasattr(db_provider, "managed_transaction"):
            with db_provider.managed_transaction() as tx:
                yield tx
        elif hasattr(db_provider, "transaction"):
            # Fallback for DatabaseManager or mock
            with db_provider.transaction() as conn:
                if isinstance(conn, (SqliteTransaction, PostgresTransaction)):
                    yield conn
                else:
                    yield SqliteTransaction(conn)
        else:
            raise DatabaseConnectionError("Unsupported database provider for tenant transaction.")


class TenantTransactionLifecycle:
    """Service orchestrating tenant transaction lifecycle and boundary validation."""

    def __init__(self, db_provider: DatabaseProvider) -> None:
        self.db_provider = db_provider

    @contextmanager
    def transaction(self, tenant_context: TenantContext) -> Generator[DatabaseExecutor, None, None]:
        """Open a tenant-scoped transaction boundary."""
        with tenant_transaction_boundary(self.db_provider, tenant_context) as tx:
            yield tx
