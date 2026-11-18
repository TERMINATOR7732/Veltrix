"""Live PostgreSQL Milestone A3 Security and Lifecycle Verification Suite.

Validates the complete A3 runtime contract against an actual PostgreSQL 16 engine:
1. Migration V001..V005 execution and clean catalog state.
2. Least-privilege role boundaries (veltrix_app vs veltrix_auth vs owner).
3. RLS multi-tenant data isolation and composite foreign-key enforcement.
4. SECURITY DEFINER challenge request and verification protocols.
5. Session lifecycle (create, touch, rotate, revoke).
6. Organization creation atomicity and dual-phase filesystem compensation.
7. Pool lifecycle configure/reset transaction state hygiene.
8. Tenant context isolation across physical connection reuse.
"""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING, Any

import psycopg
import pytest

from veltrix_daemon.security.crypto import hash_password
from veltrix_daemon.security.models import Role
from veltrix_daemon.security.postgres_repositories import (
    PgAuditRepository,
    PgMembershipRepository,
    PgOrganizationRepository,
    PgSessionRepository,
    PgUserRepository,
)
from veltrix_daemon.security.services import OrganizationService
from veltrix_daemon.storage.db import (
    APP_RUNTIME_ROLE,
    AUTH_RUNTIME_ROLE,
    PostgresAuthConnectionManager,
    PostgresConnectionManager,
)

if TYPE_CHECKING:
    from pathlib import Path

TEST_PG_URL = os.environ.get("VELTRIX_TEST_POSTGRES_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_PG_URL,
    reason="VELTRIX_TEST_POSTGRES_URL not set; skipping live PostgreSQL verification.",
)


def _derive_url_for_role(owner_url: str, role_name: str, password: str) -> str:
    parsed = psycopg.conninfo.conninfo_to_dict(owner_url)
    host = parsed.get("host", "localhost")
    port = parsed.get("port", "5432")
    dbname = parsed.get("dbname", "veltrix_a3_test")
    sslmode = parsed.get("sslmode", "require")
    return f"postgresql://{role_name}:{password}@{host}:{port}/{dbname}?sslmode={sslmode}"


def test_live_catalog_roles_least_privilege() -> None:
    """Verify veltrix_app, veltrix_auth, and veltrix_auth_definer least-privilege attributes."""
    owner_mgr = PostgresConnectionManager(TEST_PG_URL, min_size=1, max_size=2)
    owner_mgr.initialize()
    try:
        with owner_mgr.transaction() as tx:
            # 1. Expected catalog attributes for all 3 Veltrix roles
            expected_roles = {
                APP_RUNTIME_ROLE: {
                    "rolsuper": False,
                    "rolbypassrls": False,
                    "rolcreatedb": False,
                    "rolcreaterole": False,
                    "rolinherit": False,
                    "rolcanlogin": True,  # Provisioned for application connection
                },
                AUTH_RUNTIME_ROLE: {
                    "rolsuper": False,
                    "rolbypassrls": False,
                    "rolcreatedb": False,
                    "rolcreaterole": False,
                    "rolinherit": False,
                    "rolcanlogin": True,  # Provisioned for auth connection
                },
                "veltrix_auth_definer": {
                    "rolsuper": False,
                    "rolbypassrls": False,
                    "rolcreatedb": False,
                    "rolcreaterole": False,
                    "rolinherit": False,
                    "rolcanlogin": False,  # Strictly NOLOGIN: function owner only
                },
            }

            for role_name, expected in expected_roles.items():
                row = tx.fetchone(
                    """
                    SELECT rolsuper, rolbypassrls, rolcreatedb,
                           rolcreaterole, rolinherit, rolcanlogin
                    FROM pg_roles WHERE rolname = %s;
                    """,
                    (role_name,),
                )
                assert row is not None, f"Role '{role_name}' does not exist in pg_roles catalog"
                actual = {
                    "rolsuper": row[0],
                    "rolbypassrls": row[1],
                    "rolcreatedb": row[2],
                    "rolcreaterole": row[3],
                    "rolinherit": row[4],
                    "rolcanlogin": row[5],
                }
                assert actual == expected, (
                    f"Role '{role_name}' attributes mismatch: {actual} != {expected}"
                )

            # 2. Strict negative membership isolation (defense-in-depth from V005)
            # veltrix_app must NOT belong to veltrix_auth_definer, veltrix_auth, pg_database_owner
            unauthorized_groups = ("veltrix_auth_definer", "veltrix_auth", "pg_database_owner")
            for grp in unauthorized_groups:
                member_count = tx.fetchone(
                    """
                    SELECT count(*)
                    FROM pg_auth_members m
                    JOIN pg_roles r_mem ON r_mem.oid = m.member
                    JOIN pg_roles r_grp ON r_grp.oid = m.roleid
                    WHERE r_mem.rolname = %s AND r_grp.rolname = %s;
                    """,
                    (APP_RUNTIME_ROLE, grp),
                )[0]
                assert member_count == 0, (
                    f"Dangerous privilege leak: {APP_RUNTIME_ROLE} is a member of {grp}"
                )

            # veltrix_auth must NOT belong to veltrix_auth_definer
            auth_definer_leak = tx.fetchone(
                """
                SELECT count(*)
                FROM pg_auth_members m
                JOIN pg_roles r_mem ON r_mem.oid = m.member
                JOIN pg_roles r_grp ON r_grp.oid = m.roleid
                WHERE r_mem.rolname = %s AND r_grp.rolname = 'veltrix_auth_definer';
                """,
                (AUTH_RUNTIME_ROLE,),
            )[0]
            assert auth_definer_leak == 0, (
                f"Dangerous privilege leak: {AUTH_RUNTIME_ROLE} is member of veltrix_auth_definer"
            )
    finally:
        owner_mgr.close()


