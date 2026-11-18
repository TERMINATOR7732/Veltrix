"""Unit and Regression Tests for A3 Security and Transaction Remediation.

Remediates:
1. FIND-A3-TX-01: Organization creation atomic database transaction and filesystem compensation.
2. FIND-A3-POOL-01: Ordinary PostgreSQL connection pool session hygiene, lifecycle hooks, and reset.
"""

import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import psycopg
import pytest

from veltrix_daemon.security.crypto import hash_password
from veltrix_daemon.security.models import Organization, Role, User
from veltrix_daemon.security.postgres_repositories import (
    PgAuditRepository,
    PgMembershipRepository,
    PgOrganizationRepository,
    PgUserRepository,
)
from veltrix_daemon.security.repositories import (
    AuditRepository,
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
)
from veltrix_daemon.security.services import (
    AuthenticationRequiredError,
    DuplicateEntityError,
    OrganizationService,
)
from veltrix_daemon.storage.db import (
    APP_RUNTIME_ROLE,
    DatabaseManager,
    PostgresConnectionManager,
    PostgresTransaction,
    configure_app_connection,
    configure_auth_connection,
    reset_app_connection,
    reset_auth_connection,
)

# ==============================================================================
# Deterministic PostgreSQL Test Doubles
# ==============================================================================


class _MockPgCursor:
    def __init__(self, rows: list[Any] | None = None, rowcount: int = 1) -> None:
        self._rows = rows or []
        self._rowcount = rowcount

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return self._rows

    @property
    def rowcount(self) -> int:
        return self._rowcount


class _MockPgInfo:
    def __init__(
        self,
        transaction_status: psycopg.pq.TransactionStatus = psycopg.pq.TransactionStatus.IDLE,
    ) -> None:
        self.transaction_status = transaction_status


class _MockPgConnection:
    def __init__(
        self,
        current_user: str = "veltrix_app",
        session_user: str = "veltrix_app_login",
        fail_reset: Exception | None = None,
        fail_execute_pattern: str | None = None,
        fail_commit: Exception | None = None,
        autocommit: bool = False,
    ) -> None:
        self.current_user = current_user
        self.session_user = session_user
        self.fail_reset = fail_reset
        self.fail_execute_pattern = fail_execute_pattern
        self.fail_commit = fail_commit
        self.autocommit = autocommit
        self.executed_queries: list[tuple[str, Any]] = []
        self.rolled_back = 0
        self.committed = 0
        self.closed = False
        self.info = _MockPgInfo(transaction_status=psycopg.pq.TransactionStatus.IDLE)
        self.pgconn = self.info

    def execute(self, query: str, params: Any = None) -> _MockPgCursor:
        if self.closed:
            raise RuntimeError("Cannot execute on closed connection")
        if self.fail_reset and ("RESET ALL" in query or "SET ROLE" in query):
            raise self.fail_reset
        if self.fail_execute_pattern and self.fail_execute_pattern.lower() in query.lower():
            raise RuntimeError(
                f"Simulated execution failure on pattern: {self.fail_execute_pattern}"
            )

        self.executed_queries.append((query, params))

        # Real psycopg behavior: query execution starts a transaction unless autocommit is True
        if not self.autocommit:
            self.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS

        if "set role" in query.lower():
            role_part = query.strip().split()[-1].rstrip(";")
            self.current_user = role_part

        if "select 1" in query.lower():
            return _MockPgCursor([(1,)])

        if "current_user" in query.lower():
            return _MockPgCursor([(self.current_user, self.session_user)])

        return _MockPgCursor([("ok",)])

    def rollback(self) -> None:
        self.rolled_back += 1
        self.info.transaction_status = psycopg.pq.TransactionStatus.IDLE

    def commit(self) -> None:
        if self.fail_commit:
            raise self.fail_commit
        self.committed += 1
        self.info.transaction_status = psycopg.pq.TransactionStatus.IDLE

    def close(self) -> None:
        self.closed = True
        self.info.transaction_status = psycopg.pq.TransactionStatus.UNKNOWN

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        self.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS
        try:
            yield
            self.commit()
        except Exception:
            self.rollback()
            raise


