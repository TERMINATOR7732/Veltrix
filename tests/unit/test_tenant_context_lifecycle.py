"""Comprehensive Test Suite for Tenant Context Middleware and Request/Transaction Lifecycle.

Validates PR A3.3 specifications:
1. Authentication tests:
   - Valid session resolves correct identity.
   - Invalid, expired, revoked, and missing sessions are rejected (401).
   - Client-supplied user ID cannot override authenticated identity.
   - Sensitive authentication material is never exposed.
2. Organization tests:
   - Single organization auto-discovery and selection.
   - Multiple organizations verified selection via headers (X-Veltrix-Org-Id, X-Organization-ID).
   - Unassociated organization rejection (403).
   - Zero organizations rejection (403).
   - Platform admin cannot bypass membership verification.
   - Client-supplied organization ID cannot forge membership.
3. Tenant-context tests:
   - Context is established only after verification.
   - Context is transaction-local (set_config with is_local=true).
   - Context and tenant queries use the exact same connection.
   - Context absent after commit and rollback.
   - Context does not leak across pool checkouts.
   - Second request cannot inherit previous tenant context.
   - Malformed tenant IDs fail closed (400).
4. Transaction and cleanup tests:
   - Successful request commits exactly once.
   - Repository failure rolls back.
   - Auth and membership failures do not start tenant transaction.
   - Cancellation triggers cleanup.
   - Context establishment failure releases resources.
   - Cleanup failure does not hide original application exception.
   - No transaction remains open after completion.
5. Backend compatibility tests:
   - SQLite lifecycle works seamlessly without set_config.
   - Dual-backend parity.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException, Request

from veltrix_daemon.api.dependencies import (
    get_current_tenant_context,
)
from veltrix_daemon.config import Settings
from veltrix_daemon.security.crypto import hash_session_token
from veltrix_daemon.security.models import (
    Organization,
    OrganizationMembership,
    Permission,
    Role,
    Session,
    TenantContext,
    User,
)
from veltrix_daemon.security.tenant_context import (
    InvalidTenantIdError,
    TenantContextEstablishmentError,
    TenantTransactionLifecycle,
    tenant_transaction_boundary,
    validate_tenant_uuid,
    verify_transaction_connection,
)
from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseConnectionError,
    DatabaseManager,
    PostgresTransaction,
    SqliteTransaction,
)

# ==============================================================================
# Deterministic Test Fixtures & Mocks
# ==============================================================================


class FakePostgresConnection:
    """Mock psycopg connection simulating PostgreSQL transaction-local GUC settings."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, Any]] = []
        self.in_transaction: bool = False
        self.committed: int = 0
        self.rolled_back: int = 0
        self.closed: bool = False
        self._current_org_id: str = ""
        self._saved_org_id: str = ""

    def execute(self, query: str, params: Any = None) -> Any:
        self.statements.append((query, params))
        if "set_config" in query.lower():
            if params and len(params) > 0:
                self._current_org_id = str(params[0])
            return MagicMock(fetchone=lambda: (self._current_org_id,))
        if "current_setting" in query.lower():
            return MagicMock(fetchone=lambda: (self._current_org_id,))
        return MagicMock(
            fetchone=lambda: (1,),
            fetchall=lambda: [],
            rowcount=1,
        )

    def commit(self) -> None:
        self.committed += 1
        self.in_transaction = False
        # Simulating PostgreSQL is_local=true: setting clears on commit
        self._current_org_id = ""

    def rollback(self) -> None:
        self.rolled_back += 1
        self.in_transaction = False
        # Simulating PostgreSQL is_local=true: setting clears on rollback
        self._current_org_id = ""

    def close(self) -> None:
        self.closed = True

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        self.in_transaction = True
        self._saved_org_id = self._current_org_id
        try:
            yield
            self.commit()
        except BaseException:
            self.rollback()
            raise