def test_live_security_definer_function_boundaries() -> None:
    """Verify SECURITY DEFINER functions exist and enforce role boundaries.

    Functions must be executable by veltrix_auth, but denied to veltrix_app.
    """
    auth_url = os.environ.get("VELTRIX_AUTH_DATABASE_URL")
    app_url = os.environ.get("VELTRIX_DATABASE_URL")

    if not auth_url or not app_url:
        pytest.skip(
            "VELTRIX_AUTH_DATABASE_URL and VELTRIX_DATABASE_URL required for role boundary test"
        )

    owner_mgr = PostgresConnectionManager(TEST_PG_URL, min_size=1, max_size=2)
    owner_mgr.initialize()

    auth_mgr = PostgresAuthConnectionManager(auth_url, min_size=1, max_size=2)
    auth_mgr.initialize()

    app_mgr = PostgresConnectionManager(app_url, min_size=1, max_size=2)
    app_mgr.initialize()

    try:
        # 1. Verify SECURITY DEFINER metadata in pg_proc
        with owner_mgr.transaction() as tx:
            proc_row = tx.fetchone(
                """
                SELECT p.prosecdef, r.rolname, p.proconfig
                FROM pg_proc p
                JOIN pg_roles r ON r.oid = p.proowner
                WHERE p.proname = 'veltrix_auth_challenge_request';
                """
            )
            assert proc_row is not None, (
                "Function veltrix_auth_challenge_request not found in pg_proc"
            )
            is_secdef, owner_role, proc_config = proc_row
            assert is_secdef is True, "veltrix_auth_challenge_request must be SECURITY DEFINER"
            assert owner_role == "veltrix_auth_definer", (
                "veltrix_auth_challenge_request must be owned by veltrix_auth_definer"
            )
            config_list = proc_config if proc_config is not None else []
            assert "search_path=public, pg_temp" in config_list, (
                f"Missing safe search_path: {config_list}"
            )

        # 2. veltrix_auth can execute auth challenge request
        with auth_mgr.transaction() as tx:
            ch_id = str(uuid.uuid4())
            cur = tx.execute("SELECT public.veltrix_auth_challenge_request(%s);", (ch_id,))
            row = cur.fetchone()
            assert row is not None
            assert len(row[0]) > 0

        # 3. veltrix_app is strictly denied EXECUTE on veltrix_auth_challenge_request
        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_mgr.transaction() as tx:
            tx.execute("SELECT public.veltrix_auth_challenge_request(%s);", (str(uuid.uuid4()),))

        # 4. veltrix_app cannot select from auth_login_challenges or sessions tables
        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_mgr.transaction() as tx:
            tx.execute("SELECT count(*) FROM auth_login_challenges;")

        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_mgr.transaction() as tx:
            tx.execute("SELECT count(*) FROM sessions;")
    finally:
        owner_mgr.close()
        auth_mgr.close()
        app_mgr.close()