class _MockPgProvider:
    def __init__(self, conn: _MockPgConnection) -> None:
        self._conn = conn
        self.backend = "postgresql"
        self.masked_url = "postgresql://veltrix_app_login:***@localhost:5432/veltrix"

    @contextmanager
    def transaction(self) -> Generator[PostgresTransaction, None, None]:
        tx = PostgresTransaction(self._conn)  # type: ignore[arg-type]
        with self._conn.transaction():
            yield tx


# ==============================================================================
# Remediation A: Organization Creation Atomicity Tests (FIND-A3-TX-01)
# ==============================================================================


def test_org_creation_atomic_success_sqlite(tmp_path: Path) -> None:
    """Verify organization, owner membership, audit log, and storage dirs succeed atomically."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    # Create tables
    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organization_memberships (
                id TEXT PRIMARY KEY, user_id TEXT, organization_id TEXT,
                role TEXT, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY, organization_id TEXT, user_id TEXT,
                event_type TEXT, details_json TEXT, ip_address TEXT, created_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)
    audit_repo = AuditRepository(db)

    creator = user_repo.create(
        email="owner@example.com",
        password_hash=hash_password("SecurePass123!"),
        full_name="Org Owner",
    )

    base_data_dir = tmp_path / "storage"
    service = OrganizationService(
        db=db,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=audit_repo,
        base_data_dir=base_data_dir,
    )

    org = service.create_organization(
        creator_user_id=creator.id,
        name="Acme Corp",
        slug="acme-corp",
        default_currency="USD",
    )

    # Assert organization persisted
    saved_org = org_repo.get_by_id(org.id)
    assert saved_org is not None
    assert saved_org.slug == "acme-corp"

    # Assert owner membership persisted
    memberships = membership_repo.list_members(org.id)
    assert len(memberships) == 1
    membership, _ = memberships[0]
    assert membership.user_id == creator.id
    assert membership.role == Role.ORG_OWNER

    # Assert audit record persisted
    events = audit_repo.list_events(org.id)
    assert len(events) == 1
    assert events[0]["event_type"] == "ORG_CREATED"

    # Assert storage directory structure initialized
    org_dir = service.get_organization_storage_dir(org.id)
    assert org_dir.is_dir()
    assert (org_dir / "evidence").is_dir()
    assert (org_dir / "imports/raw").is_dir()
    assert (org_dir / "reports").is_dir()


def test_org_creation_rollback_on_membership_failure_sqlite(tmp_path: Path) -> None:
    """Verify membership creation failure rolls back the organization and cleans directories."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organization_memberships (
                id TEXT PRIMARY KEY, user_id TEXT, organization_id TEXT,
                role TEXT, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY, organization_id TEXT, user_id TEXT,
                event_type TEXT, details_json TEXT, ip_address TEXT, created_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)
    audit_repo = AuditRepository(db)

    creator = user_repo.create(
        email="owner@example.com",
        password_hash=hash_password("SecurePass123!"),
        full_name="Org Owner",
    )

    # Inject failure into membership creation
    def failing_add_member(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Database constraint violation in organization_memberships")

    membership_repo.add_member = failing_add_member  # type: ignore[method-assign]

    base_data_dir = tmp_path / "storage"
    service = OrganizationService(
        db=db,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=audit_repo,
        base_data_dir=base_data_dir,
    )

    with pytest.raises(RuntimeError, match="Database constraint violation"):
        service.create_organization(
            creator_user_id=creator.id,
            name="Failed Corp",
            slug="failed-corp",
        )

    # Assert organization write rolled back — no ownerless organization in DB!
    assert org_repo.get_by_slug("failed-corp") is None

    # Assert no audit event written
    with db.transaction() as conn:
        row = conn.execute("SELECT count(*) FROM organizations;").fetchone()
        assert row[0] == 0
        row_mem = conn.execute("SELECT count(*) FROM organization_memberships;").fetchone()
        assert row_mem[0] == 0
        row_aud = conn.execute("SELECT count(*) FROM audit_events;").fetchone()
        assert row_aud[0] == 0

    # Assert no orphaned directory left on filesystem
    if base_data_dir.exists():
        subdirs = list(base_data_dir.iterdir())
        assert len(subdirs) == 0


def test_org_creation_rollback_on_audit_failure_sqlite(tmp_path: Path) -> None:
    """Verify that an audit recording failure rolls back both organization and membership writes."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organization_memberships (
                id TEXT PRIMARY KEY, user_id TEXT, organization_id TEXT,
                role TEXT, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY, organization_id TEXT, user_id TEXT,
                event_type TEXT, details_json TEXT, ip_address TEXT, created_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)
    audit_repo = AuditRepository(db)

    creator = user_repo.create(
        email="owner@example.com",
        password_hash=hash_password("SecurePass123!"),
        full_name="Org Owner",
    )

    # Inject failure into audit event recording
    def failing_record_event(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Audit ledger disk or connection error")

    audit_repo.record_event = failing_record_event  # type: ignore[method-assign]

    base_data_dir = tmp_path / "storage"
    service = OrganizationService(
        db=db,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=audit_repo,
        base_data_dir=base_data_dir,
    )

    with pytest.raises(RuntimeError, match="Audit ledger disk or connection error"):
        service.create_organization(
            creator_user_id=creator.id,
            name="Audit Fail Corp",
            slug="audit-fail-corp",
        )

    # Assert all database writes rolled back
    assert org_repo.get_by_slug("audit-fail-corp") is None
    with db.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM organizations;").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM organization_memberships;").fetchone()[0] == 0

    # Assert no orphaned directory
    if base_data_dir.exists():
        assert len(list(base_data_dir.iterdir())) == 0


def test_org_creation_rollback_on_filesystem_failure_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify that a filesystem creation failure rolls back the database transaction completely."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organization_memberships (
                id TEXT PRIMARY KEY, user_id TEXT, organization_id TEXT,
                role TEXT, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY, organization_id TEXT, user_id TEXT,
                event_type TEXT, details_json TEXT, ip_address TEXT, created_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)
    audit_repo = AuditRepository(db)

    creator = user_repo.create(
        email="owner@example.com",
        password_hash=hash_password("SecurePass123!"),
        full_name="Org Owner",
    )

    base_data_dir = tmp_path / "storage"
    service = OrganizationService(
        db=db,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=audit_repo,
        base_data_dir=base_data_dir,
    )

    # Patch mkdir to simulate permission error or disk full
    orig_mkdir = Path.mkdir

    def failing_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if "analytics" in str(self):
            raise OSError("Read-only filesystem: cannot create directory")
        orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)

    with pytest.raises(OSError, match="Read-only filesystem"):
        service.create_organization(
            creator_user_id=creator.id,
            name="FS Fail Corp",
            slug="fs-fail-corp",
        )

    # Assert database rolled back
    assert org_repo.get_by_slug("fs-fail-corp") is None
    with db.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM organizations;").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM organization_memberships;").fetchone()[0] == 0


def test_org_creation_caller_identity_verification(tmp_path: Path) -> None:
    """Verify unauthorized or unauthenticated caller cannot create organizations."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    service = OrganizationService(
        db=db,
        org_repo=org_repo,
        membership_repo=None,  # type: ignore[arg-type]
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=None,  # type: ignore[arg-type]
        base_data_dir=tmp_path / "storage",
    )

    # Missing creator user ID
    with pytest.raises(AuthenticationRequiredError):
        service.create_organization(
            creator_user_id="",
            name="Ghost Org",
            slug="ghost-org",
        )

    # Non-existent creator user ID
    with pytest.raises(AuthenticationRequiredError, match="Creator identity not found"):
        service.create_organization(
            creator_user_id=str(uuid.uuid4()),
            name="Ghost Org",
            slug="ghost-org",
        )


