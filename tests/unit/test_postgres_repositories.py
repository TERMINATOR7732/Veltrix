"""Unit, Contract Parity, and Security Tests for PostgreSQL Repositories (PR A3.2.3).

Validates:
1. Mock-based PostgreSQL repository functionality for:
   - PgUserRepository
   - PgOrganizationRepository
   - PgMembershipRepository
   - PgSessionRepository
   - PgAuditRepository
2. Contract parity between SQLite and PostgreSQL repository interfaces.
3. Security boundaries:
   - Credential redaction (password_hash is never exposed on ordinary User objects).
   - Dedicated auth pool isolation for password verifiers and session minting.
   - Mandatory cryptographic challenge assertion for session creation.
   - Caller session proof requirement for revoking all user sessions.
   - Tenant isolation via transaction-local 'app.current_org_id' (set_config with is_local=true).
   - Rejection of PLATFORM_ADMIN as a tenant organization membership role.
   - Non-null organization_id requirement for audit ledger.
   - Transaction rollback on repository error.
4. Static SQL verification confirming parameterized queries and zero SQL string formatting.
"""

from __future__ import annotations

import inspect
import json
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest

from veltrix_daemon.security.models import (
    Organization,
    OrganizationMembership,
    Role,
    Session,
    User,
)
from veltrix_daemon.security.postgres_repositories import (
    PgAuditRepository,
    PgMembershipRepository,
    PgOrganizationRepository,
    PgSessionRepository,
    PgUserRepository,
    normalize_membership_role,
)
from veltrix_daemon.security.repositories import (
    AuditRepository,
    MembershipRepository,
    OrganizationRepository,
    SessionRepository,
    UserRepository,
)


class _MockCursor:
    """Mock cursor recording row operations and query execution."""

    def __init__(self, rowcount: int = 1) -> None:
        self.rowcount = rowcount


class _MockPostgresTransaction:
    """Mock PostgreSQL transaction conforming to DatabaseExecutor protocol."""

    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self._fetchone_results: list[Any] = []
        self._fetchall_results: list[list[Any]] = []
        self.is_active = True

    def queue_fetchone(self, result: Any) -> None:
        self._fetchone_results.append(result)

    def queue_fetchall(self, results: list[Any]) -> None:
        self._fetchall_results.append(results)

    def execute(self, query: str, params: tuple[Any, ...] | None = None) -> _MockCursor:
        self.executed.append((query, params or ()))
        return _MockCursor()

    def fetchone(self, query: str, params: tuple[Any, ...] | None = None) -> Any:
        self.executed.append((query, params or ()))
        if self._fetchone_results:
            return self._fetchone_results.pop(0)
        return None

    def fetchall(self, query: str, params: tuple[Any, ...] | None = None) -> list[Any]:
        self.executed.append((query, params or ()))
        if self._fetchall_results:
            return self._fetchall_results.pop(0)
        return []


class _MockPostgresManager:
    """Mock PostgreSQL connection manager providing explicit transaction context."""

    def __init__(self, tx: _MockPostgresTransaction | None = None) -> None:
        self.tx = tx or _MockPostgresTransaction()
        self.transaction_calls = 0

    @contextmanager
    def transaction(self) -> Generator[_MockPostgresTransaction, None, None]:
        self.transaction_calls += 1
        yield self.tx


# ============================================================================
# 1. PgUserRepository Tests
# ============================================================================


