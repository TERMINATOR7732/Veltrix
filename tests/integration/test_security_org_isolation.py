"""Integration Tests for Veltrix Multi-Organization Isolation & RBAC (MS-02).

Validates:
- Cross-tenant data isolation across organizations.
- Organization directory sandboxing and path traversal prevention.
- Member management with privilege escalation prevention.
- Protection of sole Organization Owner from demotion or removal.
- Default-deny RBAC enforcement on organizational endpoints.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.security.crypto import hash_password
from veltrix_daemon.security.models import Role
from veltrix_daemon.security.repositories import (
    MembershipRepository,
    OrganizationRepository,
    SessionRepository,
    UserRepository,
)
from veltrix_daemon.security.services import (
    OrganizationService,
    SecurityServiceError,
)
from veltrix_daemon.storage.db import DatabaseManager


@pytest.fixture
def org_test_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for multi-organization testing."""
    data_dir = tmp_path / "org_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "org_test.db",
        master_key_secret="org_isolation_test_master_key_32b!",
        jwt_secret="org_isolation_test_jwt_secret_32b!",
        bootstrap_admin_email="owner@tenant-alpha.com",
        bootstrap_admin_password="OwnerPassword2026!",
        bootstrap_admin_org="Tenant Alpha",
    )


@pytest.fixture
def org_app(org_test_settings: Settings) -> FastAPI:
    """Create test application for organization isolation tests."""
    return create_app(org_test_settings)


