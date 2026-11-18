"""Unit Tests for Veltrix Session Lifecycle and Token Security (MS-02).

Validates:
- SHA-256 token hashing at rest (no plaintext tokens stored).
- Session creation, active retrieval, and activity touching.
- Idle timeout expiration.
- Absolute lifetime expiration.
- Single session revocation and bulk user session revocation.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from veltrix_daemon.security.crypto import hash_password, hash_session_token
from veltrix_daemon.security.models import Role
from veltrix_daemon.security.repositories import (
    AuditRepository,
    MembershipRepository,
    OrganizationRepository,
    SessionRepository,
    UserRepository,
)
from veltrix_daemon.security.services import (
    AuthenticationRequiredError,
    AuthService,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


@pytest.fixture
def test_db(tmp_path: Path) -> DatabaseManager:
    """Initialize a temporary SQLite database and run schema migrations."""
    db_path = tmp_path / "test_session.db"
    db = DatabaseManager(str(db_path))
    run_migrations(db)
    return db


@pytest.fixture
def repos(
    test_db: DatabaseManager,
) -> tuple[
    UserRepository,
    OrganizationRepository,
    MembershipRepository,
    SessionRepository,
    AuditRepository,
]:
    """Provide initialized repositories on the test database."""
    return (
        UserRepository(test_db),
        OrganizationRepository(test_db),
        MembershipRepository(test_db),
        SessionRepository(test_db),
        AuditRepository(test_db),
    )


def test_session_stored_hashed_at_rest(
    test_db: DatabaseManager,
    repos: tuple[
        UserRepository,
        OrganizationRepository,
        MembershipRepository,
        SessionRepository,
        AuditRepository,
    ],
) -> None:
    """Verify raw session tokens are never stored in plaintext in the database."""
    user_repo, org_repo, membership_repo, session_repo, _ = repos

    # Create test user and org
    user = user_repo.create(
        email="session_user@example.com",
        password_hash=hash_password("ComplexPass123!"),
        full_name="Session Tester",
    )
    org = org_repo.create(name="Session Org", slug="session-org")
    membership_repo.add_member(user.id, org.id, Role.FINOPS_ANALYST)

    raw_token = "ultra_confidential_raw_session_token_xyz_999"
    token_hash = hash_session_token(raw_token)
    expires_at = (datetime.now(UTC) + timedelta(hours=8)).isoformat()

    session_repo.create_session(
        token_hash=token_hash,
        user_id=user.id,
        active_org_id=org.id,
        expires_at=expires_at,
        ip_address="127.0.0.1",
        user_agent="pytest-client",
    )

    # Inspect raw SQLite database directly
    with test_db.connection() as conn:
        cursor = conn.execute(
            "SELECT id, user_id, ip_address FROM sessions WHERE id = ?;",
            (token_hash,),
        )
        row = cursor.fetchone()
        assert row is not None
        assert row["id"] == token_hash
        assert row["user_id"] == user.id

        # Verify raw plaintext token is nowhere in the table
        cursor_all = conn.execute("SELECT id FROM sessions;")
        for record in cursor_all.fetchall():
            assert raw_token not in record["id"]


def test_session_idle_expiration(
    test_db: DatabaseManager,
    repos: tuple[
        UserRepository,
        OrganizationRepository,
        MembershipRepository,
        SessionRepository,
        AuditRepository,
    ],
    tmp_path: Path,
) -> None:
    """Verify session is invalid when past expiration timestamp."""
    user_repo, org_repo, membership_repo, session_repo, audit_repo = repos

    user = user_repo.create(
        email="idle_user@example.com",
        password_hash=hash_password("ComplexPass123!"),
        full_name="Idle Tester",
    )
    org = org_repo.create(name="Idle Org", slug="idle-org")
    membership_repo.add_member(user.id, org.id, Role.FINOPS_ANALYST)

    auth_service = AuthService(
        db=test_db,
        user_repo=user_repo,
        org_repo=org_repo,
        membership_repo=membership_repo,
        session_repo=session_repo,
        audit_repo=audit_repo,
        data_dir=tmp_path / "data",
    )

    raw_token, _, _, _, _ = auth_service.login("idle_user@example.com", "ComplexPass123!")

    # Verify session is initially valid
    session, _, _, _, _ = auth_service.authenticate_session(raw_token)
    assert session is not None

    # Artificially expire the session in SQLite
    token_hash = hash_session_token(raw_token)
    past_iso = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    with test_db.transaction() as conn:
        conn.execute("UPDATE sessions SET expires_at = ? WHERE id = ?;", (past_iso, token_hash))

    # Authenticate should now raise AuthenticationRequiredError
    with pytest.raises(AuthenticationRequiredError, match="Session expired, revoked, or invalid"):
        auth_service.authenticate_session(raw_token)


def test_session_absolute_lifetime_expiration(
    test_db: DatabaseManager,
    repos: tuple[
        UserRepository,
        OrganizationRepository,
        MembershipRepository,
        SessionRepository,
        AuditRepository,
    ],
    tmp_path: Path,
) -> None:
    """Verify session is rejected when exceeding maximum absolute lifetime (24 hours)."""
    user_repo, org_repo, membership_repo, session_repo, audit_repo = repos

    user = user_repo.create(
        email="abs_user@example.com",
        password_hash=hash_password("ComplexPass123!"),
        full_name="Absolute Tester",
    )
    org = org_repo.create(name="Abs Org", slug="abs-org")
    membership_repo.add_member(user.id, org.id, Role.FINOPS_ANALYST)

    auth_service = AuthService(
        db=test_db,
        user_repo=user_repo,
        org_repo=org_repo,
        membership_repo=membership_repo,
        session_repo=session_repo,
        audit_repo=audit_repo,
        data_dir=tmp_path / "data",
        max_lifetime_hours=24,
    )

    raw_token, _, _, _, _ = auth_service.login("abs_user@example.com", "ComplexPass123!")

    # Simulate session created 25 hours ago, but with recent expires_at
    token_hash = hash_session_token(raw_token)
    ancient_created = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    future_expires = (datetime.now(UTC) + timedelta(hours=2)).isoformat()

    with test_db.transaction() as conn:
        conn.execute(
            "UPDATE sessions SET created_at = ?, expires_at = ? WHERE id = ?;",
            (ancient_created, future_expires, token_hash),
        )

    # Even though expires_at is future, absolute 24-hour limit must revoke it
    with pytest.raises(AuthenticationRequiredError, match="Session absolute lifetime exceeded"):
        auth_service.authenticate_session(raw_token)

    # Verify session was marked revoked in database
    with test_db.connection() as conn:
        cur = conn.execute("SELECT is_revoked FROM sessions WHERE id = ?;", (token_hash,))
        assert cur.fetchone()["is_revoked"] == 1


def test_session_revocation(
    test_db: DatabaseManager,
    repos: tuple[
        UserRepository,
        OrganizationRepository,
        MembershipRepository,
        SessionRepository,
        AuditRepository,
    ],
    tmp_path: Path,
) -> None:
    """Verify explicit session revocation invalidates token immediately."""
    user_repo, org_repo, membership_repo, session_repo, audit_repo = repos

    user = user_repo.create(
        email="revoke_user@example.com",
        password_hash=hash_password("ComplexPass123!"),
        full_name="Revoke Tester",
    )
    org = org_repo.create(name="Revoke Org", slug="revoke-org")
    membership_repo.add_member(user.id, org.id, Role.FINOPS_ANALYST)

    auth_service = AuthService(
        db=test_db,
        user_repo=user_repo,
        org_repo=org_repo,
        membership_repo=membership_repo,
        session_repo=session_repo,
        audit_repo=audit_repo,
        data_dir=tmp_path / "data",
    )

    raw_token, _, _, _, _ = auth_service.login("revoke_user@example.com", "ComplexPass123!")
    assert auth_service.authenticate_session(raw_token) is not None

    # Revoke session (logout)
    auth_service.logout(raw_token)

    # Subsequent auth must fail
    with pytest.raises(AuthenticationRequiredError, match="Session expired, revoked, or invalid"):
        auth_service.authenticate_session(raw_token)


def test_revoke_all_user_sessions(
    test_db: DatabaseManager,
    repos: tuple[
        UserRepository,
        OrganizationRepository,
        MembershipRepository,
        SessionRepository,
        AuditRepository,
    ],
    tmp_path: Path,
) -> None:
    """Verify revoking all sessions for a user invalidates multiple active tokens."""
    user_repo, org_repo, membership_repo, session_repo, audit_repo = repos

    user = user_repo.create(
        email="multi_user@example.com",
        password_hash=hash_password("ComplexPass123!"),
        full_name="Multi Tester",
    )
    org = org_repo.create(name="Multi Org", slug="multi-org")
    membership_repo.add_member(user.id, org.id, Role.FINOPS_ANALYST)

    auth_service = AuthService(
        db=test_db,
        user_repo=user_repo,
        org_repo=org_repo,
        membership_repo=membership_repo,
        session_repo=session_repo,
        audit_repo=audit_repo,
        data_dir=tmp_path / "data",
    )

    # Establish two independent sessions (e.g. Desktop and Laptop)
    token1, _, _, _, _ = auth_service.login("multi_user@example.com", "ComplexPass123!")
    token2, _, _, _, _ = auth_service.login("multi_user@example.com", "ComplexPass123!")

    assert auth_service.authenticate_session(token1) is not None
    assert auth_service.authenticate_session(token2) is not None

    # Revoke all sessions for this user (e.g. after password reset)
    session_repo.revoke_all_user_sessions(user.id)

    with pytest.raises(AuthenticationRequiredError):
        auth_service.authenticate_session(token1)
    with pytest.raises(AuthenticationRequiredError):
        auth_service.authenticate_session(token2)