class TestPgUserRepository:
    """Unit tests for PgUserRepository."""

    def test_create_user_redacts_password_hash(self) -> None:
        """Verify user creation returns User with redacted/empty password_hash."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgUserRepository(db=mgr)

        user = repo.create(
            email="Alice@Example.COM ",
            password_hash="secret_argon2id_hash",
            full_name="Alice Smith",
            is_platform_admin=False,
            is_active=True,
        )

        assert isinstance(user, User)
        assert user.email == "alice@example.com"
        assert user.password_hash == ""  # Redacted!
        assert user.full_name == "Alice Smith"
        assert user.is_active is True
        assert len(tx.executed) == 1
        query, params = tx.executed[0]
        assert "INSERT INTO users" in query
        assert params[1] == "alice@example.com"
        assert params[2] == "secret_argon2id_hash"

    def test_get_by_id_found_and_missing(self) -> None:
        """Verify get_by_id returns User with redacted password_hash or None."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgUserRepository(db=mgr)

        user_id = str(uuid.uuid4())
        now = datetime.now(UTC)
        tx.queue_fetchone((user_id, "bob@example.com", "Bob Jones", True, True, now, now))

        user = repo.get_by_id(user_id)
        assert user is not None
        assert user.id == user_id
        assert user.email == "bob@example.com"
        assert user.password_hash == ""  # Redacted
        assert user.is_platform_admin is True

        # Missing user
        tx.queue_fetchone(None)
        missing = repo.get_by_id(str(uuid.uuid4()))
        assert missing is None

    def test_get_by_email_normalizes_case(self) -> None:
        """Verify get_by_email normalizes email to lowercase."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgUserRepository(db=mgr)

        now = datetime.now(UTC)
        tx.queue_fetchone((str(uuid.uuid4()), "carol@example.com", "Carol", False, True, now, now))

        user = repo.get_by_email(" Carol@Example.Com ")
        assert user is not None
        assert user.email == "carol@example.com"
        assert user.password_hash == ""
        _query, params = tx.executed[0]
        assert params[0] == "carol@example.com"

    def test_get_password_verifier_routes_to_auth_provider(self) -> None:
        """Verify verifier lookup executes on dedicated authentication connection."""
        app_tx = _MockPostgresTransaction()
        auth_tx = _MockPostgresTransaction()
        app_mgr = _MockPostgresManager(app_tx)
        auth_mgr = _MockPostgresManager(auth_tx)

        repo = PgUserRepository(db=app_mgr, auth_db=auth_mgr)

        uid = str(uuid.uuid4())
        auth_tx.queue_fetchone((uid, "$argon2id$v=19$hash_value", True))

        result = repo.get_password_verifier("Dave@Example.com")
        assert result is not None
        assert result == (uid, "$argon2id$v=19$hash_value", True)
        assert len(auth_tx.executed) == 1
        assert "veltrix_auth_get_verifier" in auth_tx.executed[0][0]
        assert len(app_tx.executed) == 0  # App connection was not touched

    def test_get_password_verifier_filters_nil_uuid(self) -> None:
        """Verify constant-time dummy hash from SQL is filtered to None."""
        auth_tx = _MockPostgresTransaction()
        auth_mgr = _MockPostgresManager(auth_tx)
        repo = PgUserRepository(db=_MockPostgresManager(), auth_db=auth_mgr)

        auth_tx.queue_fetchone(
            (
                "00000000-0000-0000-0000-000000000000",
                "$argon2id$v=19$dummy_hash",
                False,
            )
        )

        result = repo.get_password_verifier("unknown@example.com")
        assert result is None

    def test_set_active_and_update_password(self) -> None:
        """Verify set_active and update_password execute parameterized statements."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgUserRepository(db=mgr)

        uid = str(uuid.uuid4())
        repo.set_active(uid, False)
        assert "UPDATE users SET is_active = %s" in tx.executed[0][0]
        assert tx.executed[0][1][0] is False

        repo.update_password(uid, "new_hash")
        assert "UPDATE users SET password_hash = %s" in tx.executed[1][0]
        assert tx.executed[1][1][0] == "new_hash"


# ============================================================================
# 2. PgOrganizationRepository Tests
# ============================================================================