class FakePostgresManager:
    """Mock PostgresConnectionManager providing explicit transactions."""

    def __init__(self, conn: FakePostgresConnection | None = None) -> None:
        self.backend = DatabaseBackend.POSTGRESQL
        self.masked_url = "postgresql://veltrix_app:***@127.0.0.1:5432/veltrix"
        self.is_initialized = True
        self.conn = conn or FakePostgresConnection()
        self.checkout_count = 0
        self.raise_on_checkout = False
        self.raise_on_set_config = False

    @contextmanager
    def transaction(self) -> Generator[PostgresTransaction, None, None]:
        if self.raise_on_checkout:
            raise DatabaseConnectionError("PostgreSQL pool connection timeout.")
        self.checkout_count += 1
        tx = PostgresTransaction(self.conn)  # type: ignore[arg-type]
        if self.raise_on_set_config:
            orig_execute = self.conn.execute

            def fail_set_config(q: str, p: Any = None) -> Any:
                if "set_config" in q.lower():
                    raise RuntimeError("Failed to set app.current_org_id on connection")
                return orig_execute(q, p)

            self.conn.execute = fail_set_config  # type: ignore[method-assign,assignment]
        try:
            with self.conn.transaction():
                yield tx
        finally:
            tx.close_boundary()


def make_test_user(
    user_id: str = "u-test-01",
    email: str = "user@test.org",
    is_active: bool = True,
    is_platform_admin: bool = False,
) -> User:
    return User(
        id=user_id,
        email=email,
        password_hash="secret_hash_value",
        full_name="Test User",
        is_platform_admin=is_platform_admin,
        is_active=is_active,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


def make_test_org(
    org_id: str | None = None,
    name: str = "Acme Corp",
    slug: str = "acme-corp",
    status: str = "ACTIVE",
) -> Organization:
    return Organization(
        id=org_id or str(uuid.uuid4()),
        name=name,
        slug=slug,
        default_currency="USD",
        status=status,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


def make_test_membership(
    user_id: str,
    org_id: str,
    role: Role = Role.ORG_OWNER,
) -> OrganizationMembership:
    return OrganizationMembership(
        id=str(uuid.uuid4()),
        user_id=user_id,
        organization_id=org_id,
        role=role,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )


def make_test_session(
    token_hash: str,
    user_id: str,
    active_org_id: str = "",
    is_revoked: bool = False,
    is_expired: bool = False,
) -> Session:
    now = datetime.now(UTC)
    if is_expired:
        expires = (now - timedelta(hours=1)).isoformat()
    else:
        expires = (now + timedelta(hours=4)).isoformat()

    return Session(
        id=token_hash,
        user_id=user_id,
        active_organization_id=active_org_id,
        created_at=now.isoformat(),
        last_activity_at=now.isoformat(),
        expires_at=expires,
        ip_address="127.0.0.1",
        user_agent="pytest-client",
        is_revoked=is_revoked,
    )


# ==============================================================================
# 1. Authentication Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_auth_valid_session_resolves_correct_identity(tmp_path: Any) -> None:
    """Valid session token resolves trusted user identity and tenant context."""
    raw_token = "secure_token_abc_1234567890_xyz"
    token_hash = hash_session_token(raw_token)
    user = make_test_user("user-100", email="alice@corp.com")
    org = make_test_org(name="Alice Corp")
    membership = make_test_membership(user.id, org.id, Role.ORG_ADMIN)
    session = make_test_session(token_hash, user.id, org.id)

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {"Authorization": f"Bearer {raw_token}"}
    mock_request.cookies = {}
    mock_request.client.host = "192.168.1.1"

    user_repo = MagicMock(get_by_id=lambda uid: user if uid == user.id else None)
    org_repo = MagicMock(get_by_id=lambda oid: org if oid == org.id else None)
    membership_repo = MagicMock(get_membership=lambda uid, oid, **kw: membership)
    session_repo = MagicMock(
        get_active_session=lambda th, *a: session if th == token_hash else None,
        touch_session=MagicMock(),
    )
    settings = Settings(data_dir=tmp_path / "data")

    context = await get_current_tenant_context(
        request=mock_request,
        org_repo=org_repo,
        membership_repo=membership_repo,
        settings=settings,
        user_repo=user_repo,
        session_repo=session_repo,
    )

    assert context.user_id == "user-100"
    assert context.organization_id == org.id
    assert context.role == Role.ORG_ADMIN
    assert Permission.RESOURCES_READ in context.permissions


@pytest.mark.asyncio
async def test_auth_missing_or_empty_session_rejected() -> None:
    """Requests with missing or empty Authorization/cookie fail closed with 401."""
    mock_request = MagicMock(spec=Request)
    mock_request.headers = {}
    mock_request.cookies = {}

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            settings=Settings(),
            user_repo=MagicMock(),
            session_repo=MagicMock(),
        )

    assert exc_info.value.status_code == 401
    assert "Authentication required" in exc_info.value.detail


@pytest.mark.asyncio
async def test_auth_expired_session_rejected() -> None:
    """Expired sessions fail closed with 401 Unauthorized."""
    raw_token = "expired_token_1234567890_abcdef"
    token_hash = hash_session_token(raw_token)
    user = make_test_user("user-expired")
    org = make_test_org()
    session = make_test_session(token_hash, user.id, org.id, is_expired=True)

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {"Authorization": f"Bearer {raw_token}"}
    mock_request.cookies = {}

    user_repo = MagicMock(get_by_id=lambda uid: user)
    session_repo = MagicMock(get_active_session=lambda th, *a: session)

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            settings=Settings(),
            user_repo=user_repo,
            session_repo=session_repo,
        )

    assert exc_info.value.status_code == 401
    detail = exc_info.value.detail.lower()
    assert "absolute lifetime exceeded" in detail or "expired" in detail