def test_org_creation_duplicate_slug_rejected_before_writes(tmp_path: Path) -> None:
    """Verify duplicate organization slug is rejected before any DB or filesystem side effect."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    org_repo.create(name="Existing", slug="existing-slug")

    service = OrganizationService(
        db=db,
        org_repo=org_repo,
        membership_repo=None,  # type: ignore[arg-type]
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=None,  # type: ignore[arg-type]
        base_data_dir=tmp_path / "storage",
    )

    with pytest.raises(DuplicateEntityError, match="already exists"):
        service.create_organization(
            creator_user_id=str(uuid.uuid4()),
            name="Duplicate Slug Org",
            slug="existing-slug",
        )


def test_org_creation_nested_transaction_semantics(tmp_path: Path) -> None:
    """Verify nested transaction re-entrancy: outer transaction retains commit control."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organization_memberships (
                id TEXT PRIMARY KEY, user_id TEXT, organization_id TEXT,
                role TEXT, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY, organization_id TEXT, user_id TEXT,
                event_type TEXT, details_json TEXT, ip_address TEXT, created_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    creator = user_repo.create(
        email="outer@example.com",
        password_hash=hash_password("SecurePass123!"),
        full_name="Outer Creator",
    )

    # Open outer transaction explicitly
    with db.managed_transaction() as outer_tx:
        # Repositories and service bound to outer transaction
        org_repo = OrganizationRepository(outer_tx)  # type: ignore[arg-type]
        membership_repo = MembershipRepository(outer_tx)  # type: ignore[arg-type]
        audit_repo = AuditRepository(outer_tx)  # type: ignore[arg-type]

        service = OrganizationService(
            db=outer_tx,
            org_repo=org_repo,
            membership_repo=membership_repo,
            user_repo=user_repo,
            session_repo=None,  # type: ignore[arg-type]
            audit_repo=audit_repo,
            base_data_dir=tmp_path / "storage",
        )

        org = service.create_organization(
            creator_user_id=creator.id,
            name="Nested Org",
            slug="nested-org",
        )
        assert org is not None

    # After outer commit, check persistence
    fresh_org_repo = OrganizationRepository(db)
    assert fresh_org_repo.get_by_slug("nested-org") is not None