class TestPgOrganizationRepository:
    """Unit tests for PgOrganizationRepository."""

    def test_create_and_get_by_id(self) -> None:
        """Verify organization creation and lookup."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgOrganizationRepository(db=mgr)

        org = repo.create(name="Acme Corp", slug="Acme-Corp ", default_currency="EUR")
        assert isinstance(org, Organization)
        assert org.name == "Acme Corp"
        assert org.slug == "acme-corp"
        assert org.default_currency == "EUR"

        now = datetime.now(UTC)
        tx.queue_fetchone((org.id, "Acme Corp", "acme-corp", "EUR", "ACTIVE", now, now))
        fetched = repo.get_by_id(org.id)
        assert fetched is not None
        assert fetched.id == org.id

    def test_get_by_slug_normalizes(self) -> None:
        """Verify get_by_slug normalizes slug to lowercase."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgOrganizationRepository(db=mgr)

        now = datetime.now(UTC)
        tx.queue_fetchone((str(uuid.uuid4()), "Beta", "beta", "USD", "ACTIVE", now, now))
        org = repo.get_by_slug(" BETA ")
        assert org is not None
        assert org.slug == "beta"
        assert tx.executed[0][1][0] == "beta"

    def test_list_for_user_with_session_token_bootstrap(self) -> None:
        """Verify list_for_user uses definer function when session token is supplied."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgOrganizationRepository(db=mgr)

        org_id = str(uuid.uuid4())
        tx.queue_fetchall([(org_id, "Tenant Alpha", "tenant-alpha", "USD")])

        orgs = repo.list_for_user(user_id="user_123", session_token_hash="a" * 64)
        assert len(orgs) == 1
        assert orgs[0].id == org_id
        assert "veltrix_auth_list_user_organizations" in tx.executed[0][0]

    def test_list_for_user_standard_query(self) -> None:
        """Verify list_for_user without token queries standard joined tables."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgOrganizationRepository(db=mgr)

        now = datetime.now(UTC)
        tx.queue_fetchall([(str(uuid.uuid4()), "Org A", "org-a", "USD", "ACTIVE", now, now)])

        orgs = repo.list_for_user(user_id="user_456")
        assert len(orgs) == 1
        assert "JOIN organization_memberships" in tx.executed[0][0]


# ============================================================================
# 3. PgMembershipRepository Tests
# ============================================================================