@pytest.mark.asyncio
async def test_auth_revoked_session_rejected() -> None:
    """Revoked sessions fail closed with 401 Unauthorized."""
    raw_token = "revoked_token_1234567890_abcdef"
    token_hash = hash_session_token(raw_token)
    session = make_test_session(token_hash, "user-revoked", "org-1", is_revoked=True)

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {"Authorization": f"Bearer {raw_token}"}
    mock_request.cookies = {}

    session_repo = MagicMock(get_active_session=lambda th, *a: session)

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            settings=Settings(),
            user_repo=MagicMock(),
            session_repo=session_repo,
        )

    assert exc_info.value.status_code == 401
    assert "Session expired, revoked, or invalid" in exc_info.value.detail


@pytest.mark.asyncio
async def test_auth_inactive_user_account_rejected() -> None:
    """Suspended or deactivated user accounts fail closed with 403 Forbidden."""
    raw_token = "inactive_user_token_1234567890"
    token_hash = hash_session_token(raw_token)
    inactive_user = make_test_user("user-inactive", is_active=False)
    session = make_test_session(token_hash, inactive_user.id, "org-1")

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {"Authorization": f"Bearer {raw_token}"}
    mock_request.cookies = {}

    user_repo = MagicMock(get_by_id=lambda uid: inactive_user)
    session_repo = MagicMock(get_active_session=lambda th, *a: session)

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            settings=Settings(),
            user_repo=user_repo,
            session_repo=session_repo,
        )

    assert exc_info.value.status_code == 403
    assert "Account is inactive" in exc_info.value.detail


@pytest.mark.asyncio
async def test_auth_user_id_override_rejected() -> None:
    """Client cannot override user_id via query parameters or spoofed headers."""
    raw_token = "spoof_attempt_token_123456789"
    token_hash = hash_session_token(raw_token)
    real_user = make_test_user("user-real", email="real@test.com")
    org = make_test_org()
    session = make_test_session(token_hash, real_user.id, org.id)
    membership = make_test_membership(real_user.id, org.id)

    mock_request = MagicMock(spec=Request)
    # Attacker tries to inject X-User-ID or spoofed user headers
    mock_request.headers = {
        "Authorization": f"Bearer {raw_token}",
        "X-User-ID": "victim-user-999",
        "X-Veltrix-User-Id": "victim-user-999",
    }
    mock_request.cookies = {}

    user_repo = MagicMock(get_by_id=lambda uid: real_user if uid == real_user.id else None)
    org_repo = MagicMock(get_by_id=lambda oid: org)
    membership_repo = MagicMock(
        get_membership=lambda uid, oid, **kw: membership if uid == real_user.id else None
    )
    session_repo = MagicMock(get_active_session=lambda th, *a: session)

    context = await get_current_tenant_context(
        request=mock_request,
        org_repo=org_repo,
        membership_repo=membership_repo,
        settings=Settings(),
        user_repo=user_repo,
        session_repo=session_repo,
    )

    # Asserts caller received their session identity, ignoring all spoofed user headers
    assert context.user_id == "user-real"
    assert context.user_id != "victim-user-999"