@pytest.fixture
async def org_client(org_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(org_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=org_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


@pytest.mark.asyncio
async def test_organization_creation_and_directory_scaffolding(
    org_client: httpx.AsyncClient, org_test_settings: Settings
) -> None:
    """Verify organization creation initializes sandboxed directories under data/organizations."""
    login_res = await org_client.post(
        "/api/v1/auth/login",
        json={"email": "owner@tenant-alpha.com", "password": "OwnerPassword2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]

    create_res = await org_client.post(
        "/api/v1/organizations",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "Tenant Beta", "slug": "tenant-beta", "default_currency": "EUR"},
    )
    assert create_res.status_code == 201
    org_beta = create_res.json()
    assert org_beta["name"] == "Tenant Beta"
    assert org_beta["slug"] == "tenant-beta"

    # Verify sandboxed directories were initialized on disk
    beta_dir = org_test_settings.data_dir / "organizations" / org_beta["id"]
    assert beta_dir.exists()
    for subdir in [
        "analytics",
        "imports/raw",
        "imports/normalized",
        "telemetry",
        "evidence",
        "reports",
        "staging",
    ]:
        assert (beta_dir / subdir).is_dir()


def test_directory_traversal_prevention(tmp_path: Path) -> None:
    """Verify OrganizationService blocks path traversal payloads in organization_id."""
    data_dir = tmp_path / "sandbox_test"
    db = DatabaseManager(str(data_dir / "sandbox.db"))
    org_service = OrganizationService(
        db=db,
        org_repo=OrganizationRepository(db),
        membership_repo=MembershipRepository(db),
        user_repo=UserRepository(db),
        session_repo=SessionRepository(db),
        audit_repo=None,  # type: ignore[arg-type]
        base_data_dir=data_dir,
    )

    # Valid org ID
    valid_path = org_service.get_organization_storage_dir("valid-org-uuid-1234")
    assert valid_path == (data_dir / "organizations" / "valid-org-uuid-1234").resolve()

    # Traversal attack attempts
    traversal_payloads = [
        "../../etc",
        "../../../windows/system32",
        "..",
        ".",
        "valid/../../outside",
    ]
    for payload in traversal_payloads:
        with pytest.raises(SecurityServiceError):
            org_service.get_organization_storage_dir(payload)


@pytest.mark.asyncio
async def test_cross_tenant_membership_isolation(
    org_client: httpx.AsyncClient, org_test_settings: Settings
) -> None:
    """Verify User in Org A cannot view, add, or modify members in Org B."""
    db = DatabaseManager(str(org_test_settings.sqlite_path))
    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)

    # 1. Login as Org A owner
    login_a = await org_client.post(
        "/api/v1/auth/login",
        json={"email": "owner@tenant-alpha.com", "password": "OwnerPassword2026!"},
    )
    token_a = login_a.json()["session_token"]
    org_a_id = login_a.json()["active_organization"]["id"]

    # 2. Directly create Org B in database and an independent User B
    org_b = org_repo.create(name="Tenant Gamma", slug="tenant-gamma")
    user_b = user_repo.create(
        email="owner@tenant-gamma.com",
        password_hash=hash_password("GammaPassword2026!"),
        full_name="Gamma Owner",
    )
    membership_repo.add_member(user_b.id, org_b.id, Role.ORG_OWNER)

    # 3. User A attempts to list members of Org B -> 404 (scoped to active context)
    res_list = await org_client.get(
        f"/api/v1/organizations/{org_b.id}/members",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert res_list.status_code == 404
    assert res_list.json()["detail"] == "Organization not found in current context."

    # 4. User A attempts to add member to Org B -> 404
    res_add = await org_client.post(
        f"/api/v1/organizations/{org_b.id}/members",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"user_id": user_b.id, "role": "FINOPS_ANALYST"},
    )
    assert res_add.status_code == 404

    # 5. User A lists members of their own org -> 200 OK
    res_own = await org_client.get(
        f"/api/v1/organizations/{org_a_id}/members",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert res_own.status_code == 200
    members = res_own.json()
    assert len(members) == 1
    assert members[0]["user_email"] == "owner@tenant-alpha.com"


@pytest.mark.asyncio
async def test_rbac_member_management_privilege_escalation(
    org_client: httpx.AsyncClient, org_test_settings: Settings
) -> None:
    """Verify non-admin roles cannot add members, and sole owner cannot be demoted/removed."""
    db = DatabaseManager(str(org_test_settings.sqlite_path))
    user_repo = UserRepository(db)

    # Login as owner
    login_owner = await org_client.post(
        "/api/v1/auth/login",
        json={"email": "owner@tenant-alpha.com", "password": "OwnerPassword2026!"},
    )
    owner_token = login_owner.json()["session_token"]
    org_id = login_owner.json()["active_organization"]["id"]
    owner_id = login_owner.json()["user"]["id"]

    # Create an analyst user
    analyst = user_repo.create(
        email="analyst@tenant-alpha.com",
        password_hash=hash_password("AnalystPass2026!"),
        full_name="Alpha Analyst",
    )
    # Owner adds analyst as READ_ONLY_VIEWER
    add_res = await org_client.post(
        f"/api/v1/organizations/{org_id}/members",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={"user_id": analyst.id, "role": "READ_ONLY_VIEWER"},
    )
    assert add_res.status_code == 201

    # Login as analyst
    login_analyst = await org_client.post(
        "/api/v1/auth/login",
        json={"email": "analyst@tenant-alpha.com", "password": "AnalystPass2026!"},
    )
    assert login_analyst.status_code == 200
    analyst_token = login_analyst.json()["session_token"]

    # 1. Analyst attempts to add another member -> 403 Forbidden (requires org:admin)
    dummy_user = user_repo.create(
        email="dummy@tenant-alpha.com",
        password_hash=hash_password("DummyPass2026!"),
        full_name="Dummy User",
    )
    unauth_add = await org_client.post(
        f"/api/v1/organizations/{org_id}/members",
        headers={"Authorization": f"Bearer {analyst_token}"},
        json={"user_id": dummy_user.id, "role": "FINOPS_ANALYST"},
    )
    assert unauth_add.status_code == 403
    assert "org:admin" in unauth_add.json()["detail"]

    # 2. Analyst attempts to demote owner -> 403 Forbidden
    unauth_demote = await org_client.put(
        f"/api/v1/organizations/{org_id}/members/{owner_id}",
        headers={"Authorization": f"Bearer {analyst_token}"},
        json={"role": "READ_ONLY_VIEWER"},
    )
    assert unauth_demote.status_code == 403

    # 3. Owner attempts to demote themselves when they are the sole owner -> 400 Bad Request
    self_demote = await org_client.put(
        f"/api/v1/organizations/{org_id}/members/{owner_id}",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={"role": "FINOPS_ANALYST"},
    )
    assert self_demote.status_code == 400
    assert "sole Organization Owner" in self_demote.json()["detail"]

    # 4. Owner attempts to remove themselves when they are the sole owner -> 400 Bad Request
    self_remove = await org_client.delete(
        f"/api/v1/organizations/{org_id}/members/{owner_id}",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert self_remove.status_code == 400
    assert "sole Organization Owner" in self_remove.json()["detail"]

    # 5. ORG_ADMIN attempts to add a member -> 403 Forbidden (Owner-only invariant)
    org_admin_user = user_repo.create(
        email="orgadmin@tenant-alpha.com",
        password_hash=hash_password("OrgAdminPass2026!"),
        full_name="Org Admin",
    )
    await org_client.post(
        f"/api/v1/organizations/{org_id}/members",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={"user_id": org_admin_user.id, "role": "ORG_ADMIN"},
    )
    login_org_admin = await org_client.post(
        "/api/v1/auth/login",
        json={"email": "orgadmin@tenant-alpha.com", "password": "OrgAdminPass2026!"},
    )
    org_admin_token = login_org_admin.json()["session_token"]

    admin_add = await org_client.post(
        f"/api/v1/organizations/{org_id}/members",
        headers={"Authorization": f"Bearer {org_admin_token}"},
        json={"user_id": dummy_user.id, "role": "FINOPS_ANALYST"},
    )
    assert admin_add.status_code == 403
    expected_msg = "Only an Organization Owner can add members or assign roles"
    assert expected_msg in admin_add.json()["detail"]