class TestPgMembershipRepository:
    """Unit tests for PgMembershipRepository."""

    def test_role_normalization_and_platform_admin_rejection(self) -> None:
        """Verify legacy role mapping and strict rejection of PLATFORM_ADMIN."""
        assert normalize_membership_role("OWNER") == Role.ORG_OWNER
        assert normalize_membership_role("ADMIN") == Role.ORG_ADMIN
        assert normalize_membership_role("ANALYST") == Role.FINOPS_ANALYST
        assert normalize_membership_role("VIEWER") == Role.READ_ONLY_VIEWER
        assert normalize_membership_role(Role.ORG_ADMIN) == Role.ORG_ADMIN

        with pytest.raises(ValueError, match="PLATFORM_ADMIN is a user-level platform attribute"):
            normalize_membership_role("PLATFORM_ADMIN")

        with pytest.raises(ValueError, match="PLATFORM_ADMIN is a user-level platform attribute"):
            normalize_membership_role(Role.PLATFORM_ADMIN)

        with pytest.raises(ValueError, match="Unknown or invalid"):
            normalize_membership_role("INVALID_ROLE")

    def test_add_member_sets_transaction_local_org_id(self) -> None:
        """Verify add_member sets transaction-local app.current_org_id before mutation."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgMembershipRepository(db=mgr)

        uid = str(uuid.uuid4())
        oid = str(uuid.uuid4())
        mem = repo.add_member(user_id=uid, organization_id=oid, role=Role.FINOPS_ANALYST)

        assert isinstance(mem, OrganizationMembership)
        assert mem.role == Role.FINOPS_ANALYST
        assert len(tx.executed) == 2
        # First statement sets app.current_org_id with is_local=true
        assert "SELECT set_config('app.current_org_id', %s, true);" in tx.executed[0][0]
        assert tx.executed[0][1] == (oid,)
        # Second statement executes INSERT
        assert "INSERT INTO organization_memberships" in tx.executed[1][0]

    def test_get_membership_with_session_token(self) -> None:
        """Verify get_membership with session token uses veltrix_auth_verify_membership."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgMembershipRepository(db=mgr)

        mid = str(uuid.uuid4())
        uid = str(uuid.uuid4())
        oid = str(uuid.uuid4())
        now = datetime.now(UTC)
        tx.queue_fetchone((mid, uid, oid, "ORG_ADMIN", now, now))

        membership = repo.get_membership(
            user_id=uid, organization_id=oid, session_token_hash="b" * 64
        )
        assert membership is not None
        assert membership.role == Role.ORG_ADMIN
        assert "veltrix_auth_verify_membership" in tx.executed[0][0]

    def test_list_members_redacts_user_password_hash(self) -> None:
        """Verify list_members returns User objects with redacted password_hash."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgMembershipRepository(db=mgr)

        mid = str(uuid.uuid4())
        uid = str(uuid.uuid4())
        oid = str(uuid.uuid4())
        now = datetime.now(UTC)
        tx.queue_fetchall(
            [
                (
                    mid,
                    uid,
                    oid,
                    "FINOPS_ANALYST",
                    now,
                    now,
                    "analyst@test.com",
                    "Analyst",
                    False,
                    True,
                    now,
                    now,
                )
            ]
        )

        members = repo.list_members(organization_id=oid)
        assert len(members) == 1
        membership, user = members[0]
        assert membership.role == Role.FINOPS_ANALYST
        assert user.email == "analyst@test.com"
        assert user.password_hash == ""  # Redacted!
        assert "SELECT set_config('app.current_org_id', %s, true);" in tx.executed[0][0]

    def test_update_role_and_remove_member(self) -> None:
        """Verify role update and member removal enforce transaction-local tenant context."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgMembershipRepository(db=mgr)

        uid = str(uuid.uuid4())
        oid = str(uuid.uuid4())
        repo.update_role(uid, oid, Role.AUDITOR)
        assert "UPDATE organization_memberships" in tx.executed[1][0]
        assert tx.executed[1][1][0] == "AUDITOR"

        with pytest.raises(ValueError, match="PLATFORM_ADMIN"):
            repo.update_role(uid, oid, Role.PLATFORM_ADMIN)

        repo.remove_member(uid, oid)
        assert "DELETE FROM organization_memberships" in tx.executed[3][0]


# ============================================================================
# 4. PgSessionRepository Tests
# ============================================================================