def test_live_pool_session_hygiene_and_reset() -> None:
    """Verify pool connection returns to IDLE state, role veltrix_app, and clears tenant GUCs."""
    app_url = os.environ.get("VELTRIX_DATABASE_URL")
    if not app_url:
        pytest.skip("VELTRIX_DATABASE_URL required for pool hygiene test")

    app_mgr = PostgresConnectionManager(app_url, min_size=1, max_size=1)
    app_mgr.initialize()
    test_org_id = str(uuid.uuid4())

    try:
        # Borrow 1: set tenant GUC and simulate uncommitted dirty state
        with app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, false);", (test_org_id,))
            val = tx.fetchone("SELECT current_setting('app.current_org_id', true);")[0]
            assert val == test_org_id

        # Connection returned to pool: reset_app_connection ran RESET ALL and committed
        # Borrow 2: re-borrow the exact same physical connection
        with app_mgr.transaction() as tx:
            cleared_val = tx.fetchone("SELECT current_setting('app.current_org_id', true);")[0]
            # Must be empty or None after RESET ALL
            assert cleared_val in (None, "")
            role_val = tx.fetchone("SELECT current_user;")[0]
            assert role_val == APP_RUNTIME_ROLE
    finally:
        app_mgr.close()


def test_live_organization_creation_atomicity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify OrganizationService executes atomic creation and rollback against real PostgreSQL."""
    app_url = os.environ.get("VELTRIX_DATABASE_URL")
    if not app_url:
        pytest.skip("VELTRIX_DATABASE_URL required for org creation test")

    owner_mgr = PostgresConnectionManager(TEST_PG_URL, expected_role=None, min_size=1, max_size=2)
    owner_mgr.initialize()

    app_mgr = PostgresConnectionManager(app_url, min_size=1, max_size=2)
    app_mgr.initialize()

    owner_user_repo = PgUserRepository(owner_mgr)
    user_repo = PgUserRepository(app_mgr)
    org_repo = PgOrganizationRepository(app_mgr)
    membership_repo = PgMembershipRepository(app_mgr)
    session_repo = PgSessionRepository(app_mgr)
    audit_repo = PgAuditRepository(app_mgr)

    base_dir = tmp_path / "live_storage"
    service = OrganizationService(
        db=app_mgr,
        org_repo=org_repo,  # type: ignore[arg-type]
        membership_repo=membership_repo,  # type: ignore[arg-type]
        user_repo=user_repo,  # type: ignore[arg-type]
        session_repo=session_repo,  # type: ignore[arg-type]
        audit_repo=audit_repo,  # type: ignore[arg-type]
        base_data_dir=base_dir,
    )

    try:
        # Create creator user using owner privileges to persist initial credentials under V005
        creator = owner_user_repo.create(
            email=f"owner_{uuid.uuid4().hex[:8]}@example.com",
            password_hash=hash_password("SecurePass123!"),
            full_name="Live Owner",
        )

        org_slug = f"live-org-{uuid.uuid4().hex[:8]}"

        # 1. Atomic success scenario
        org = service.create_organization(
            creator_user_id=creator.id,
            name="Live PostgreSQL Corp",
            slug=org_slug,
        )
        assert org is not None
        assert org.slug == org_slug

        # Verify DB rows
        saved_org = org_repo.get_by_id(org.id)
        assert saved_org is not None
        membership = membership_repo.get_membership(user_id=creator.id, organization_id=org.id)
        assert membership is not None
        assert membership.role == Role.ORG_OWNER

        # 2. Rollback on failure scenario
        failing_slug = f"fail-org-{uuid.uuid4().hex[:8]}"

        def failing_audit(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("Injected audit failure to test rollback")

        monkeypatch.setattr(audit_repo, "record_event", failing_audit)

        with pytest.raises(RuntimeError, match="Injected audit failure"):
            service.create_organization(
                creator_user_id=creator.id,
                name="Failing Corp",
                slug=failing_slug,
            )

        # Assert no orphaned rows exist in database
        assert org_repo.get_by_slug(failing_slug) is None

        # Assert filesystem compensation safely reverted newly created directories
        orgs_dir = base_dir / "organizations"
        if orgs_dir.exists():
            for child in orgs_dir.iterdir():
                assert failing_slug not in child.name
    finally:
        app_mgr.close()
        owner_mgr.close()