def test_org_creation_atomic_success_postgres_mock(tmp_path: Path) -> None:
    """Verify PostgreSQL backend executes all repository calls within a shared transaction."""

    mock_db = MagicMock()
    mock_conn = MagicMock()
    mock_db.transaction.return_value.__enter__.return_value = mock_conn

    user_repo = MagicMock(spec=PgUserRepository)
    user_repo.get_by_id.return_value = User(
        id="usr-123",
        email="owner@example.com",
        password_hash="hashed_pw",
        full_name="Owner",
        is_platform_admin=False,
        is_active=True,
        created_at="2026-11-17T00:00:00Z",
        updated_at="2026-11-17T00:00:00Z",
    )

    created_org = Organization(
        id="org-123",
        name="Postgres Corp",
        slug="postgres-corp",
        default_currency="USD",
        status="ACTIVE",
        created_at="2026-11-17T00:00:00Z",
        updated_at="2026-11-17T00:00:00Z",
    )
    org_repo = MagicMock(spec=PgOrganizationRepository)
    org_repo.get_by_slug.return_value = None
    org_repo.create.return_value = created_org

    membership_repo = MagicMock(spec=PgMembershipRepository)
    audit_repo = MagicMock(spec=PgAuditRepository)

    service = OrganizationService(
        db=mock_db,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=audit_repo,
        base_data_dir=tmp_path / "storage",
    )

    org = service.create_organization(
        creator_user_id="usr-123",
        name="Postgres Corp",
        slug="postgres-corp",
    )

    assert org.id == "org-123"
    # Verify all repos were passed the single shared transaction connection
    org_repo.create.assert_called_once()
    assert org_repo.create.call_args.kwargs.get("conn") is mock_conn
    membership_repo.add_member.assert_called_once()
    assert membership_repo.add_member.call_args.kwargs.get("conn") is mock_conn
    audit_repo.record_event.assert_called_once()
    assert audit_repo.record_event.call_args.kwargs.get("conn") is mock_conn
    mock_db.transaction.assert_called_once()