class TestPgSessionRepository:
    """Unit tests for PgSessionRepository."""

    def test_compute_auth_assertion_deterministic(self) -> None:
        """Verify HMAC-SHA256 assertion matches V005 specification."""
        challenge_id = "c0000000-0000-0000-0000-000000000001"
        user_id = "u0000000-0000-0000-0000-000000000001"
        nonce = "1" * 64
        token_hash = "2" * 64
        org_id = "o0000000-0000-0000-0000-000000000001"
        secret = "3" * 64

        assertion = PgSessionRepository.compute_auth_assertion(
            challenge_id, user_id, nonce, token_hash, org_id, secret
        )
        assert isinstance(assertion, str)
        assert len(assertion) == 64

        # Same inputs produce identical assertion
        assert assertion == PgSessionRepository.compute_auth_assertion(
            challenge_id, user_id, nonce, token_hash, org_id, secret
        )

        # Assertion changes with any modified field
        assert assertion != PgSessionRepository.compute_auth_assertion(
            challenge_id, user_id, nonce, "4" * 64, org_id, secret
        )

    def test_request_challenge_on_auth_provider(self) -> None:
        """Verify request_challenge invokes veltrix_auth_challenge_request."""
        auth_tx = _MockPostgresTransaction()
        auth_mgr = _MockPostgresManager(auth_tx)
        repo = PgSessionRepository(auth_db=auth_mgr)

        cid = str(uuid.uuid4())
        uid = str(uuid.uuid4())
        now = datetime.now(UTC)
        auth_tx.queue_fetchone((cid, uid, "n" * 64, "s" * 64, now))

        res = repo.request_challenge("test@example.com")
        assert res[0] == cid
        assert res[1] == uid
        assert "veltrix_auth_challenge_request" in auth_tx.executed[0][0]

    def test_create_session_requires_challenge_and_assertion(self) -> None:
        """Verify create_session strictly refuses to mint session without challenge & assertion."""
        auth_tx = _MockPostgresTransaction()
        auth_mgr = _MockPostgresManager(auth_tx)
        repo = PgSessionRepository(auth_db=auth_mgr)

        token_hash = "f" * 64
        user_id = str(uuid.uuid4())
        org_id = str(uuid.uuid4())
        expires = (datetime.now(UTC)).isoformat()

        # Missing challenge & assertion fails closed
        with pytest.raises(PermissionError, match="Direct session minting without cryptographic"):
            repo.create_session(token_hash, user_id, org_id, expires)

        # Successful creation with assertion
        auth_tx.queue_fetchone((True,))
        session = repo.create_session(
            token_hash,
            user_id,
            org_id,
            expires,
            challenge_id=str(uuid.uuid4()),
            auth_assertion="a" * 64,
        )
        assert isinstance(session, Session)
        assert session.id == token_hash
        assert "veltrix_session_create" in auth_tx.executed[0][0]

    def test_get_active_session_and_touch(self) -> None:
        """Verify session resolution and touch via V005 functions."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgSessionRepository(auth_db=mgr)

        token_hash = "e" * 64
        uid = str(uuid.uuid4())
        oid = str(uuid.uuid4())
        now = datetime.now(UTC)
        tx.queue_fetchone((token_hash, uid, False, oid, now, now, now))

        session = repo.get_active_session(token_hash)
        assert session is not None
        assert session.id == token_hash
        assert session.user_id == uid
        assert "veltrix_auth_resolve_session" in tx.executed[0][0]

        # Touch session
        repo.touch_session(token_hash, now.isoformat(), now.isoformat())
        assert "veltrix_session_touch" in tx.executed[1][0]

    def test_rotate_and_revoke_session(self) -> None:
        """Verify rotate and revoke session operations."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgSessionRepository(auth_db=mgr)

        old_h = "a" * 64
        new_h = "b" * 64
        repo.rotate_session_token(old_h, new_h, new_org_id=str(uuid.uuid4()))
        assert "veltrix_session_rotate" in tx.executed[0][0]

        repo.revoke_session(new_h)
        assert "veltrix_session_revoke" in tx.executed[1][0]

    def test_revoke_all_user_sessions_requires_caller_token(self) -> None:
        """Verify revoke_all_user_sessions requires caller session proof."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgSessionRepository(auth_db=mgr)

        uid = str(uuid.uuid4())
        with pytest.raises(PermissionError, match="requires an authenticated caller session token"):
            repo.revoke_all_user_sessions(uid)

        tx.queue_fetchone((3,))
        count = repo.revoke_all_user_sessions(uid, caller_session_token_hash="c" * 64)
        assert count == 3
        assert "veltrix_session_revoke_all_for_user" in tx.executed[0][0]


# ============================================================================
# 5. PgAuditRepository Tests
# ============================================================================


class TestPgAuditRepository:
    """Unit tests for PgAuditRepository."""

    def test_record_event_requires_organization_id(self) -> None:
        """Verify audit record fails closed if organization_id is None."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgAuditRepository(db=mgr)

        with pytest.raises(
            ValueError, match="audit_ledger requires a valid non-null organization_id"
        ):
            repo.record_event(
                event_type="AUTH_LOGIN", details={"user": "test"}, organization_id=None
            )

    def test_record_event_sets_tenant_context_and_computes_hash(self) -> None:
        """Verify record_event sets app.current_org_id and appends to audit_ledger."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgAuditRepository(db=mgr)

        oid = str(uuid.uuid4())
        uid = str(uuid.uuid4())
        eid = repo.record_event(
            event_type="AUTH_LOGIN_SUCCESS",
            details={"ip": "127.0.0.1"},
            organization_id=oid,
            user_id=uid,
        )

        assert isinstance(eid, str)
        assert len(tx.executed) == 2
        assert "SELECT set_config('app.current_org_id', %s, true);" in tx.executed[0][0]
        assert tx.executed[0][1] == (oid,)
        assert "INSERT INTO audit_ledger" in tx.executed[1][0]
        # Check event_hash parameter exists
        params = tx.executed[1][1]
        assert len(params[5]) == 64  # SHA-256 hex digest

    def test_list_events_requires_org_id_and_returns_dicts(self) -> None:
        """Verify list_events returns parsed audit entries scoped to organization."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgAuditRepository(db=mgr)

        with pytest.raises(ValueError, match="audit_ledger listing requires organization_id"):
            repo.list_events(organization_id=None)

        oid = str(uuid.uuid4())
        eid = str(uuid.uuid4())
        uid = str(uuid.uuid4())
        now = datetime.now(UTC)
        tx.queue_fetchall(
            [
                (
                    eid,
                    oid,
                    uid,
                    "USER_LOGIN",
                    json.dumps({"action": "ok"}),
                    "hash123",
                    "127.0.0.1",
                    now,
                )
            ]
        )

        events = repo.list_events(organization_id=oid, limit=10)
        assert len(events) == 1
        entry = events[0]
        assert entry["id"] == eid
        assert entry["organization_id"] == oid
        assert entry["user_id"] == uid
        assert entry["details"] == {"action": "ok"}
        assert entry["event_hash"] == "hash123"