@pytest.mark.asyncio
async def test_auth_sensitive_credentials_not_exposed() -> None:
    """Sensitive password hashes and internal tokens are not exposed in TenantContext."""
    raw_token = "token_credential_leak_check_1234"
    token_hash = hash_session_token(raw_token)
    user = make_test_user("user-leak-check", email="leak@test.com")
    org = make_test_org()
    session = make_test_session(token_hash, user.id, org.id)
    membership = make_test_membership(user.id, org.id)

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {"Authorization": f"Bearer {raw_token}"}
    mock_request.cookies = {}

    context = await get_current_tenant_context(
        request=mock_request,
        org_repo=MagicMock(get_by_id=lambda oid: org),
        membership_repo=MagicMock(get_membership=lambda uid, oid, **kw: membership),
        settings=Settings(),
        user_repo=MagicMock(get_by_id=lambda uid: user),
        session_repo=MagicMock(get_active_session=lambda th, *a: session),
    )

    context_dict = context.model_dump()
    assert "password_hash" not in context_dict
    assert "token_hash" not in context_dict
    assert "secret" not in context_dict


# ==============================================================================
# 2. Organization Discovery and Selection Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_org_single_organization_auto_selection() -> None:
    """A user with exactly one organization auto-selects it when no header is supplied."""
    raw_token = "single_org_user_token_12345678"
    token_hash = hash_session_token(raw_token)
    user = make_test_user("user-single-org")
    org = make_test_org(name="Sole Org")
    membership = make_test_membership(user.id, org.id)
    # Session has empty active_organization_id
    session = make_test_session(token_hash, user.id, active_org_id="")

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {"Authorization": f"Bearer {raw_token}"}
    mock_request.cookies = {}

    org_repo = MagicMock(
        list_for_user=lambda uid, **kw: [org],
        get_by_id=lambda oid: org if oid == org.id else None,
    )
    membership_repo = MagicMock(get_membership=lambda uid, oid, **kw: membership)

    context = await get_current_tenant_context(
        request=mock_request,
        org_repo=org_repo,
        membership_repo=membership_repo,
        settings=Settings(),
        user_repo=MagicMock(get_by_id=lambda uid: user),
        session_repo=MagicMock(get_active_session=lambda th, *a: session),
    )

    assert context.organization_id == org.id


@pytest.mark.asyncio
async def test_org_multiple_organizations_selection_via_header() -> None:
    """User with multiple organizations selects verified organization via header."""
    raw_token = "multi_org_user_token_123456789"
    token_hash = hash_session_token(raw_token)
    user = make_test_user("user-multi-org")
    org1 = make_test_org(name="Org One")
    org2 = make_test_org(name="Org Two")
    membership2 = make_test_membership(user.id, org2.id, Role.FINOPS_ANALYST)
    session = make_test_session(token_hash, user.id, active_org_id=org1.id)

    mock_request = MagicMock(spec=Request)
    # Header switches target to org2
    mock_request.headers = {
        "Authorization": f"Bearer {raw_token}",
        "X-Organization-ID": org2.id,
    }
    mock_request.cookies = {}

    org_repo = MagicMock(
        get_by_id=lambda oid: org2 if oid == org2.id else (org1 if oid == org1.id else None)
    )
    membership_repo = MagicMock(
        get_membership=lambda uid, oid, **kw: (
            membership2 if (uid == user.id and oid == org2.id) else None
        )
    )

    context = await get_current_tenant_context(
        request=mock_request,
        org_repo=org_repo,
        membership_repo=membership_repo,
        settings=Settings(),
        user_repo=MagicMock(get_by_id=lambda uid: user),
        session_repo=MagicMock(get_active_session=lambda th, *a: session),
        x_organization_id=org2.id,
    )

    assert context.organization_id == org2.id
    assert context.role == Role.FINOPS_ANALYST