def test_org_creation_rollback_postgres_mock(tmp_path: Path) -> None:
    """Verify PostgreSQL transaction rolls back and compensates filesystem when membership fails."""

    mock_db = MagicMock()
    mock_conn = MagicMock()
    tx_cm = MagicMock()
    tx_cm.__enter__.return_value = mock_conn
    mock_db.transaction.return_value = tx_cm

    user_repo = MagicMock(spec=PgUserRepository)
    user_repo.get_by_id.return_value = User(
        id="usr-123",
        email="owner@example.com",
        password_hash="hashed_pw",
        full_name="Owner",
        is_platform_admin=False,
        is_active=True,
        created_at="2026-11-17T00:00:00Z",
        updated_at="2026-11-17T00:00:00Z",
    )

    created_org = Organization(
        id="org-123",
        name="Rollback Corp",
        slug="rollback-corp",
        default_currency="USD",
        status="ACTIVE",
        created_at="2026-11-17T00:00:00Z",
        updated_at="2026-11-17T00:00:00Z",
    )
    org_repo = MagicMock(spec=PgOrganizationRepository)
    org_repo.get_by_slug.return_value = None
    org_repo.create.return_value = created_org

    membership_repo = MagicMock(spec=PgMembershipRepository)
    membership_repo.add_member.side_effect = RuntimeError("PG Foreign Key / Constraint Violation")
    audit_repo = MagicMock(spec=PgAuditRepository)

    base_dir = tmp_path / "storage"
    service = OrganizationService(
        db=mock_db,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=audit_repo,
        base_data_dir=base_dir,
    )

    with pytest.raises(RuntimeError, match="PG Foreign Key / Constraint Violation"):
        service.create_organization(
            creator_user_id="usr-123",
            name="Rollback Corp",
            slug="rollback-corp",
        )

    # Verify transaction context manager received the exception exit to trigger rollback
    tx_cm.__exit__.assert_called_once()
    exc_type = tx_cm.__exit__.call_args[0][0]
    assert exc_type is RuntimeError

    # Verify audit was not called
    audit_repo.record_event.assert_not_called()


# ==============================================================================
# Remediation B: PostgreSQL Pool Session Hygiene Tests (FIND-A3-POOL-01)
# ==============================================================================


def test_configure_app_connection_executes_set_role() -> None:
    """Verify configure_app_connection sets effective role to 'veltrix_app'."""
    conn = _MockPgConnection(current_user="veltrix_app_login")
    configure_app_connection(conn)  # type: ignore[arg-type]

    assert conn.current_user == APP_RUNTIME_ROLE
    assert conn.committed == 1
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert ("SET ROLE veltrix_app;", None) in conn.executed_queries


def test_configure_app_connection_leaves_connection_idle() -> None:
    """Verify configure_app_connection commits transaction and leaves connection IDLE."""
    conn = _MockPgConnection(current_user="veltrix_app_login")
    configure_app_connection(conn)  # type: ignore[arg-type]

    assert conn.current_user == APP_RUNTIME_ROLE
    assert conn.committed == 1
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_configure_app_connection_closes_on_execution_failure() -> None:
    """Verify configure_app_connection closes connection on SQL error."""
    conn = _MockPgConnection(fail_execute_pattern="SET ROLE")

    with pytest.raises(RuntimeError, match="Simulated execution failure"):
        configure_app_connection(conn)  # type: ignore[arg-type]

    assert conn.closed is True


def test_configure_app_connection_closes_on_commit_failure() -> None:
    """Verify configure_app_connection closes connection on commit failure."""
    conn = _MockPgConnection(fail_commit=RuntimeError("Commit failed during configure"))

    with pytest.raises(RuntimeError, match="Commit failed during configure"):
        configure_app_connection(conn)  # type: ignore[arg-type]

    assert conn.closed is True


def test_configure_app_connection_raises_and_closes_if_not_idle() -> None:
    """Verify configure_app_connection fails closed if connection is not left IDLE."""
    conn = _MockPgConnection()
    conn.commit = lambda: None  # type: ignore[method-assign]
    conn.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS

    with pytest.raises(psycopg.ProgrammingError, match="failed to leave connection in IDLE state"):
        configure_app_connection(conn)  # type: ignore[arg-type]

    assert conn.closed is True


def test_reset_app_connection_executes_rollback_and_reset_role() -> None:
    """Verify reset_app_connection rolls back active transaction and runs RESET ALL; SET ROLE."""
    conn = _MockPgConnection(current_user="some_tampered_role")
    conn.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS

    reset_app_connection(conn)  # type: ignore[arg-type]

    # Verify rollback was called for non-IDLE transaction
    assert conn.rolled_back == 1
    assert conn.committed == 1
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE

    # Verify RESET ALL and SET ROLE veltrix_app were executed
    assert ("RESET ALL; SET ROLE veltrix_app;", None) in conn.executed_queries
    assert conn.current_user == APP_RUNTIME_ROLE