# ============================================================================
# 6. SQLite / PostgreSQL Contract Parity Tests
# ============================================================================


class TestRepositoryContractParity:
    """Verifies that SQLite and PostgreSQL repositories share identical public contracts."""

    def test_user_repository_methods_parity(self) -> None:
        sqlite_methods = {m for m in dir(UserRepository) if not m.startswith("_")}
        pg_methods = {m for m in dir(PgUserRepository) if not m.startswith("_")}
        # All SQLite public methods must exist on PostgreSQL repository
        assert sqlite_methods.issubset(pg_methods)

    def test_organization_repository_methods_parity(self) -> None:
        sqlite_methods = {m for m in dir(OrganizationRepository) if not m.startswith("_")}
        pg_methods = {m for m in dir(PgOrganizationRepository) if not m.startswith("_")}
        assert sqlite_methods.issubset(pg_methods)

    def test_membership_repository_methods_parity(self) -> None:
        sqlite_methods = {m for m in dir(MembershipRepository) if not m.startswith("_")}
        pg_methods = {m for m in dir(PgMembershipRepository) if not m.startswith("_")}
        assert sqlite_methods.issubset(pg_methods)

    def test_session_repository_methods_parity(self) -> None:
        sqlite_methods = {m for m in dir(SessionRepository) if not m.startswith("_")}
        pg_methods = {m for m in dir(PgSessionRepository) if not m.startswith("_")}
        assert sqlite_methods.issubset(pg_methods)

    def test_audit_repository_methods_parity(self) -> None:
        sqlite_methods = {m for m in dir(AuditRepository) if not m.startswith("_")}
        pg_methods = {m for m in dir(PgAuditRepository) if not m.startswith("_")}
        assert sqlite_methods.issubset(pg_methods)


# ============================================================================
# 7. Security & Parameterization Invariant Tests
# ============================================================================