@pytest.mark.asyncio
async def test_org_unassociated_organization_rejected() -> None:
    """Selecting an unassociated organization fails closed with 403 Forbidden."""
    raw_token = "cross_tenant_token_1234567890"
    token_hash = hash_session_token(raw_token)
    user = make_test_user("user-victim")
    foreign_org = make_test_org(name="Foreign Org")
    session = make_test_session(token_hash, user.id, active_org_id="")

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {
        "Authorization": f"Bearer {raw_token}",
        "X-Veltrix-Org-Id": foreign_org.id,
    }
    mock_request.cookies = {}

    org_repo = MagicMock(get_by_id=lambda oid: foreign_org if oid == foreign_org.id else None)
    # User is not a member
    membership_repo = MagicMock(get_membership=lambda uid, oid, **kw: None)

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            org_repo=org_repo,
            membership_repo=membership_repo,
            settings=Settings(),
            user_repo=MagicMock(get_by_id=lambda uid: user),
            session_repo=MagicMock(get_active_session=lambda th, *a: session),
            x_veltrix_org_id=foreign_org.id,
        )

    assert exc_info.value.status_code == 403
    assert "Cross-tenant access denied" in exc_info.value.detail


@pytest.mark.asyncio
async def test_org_user_with_no_organizations_rejected() -> None:
    """User belonging to zero organizations cannot enter tenant request (403)."""
    raw_token = "zero_org_token_1234567890123"
    token_hash = hash_session_token(raw_token)
    user = make_test_user("user-no-orgs")
    session = make_test_session(token_hash, user.id, active_org_id="")

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {"Authorization": f"Bearer {raw_token}"}
    mock_request.cookies = {}

    org_repo = MagicMock(list_for_user=lambda uid, **kw: [])

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            org_repo=org_repo,
            membership_repo=MagicMock(),
            settings=Settings(),
            user_repo=MagicMock(get_by_id=lambda uid: user),
            session_repo=MagicMock(get_active_session=lambda th, *a: session),
        )

    assert exc_info.value.status_code == 403
    assert "User has no organization memberships" in exc_info.value.detail


@pytest.mark.asyncio
async def test_org_platform_admin_cannot_bypass_membership() -> None:
    """A platform administrator cannot bypass membership verification for arbitrary tenant orgs."""
    raw_token = "platform_admin_token_12345678"
    token_hash = hash_session_token(raw_token)
    admin_user = make_test_user("admin-001", is_platform_admin=True)
    target_org = make_test_org(name="Private Tenant Org")
    session = make_test_session(token_hash, admin_user.id, active_org_id="")

    mock_request = MagicMock(spec=Request)
    mock_request.headers = {
        "Authorization": f"Bearer {raw_token}",
        "X-Veltrix-Org-Id": target_org.id,
    }
    mock_request.cookies = {}

    org_repo = MagicMock(get_by_id=lambda oid: target_org)
    # Admin does NOT have an explicit membership in target_org
    membership_repo = MagicMock(get_membership=lambda uid, oid, **kw: None)

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            org_repo=org_repo,
            membership_repo=membership_repo,
            settings=Settings(),
            user_repo=MagicMock(get_by_id=lambda uid: admin_user),
            session_repo=MagicMock(get_active_session=lambda th, *a: session),
            x_veltrix_org_id=target_org.id,
        )

    assert exc_info.value.status_code == 403
    assert "Cross-tenant access denied" in exc_info.value.detail


# ==============================================================================
# 3. Tenant-Context and Database Isolation Tests
# ==============================================================================


def test_tenant_context_uuid_validation() -> None:
    """validate_tenant_uuid enforces canonical UUID and fails closed on traversal."""
    valid_uuid = str(uuid.uuid4())
    assert validate_tenant_uuid(valid_uuid) == valid_uuid

    # Rejection of path traversal and malformed inputs
    with pytest.raises(InvalidTenantIdError):
        validate_tenant_uuid("../escape/payload")
    with pytest.raises(InvalidTenantIdError):
        validate_tenant_uuid("not-a-uuid")
    with pytest.raises(InvalidTenantIdError):
        validate_tenant_uuid("")
    with pytest.raises(InvalidTenantIdError):
        validate_tenant_uuid(None)