def test_reset_app_connection_leaves_connection_idle() -> None:
    """Verify reset_app_connection handles abandoned transaction and commits reset."""
    conn = _MockPgConnection(current_user="tampered_role")
    conn.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS

    reset_app_connection(conn)  # type: ignore[arg-type]

    assert conn.rolled_back == 1
    assert conn.committed == 1
    assert conn.current_user == APP_RUNTIME_ROLE
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_reset_app_connection_closes_on_commit_failure() -> None:
    """Verify reset_app_connection closes connection on commit failure."""
    conn = _MockPgConnection(fail_commit=RuntimeError("Commit failed during reset"))

    with pytest.raises(RuntimeError, match="Commit failed during reset"):
        reset_app_connection(conn)  # type: ignore[arg-type]

    assert conn.closed is True


def test_reset_app_connection_raises_and_closes_if_not_idle() -> None:
    """Verify reset_app_connection fails closed if connection is not left IDLE."""
    conn = _MockPgConnection()
    conn.commit = lambda: None  # type: ignore[method-assign]
    conn.info.transaction_status = psycopg.pq.TransactionStatus.INTRANS

    with pytest.raises(psycopg.ProgrammingError, match="failed to leave connection in IDLE state"):
        reset_app_connection(conn)  # type: ignore[arg-type]

    assert conn.closed is True


def test_connection_never_reusable_after_failed_reset() -> None:
    """Verify connection is marked UNKNOWN on failed reset and cannot be reused by pool."""
    conn = _MockPgConnection(
        current_user="veltrix_app",
        fail_reset=RuntimeError("Hardware disconnect during reset"),
    )

    with pytest.raises(RuntimeError, match="Hardware disconnect during reset"):
        reset_app_connection(conn)  # type: ignore[arg-type]

    # Connection socket is closed and transaction status is UNKNOWN
    assert conn.closed is True
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.UNKNOWN


def test_reset_app_connection_clears_session_settings_and_tenant_guc() -> None:
    """Verify reset_app_connection clears session variables before connection reuse."""
    conn = _MockPgConnection(current_user="veltrix_app")

    # Simulate dirty session state
    conn.execute("SET app.current_org_id = '00000000-0000-0000-0000-000000000001';")
    conn.execute("SET work_mem = '128MB';")

    reset_app_connection(conn)  # type: ignore[arg-type]

    # Connection reset command executed and committed to IDLE
    assert ("RESET ALL; SET ROLE veltrix_app;", None) in conn.executed_queries
    assert conn.current_user == APP_RUNTIME_ROLE
    assert conn.committed == 1
    assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE


def test_reset_app_connection_closes_broken_connection_on_error() -> None:
    """Verify reset_app_connection closes connection before re-raising so the pool discards it."""
    conn = _MockPgConnection(
        current_user="veltrix_app",
        fail_reset=RuntimeError("Connection reset socket failure"),
    )

    with pytest.raises(RuntimeError, match="Connection reset socket failure"):
        reset_app_connection(conn)  # type: ignore[arg-type]

    assert conn.closed is True