class TestSecurityInvariants:
    """Adversarial and security boundary validation tests."""

    def test_all_postgres_queries_use_parameterized_placeholders(self) -> None:
        """Inspect source of all repositories ensuring zero f-strings or format() in SQL."""
        for repo_cls in [
            PgUserRepository,
            PgOrganizationRepository,
            PgMembershipRepository,
            PgSessionRepository,
            PgAuditRepository,
        ]:
            src = inspect.getsource(repo_cls)
            # Ensure no % string formatting or .format() in SQL calls
            for line in src.splitlines():
                if "tx.execute(" in line or "tx.fetchone(" in line or "tx.fetchall(" in line:
                    assert ".format(" not in line
                    assert " % " not in line

    def test_transaction_local_org_setting_uses_is_local_true(self) -> None:
        """Verify that every occurrence of set_config uses is_local=true."""
        for repo_cls in [
            PgMembershipRepository,
            PgAuditRepository,
        ]:
            src = inspect.getsource(repo_cls)
            for line in src.splitlines():
                if "set_config" in line:
                    assert "true" in line, f"Found non-local set_config: {line}"

    def test_session_repository_has_zero_direct_table_access(self) -> None:
        """Verify PgSessionRepository accesses sessions strictly via SECURITY DEFINER functions."""
        src = inspect.getsource(PgSessionRepository)
        # Direct SQL queries on public.sessions table must NOT be present
        for line in src.splitlines():
            clean = line.strip().upper()
            if "FROM SESSIONS" in clean or "INTO SESSIONS" in clean or "UPDATE SESSIONS" in clean:
                pytest.fail(f"Direct SQL on sessions table detected: {line}")
        # Must only call approved functions
        assert "veltrix_auth_resolve_session" in src
        assert "veltrix_session_create" in src
        assert "veltrix_session_touch" in src
        assert "veltrix_session_rotate" in src
        assert "veltrix_session_revoke" in src
        assert "veltrix_session_revoke_all_for_user" in src

    def test_audit_repository_is_strictly_append_only(self) -> None:
        """Verify PgAuditRepository has no UPDATE or DELETE methods."""
        audit_methods = {m for m in dir(PgAuditRepository) if not m.startswith("_")}
        assert "update_event" not in audit_methods
        assert "delete_event" not in audit_methods
        assert "remove_event" not in audit_methods
        assert "clear_events" not in audit_methods
        # Only record_event and list_events are exposed
        assert audit_methods == {"record_event", "list_events"}

    def test_membership_repository_rejects_platform_admin_mutations(self) -> None:
        """Verify PLATFORM_ADMIN cannot be assigned or updated as tenant role."""
        tx = _MockPostgresTransaction()
        mgr = _MockPostgresManager(tx)
        repo = PgMembershipRepository(db=mgr)

        with pytest.raises(ValueError, match="PLATFORM_ADMIN"):
            repo.add_member("u1", "o1", Role.PLATFORM_ADMIN)

        with pytest.raises(ValueError, match="PLATFORM_ADMIN"):
            repo.update_role("u1", "o1", Role.PLATFORM_ADMIN)


# ============================================================================
# 8. Real SQLite Parity Verification
# ============================================================================