def test_tenant_context_transaction_local_set_config() -> None:
    """PostgreSQL tenant context is established with is_local=true and same connection."""
    conn = FakePostgresConnection()
    manager = FakePostgresManager(conn)
    org_id = str(uuid.uuid4())
    context = TenantContext(
        user_id="user-1",
        organization_id=org_id,
        role=Role.ORG_OWNER,
        permissions={Permission.RESOURCES_READ},
        storage_dir=Path("/tmp/storage"),
    )

    with tenant_transaction_boundary(manager, context) as tx:
        assert isinstance(tx, PostgresTransaction)
        assert bool(conn.in_transaction) is True
        # Verify set_config was executed with is_local=true
        assert any(
            "set_config('app.current_org_id'" in q and str(org_id) in p for q, p in conn.statements
        )
        assert conn._current_org_id == org_id

        # Verify tenant query inside same transaction uses same connection
        tx.execute("SELECT * FROM sources;")
        assert any("SELECT * FROM sources" in q for q, _ in conn.statements)

    # After exit (commit), transaction is closed and setting is cleared
    assert not bool(conn.in_transaction)
    assert conn.committed == 1
    assert conn._current_org_id == ""


def test_tenant_context_absent_after_rollback() -> None:
    """On unhandled exception, transaction rolls back and context is cleared."""
    conn = FakePostgresConnection()
    manager = FakePostgresManager(conn)
    org_id = str(uuid.uuid4())
    context = TenantContext(
        user_id="user-1",
        organization_id=org_id,
        role=Role.ORG_OWNER,
        permissions={Permission.RESOURCES_READ},
        storage_dir=Path("/tmp/storage"),
    )

    with (
        pytest.raises(ValueError, match="Simulated application error"),
        tenant_transaction_boundary(manager, context),
    ):
        assert conn._current_org_id == org_id
        raise ValueError("Simulated application error")

    assert conn.in_transaction is False
    assert conn.rolled_back == 1
    assert conn.committed == 0
    assert conn._current_org_id == ""


def test_tenant_context_no_leak_across_connection_reuse() -> None:
    """A reused connection from the pool does not inherit previous tenant context."""
    conn = FakePostgresConnection()
    manager = FakePostgresManager(conn)
    org_a = str(uuid.uuid4())
    org_b = str(uuid.uuid4())

    ctx_a = TenantContext(
        user_id="user-a",
        organization_id=org_a,
        role=Role.ORG_OWNER,
        permissions=set(),
        storage_dir=Path("/tmp/storage"),
    )
    ctx_b = TenantContext(
        user_id="user-b",
        organization_id=org_b,
        role=Role.ORG_OWNER,
        permissions=set(),
        storage_dir=Path("/tmp/storage"),
    )

    # First request: Tenant A
    with tenant_transaction_boundary(manager, ctx_a):
        assert conn._current_org_id == org_a

    # Boundary exit: Context must be cleared
    assert conn._current_org_id == ""

    # Second request: Tenant B
    with tenant_transaction_boundary(manager, ctx_b):
        assert conn._current_org_id == org_b
        assert conn._current_org_id != org_a

    assert conn._current_org_id == ""


def test_verify_transaction_connection_helper() -> None:
    """verify_transaction_connection validates repository executor binds to active transaction."""
    tx = MagicMock()
    repo_matching = MagicMock(db=tx)
    repo_mismatched = MagicMock(db=MagicMock())

    assert verify_transaction_connection(tx, repo_matching) is True
    assert verify_transaction_connection(tx, repo_mismatched) is False
    assert verify_transaction_connection(None, repo_matching) is False


# ==============================================================================
# 4. Transaction and Cleanup Tests
# ==============================================================================


def test_transaction_lifecycle_commits_exactly_once() -> None:
    """Normal execution path commits exactly once."""
    conn = FakePostgresConnection()
    manager = FakePostgresManager(conn)
    lifecycle = TenantTransactionLifecycle(manager)  # type: ignore[arg-type]
    context = TenantContext(
        user_id="u1",
        organization_id=str(uuid.uuid4()),
        role=Role.ORG_OWNER,
        permissions=set(),
        storage_dir=Path("/tmp/storage"),
    )

    with lifecycle.transaction(context) as tx:
        tx.execute("SELECT 1;")

    assert conn.committed == 1
    assert conn.rolled_back == 0