def test_org_creation_compensation_preserves_preexisting_directories(tmp_path: Path) -> None:
    """Verify compensation removes only directories created during the failed call."""
    db_file = tmp_path / "test_veltrix.db"
    db = DatabaseManager(db_file)
    db.initialize()

    with db.transaction() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
                full_name TEXT, is_platform_admin INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY, name TEXT, slug TEXT UNIQUE,
                default_currency TEXT DEFAULT 'USD', status TEXT DEFAULT 'ACTIVE',
                created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS organization_memberships (
                id TEXT PRIMARY KEY, user_id TEXT, organization_id TEXT,
                role TEXT, created_at TEXT, updated_at TEXT
            );
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_events (
                id TEXT PRIMARY KEY, organization_id TEXT, user_id TEXT,
                event_type TEXT, details_json TEXT, ip_address TEXT, created_at TEXT
            );
        """)

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)
    audit_repo = AuditRepository(db)

    creator = user_repo.create(
        email="owner@example.com",
        password_hash=hash_password("SecurePass123!"),
        full_name="Org Owner",
    )

    base_data_dir = tmp_path / "storage"
    preexisting_dir = base_data_dir / "organizations" / "preexisting_tenant"
    preexisting_dir.mkdir(parents=True, exist_ok=True)
    sentinel_file = preexisting_dir / "important_data.csv"
    sentinel_file.write_text("critical financial data")

    # Inject failure into audit repo to trigger compensation
    def failing_record_event(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Simulated audit write failure")

    audit_repo.record_event = failing_record_event  # type: ignore[method-assign]

    service = OrganizationService(
        db=db,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=None,  # type: ignore[arg-type]
        audit_repo=audit_repo,
        base_data_dir=base_data_dir,
    )

    with pytest.raises(RuntimeError, match="Simulated audit write failure"):
        service.create_organization(
            creator_user_id=creator.id,
            name="Failed New Corp",
            slug="failed-new-corp",
        )

    # Preexisting directory and its files must remain 100% intact
    assert preexisting_dir.is_dir()
    assert sentinel_file.is_file()
    assert sentinel_file.read_text() == "critical financial data"

    # Only the preexisting tenant folder should exist in organizations/
    org_dirs = [p.name for p in (base_data_dir / "organizations").iterdir()]
    assert org_dirs == ["preexisting_tenant"]


def test_postgres_connection_manager_initializes_with_configure_and_reset() -> None:
    """Verify PostgresConnectionManager passes configure and reset callbacks to pool."""
    captured_kwargs: dict[str, Any] = {}

    def mock_pool_factory(**kwargs: Any) -> Any:
        captured_kwargs.update(kwargs)

        class DummyPool:
            def open(self, **k: Any) -> None:
                pass

            def close(self) -> None:
                pass

            @contextmanager
            def connection(self, **k: Any) -> Generator[Any, None, None]:
                yield _MockPgConnection()

        return DummyPool()

    manager = PostgresConnectionManager(
        database_url="postgresql://veltrix_app_login:pass@localhost:5432/veltrix",
        sslmode="require",
        pool_factory=mock_pool_factory,
    )
    manager.initialize()

    assert captured_kwargs.get("configure") is configure_app_connection
    assert captured_kwargs.get("reset") is reset_app_connection


def test_postgres_connection_manager_transaction_asserts_role_on_checkout() -> None:
    """Verify PostgresConnectionManager.transaction asserts SET ROLE on checkout."""
    conn = _MockPgConnection(current_user="veltrix_app_login")

    def mock_pool_factory(**kwargs: Any) -> Any:
        class DummyPool:
            def open(self, **k: Any) -> None:
                pass

            def close(self) -> None:
                pass

            @contextmanager
            def connection(self, **k: Any) -> Generator[Any, None, None]:
                yield conn

        return DummyPool()

    manager = PostgresConnectionManager(
        database_url="postgresql://veltrix_app_login:pass@localhost:5432/veltrix",
        sslmode="require",
        pool_factory=mock_pool_factory,
    )
    manager.initialize()

    with manager.transaction() as tx:
        assert tx is not None

    # Verify SET ROLE veltrix_app was executed on checkout
    assert ("SET ROLE veltrix_app;", None) in conn.executed_queries
    assert conn.current_user == "veltrix_app"


def test_auth_pool_behavior_unaffected_by_app_pool_remediation() -> None:
    """Verify auth pool continues using configure_auth_connection and reset_auth_connection."""
    auth_conn = _MockPgConnection(current_user="veltrix_auth_login")
    configure_auth_connection(auth_conn)  # type: ignore[arg-type]

    assert auth_conn.current_user == "veltrix_auth"
    assert ("SET ROLE veltrix_auth;", None) in auth_conn.executed_queries

    reset_auth_connection(auth_conn)  # type: ignore[arg-type]
    assert ("RESET ALL; SET ROLE veltrix_auth;", None) in auth_conn.executed_queries
    assert auth_conn.current_user == "veltrix_auth"