class TestRealSqliteParity:
    """Verifies behavioral and return model parity between SQLite and Pg adapters."""

    def test_user_parity_with_real_sqlite(self, tmp_path: Any) -> None:
        from veltrix_daemon.storage.db import DatabaseManager
        from veltrix_daemon.storage.migration import run_migrations

        db = DatabaseManager(str(tmp_path / "sqlite_parity.db"))
        run_migrations(db)

        sqlite_repo = UserRepository(db)
        pg_tx = _MockPostgresTransaction()
        pg_mgr = _MockPostgresManager(pg_tx)
        pg_repo = PgUserRepository(db=pg_mgr)

        # 1. Create
        sql_u = sqlite_repo.create(
            email="test@parity.com",
            password_hash="secret_hash",
            full_name="Parity User",
        )
        pg_u = pg_repo.create(
            email="test@parity.com",
            password_hash="secret_hash",
            full_name="Parity User",
        )

        assert type(sql_u) is type(pg_u)
        assert set(sql_u.model_dump().keys()) == set(pg_u.model_dump().keys())
        assert pg_u.password_hash == ""  # Redacted on PG adapter

        # 2. Missing lookup parity
        assert sqlite_repo.get_by_id(str(uuid.uuid4())) is None
        pg_tx.queue_fetchone(None)
        assert pg_repo.get_by_id(str(uuid.uuid4())) is None

        assert sqlite_repo.get_by_email("unknown@parity.com") is None
        pg_tx.queue_fetchone(None)
        assert pg_repo.get_by_email("unknown@parity.com") is None

    def test_org_parity_with_real_sqlite(self, tmp_path: Any) -> None:
        from veltrix_daemon.storage.db import DatabaseManager
        from veltrix_daemon.storage.migration import run_migrations

        db = DatabaseManager(str(tmp_path / "sqlite_org_parity.db"))
        run_migrations(db)

        sqlite_repo = OrganizationRepository(db)
        pg_tx = _MockPostgresTransaction()
        pg_mgr = _MockPostgresManager(pg_tx)
        pg_repo = PgOrganizationRepository(db=pg_mgr)

        sql_org = sqlite_repo.create(name="Parity Org", slug="parity-org")
        pg_org = pg_repo.create(name="Parity Org", slug="parity-org")

        assert type(sql_org) is type(pg_org)
        assert set(sql_org.model_dump().keys()) == set(pg_org.model_dump().keys())
        assert sql_org.slug == pg_org.slug

        assert sqlite_repo.get_by_slug("non-existent") is None
        pg_tx.queue_fetchone(None)
        assert pg_repo.get_by_slug("non-existent") is None

    def test_membership_parity_with_real_sqlite(self, tmp_path: Any) -> None:
        from veltrix_daemon.storage.db import DatabaseManager
        from veltrix_daemon.storage.migration import run_migrations

        db = DatabaseManager(str(tmp_path / "sqlite_mem_parity.db"))
        run_migrations(db)

        user_repo = UserRepository(db)
        org_repo = OrganizationRepository(db)
        u = user_repo.create(email="u@test.com", password_hash="h", full_name="U")
        o = org_repo.create(name="O", slug="o")

        sqlite_repo = MembershipRepository(db)
        pg_tx = _MockPostgresTransaction()
        pg_mgr = _MockPostgresManager(pg_tx)
        pg_repo = PgMembershipRepository(db=pg_mgr)

        sql_mem = sqlite_repo.add_member(u.id, o.id, Role.ORG_OWNER)
        pg_mem = pg_repo.add_member(u.id, o.id, Role.ORG_OWNER)

        assert type(sql_mem) is type(pg_mem)
        assert set(sql_mem.model_dump().keys()) == set(pg_mem.model_dump().keys())
        assert sql_mem.role == pg_mem.role == Role.ORG_OWNER

    def test_audit_parity_with_real_sqlite(self, tmp_path: Any) -> None:
        from veltrix_daemon.storage.db import DatabaseManager
        from veltrix_daemon.storage.migration import run_migrations

        db = DatabaseManager(str(tmp_path / "sqlite_audit_parity.db"))
        run_migrations(db)

        sqlite_repo = AuditRepository(db)
        pg_tx = _MockPostgresTransaction()
        pg_mgr = _MockPostgresManager(pg_tx)
        pg_repo = PgAuditRepository(db=pg_mgr)

        org_repo = OrganizationRepository(db)
        org = org_repo.create(name="Audit Org", slug="audit-org")
        oid = org.id
        sql_eid = sqlite_repo.record_event("TEST_EVENT", {"k": "v"}, organization_id=oid)
        pg_eid = pg_repo.record_event("TEST_EVENT", {"k": "v"}, organization_id=oid)

        assert isinstance(sql_eid, str)
        assert isinstance(pg_eid, str)