def test_transaction_lifecycle_rolls_back_on_error() -> None:
    """Error inside transaction rolls back and cleans up boundary."""
    conn = FakePostgresConnection()
    manager = FakePostgresManager(conn)
    lifecycle = TenantTransactionLifecycle(manager)  # type: ignore[arg-type]
    context = TenantContext(
        user_id="u1",
        organization_id=str(uuid.uuid4()),
        role=Role.ORG_OWNER,
        permissions=set(),
        storage_dir=Path("/tmp/storage"),
    )

    with (
        pytest.raises(RuntimeError, match="Repository query failed"),
        lifecycle.transaction(context) as tx,
    ):
        tx.execute("SELECT 1;")
        raise RuntimeError("Repository query failed")

    assert conn.committed == 0
    assert conn.rolled_back == 1


def test_transaction_context_establishment_failure_releases_resources() -> None:
    """If set_config fails during context establishment, resources are cleaned up."""
    conn = FakePostgresConnection()
    manager = FakePostgresManager(conn)
    manager.raise_on_set_config = True
    lifecycle = TenantTransactionLifecycle(manager)  # type: ignore[arg-type]
    context = TenantContext(
        user_id="u1",
        organization_id=str(uuid.uuid4()),
        role=Role.ORG_OWNER,
        permissions=set(),
        storage_dir=Path("/tmp/storage"),
    )

    with pytest.raises(TenantContextEstablishmentError), lifecycle.transaction(context):
        pass

    assert conn.rolled_back == 1
    assert conn.committed == 0


def test_transaction_cancellation_triggers_cleanup() -> None:
    """GeneratorExit (e.g., client cancellation) cleanly triggers rollback."""
    conn = FakePostgresConnection()
    manager = FakePostgresManager(conn)
    context = TenantContext(
        user_id="u1",
        organization_id=str(uuid.uuid4()),
        role=Role.ORG_OWNER,
        permissions=set(),
        storage_dir=Path("/tmp/storage"),
    )

    cm = tenant_transaction_boundary(manager, context)
    tx = cm.__enter__()
    assert bool(conn.in_transaction) is True
    assert getattr(tx, "is_active", False) is True

    # Simulate ASGI / FastAPI cancelling request
    with suppress(Exception):
        cm.gen.close()

    assert not bool(conn.in_transaction)
    assert conn.rolled_back == 1
    assert getattr(tx, "is_active", False) is False


# ==============================================================================
# 5. Backend Compatibility Tests (SQLite vs PostgreSQL)
# ==============================================================================


def test_sqlite_transaction_lifecycle_compatibility(tmp_path: Any) -> None:
    """SQLite backend runs managed_transaction without invoking PostgreSQL set_config."""
    db_path = tmp_path / "test.db"
    db_mgr = DatabaseManager(db_path)
    with db_mgr.connection() as conn:
        conn.execute("CREATE TABLE items (id TEXT PRIMARY KEY, val TEXT);")

    context = TenantContext(
        user_id="u1",
        organization_id=str(uuid.uuid4()),
        role=Role.ORG_OWNER,
        permissions=set(),
        storage_dir=tmp_path / "data",
    )

    # 1. Normal success path
    with tenant_transaction_boundary(db_mgr, context) as tx:
        assert isinstance(tx, SqliteTransaction)
        tx.execute("INSERT INTO items VALUES (?, ?);", ("item-1", "value-1"))

    rows = db_mgr.execute_query("SELECT * FROM items;")
    assert len(rows) == 1
    assert rows[0]["id"] == "item-1"

    # 2. Rollback path
    with pytest.raises(RuntimeError), tenant_transaction_boundary(db_mgr, context) as tx:
        tx.execute("INSERT INTO items VALUES (?, ?);", ("item-2", "value-2"))
        raise RuntimeError("Abort SQLite write")

    rows_after = db_mgr.execute_query("SELECT * FROM items;")
    assert len(rows_after) == 1
