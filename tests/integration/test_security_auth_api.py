"""Integration Tests for Veltrix Authentication API Routes (MS-02).

Validates:
- /api/v1/auth/login (success, invalid password, unknown email, inactive account)
- /api/v1/auth/me (cookie and bearer token resolution, unauthorized rejections)
- /api/v1/auth/switch-org (tenant switching and anti-fixation token rotation)
- /api/v1/auth/change-password (credential update and old session revocation)
- /api/v1/auth/logout (session invalidation and cookie clearing)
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
    UserRepository,
)
from veltrix_daemon.storage.db import DatabaseManager


@pytest.fixture
def auth_test_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for auth API testing."""
    data_dir = tmp_path / "auth_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "auth_test.db",
        master_key_secret="auth_integration_test_master_key_secret_32b!",
        jwt_secret="auth_integration_test_jwt_secret_32b!",
        bootstrap_admin_email="admin@veltrix.local",
        bootstrap_admin_password="AdminInitialPass2026!",
        bootstrap_admin_org="Default Org",
    )


@pytest.fixture
def auth_app(auth_test_settings: Settings) -> FastAPI:
    """Create test application configured with auth_test_settings."""
    return create_app(auth_test_settings)


@pytest.fixture
async def auth_client(auth_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(auth_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=auth_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


@pytest.mark.asyncio
async def test_login_success_and_cookie(auth_client: httpx.AsyncClient) -> None:
    """Verify login with bootstrap admin credentials succeeds and sets cookie."""
    res = await auth_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@veltrix.local",
            "password": "AdminInitialPass2026!",
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["user"]["email"] == "admin@veltrix.local"
    assert data["active_organization"]["slug"] == "default-org"
    assert data["role"] == "ORG_OWNER"
    assert "session_token" in data
    assert len(data["session_token"]) > 20
    assert "costs:read" in data["permissions"]
    assert "org:admin" in data["permissions"]

    # Verify session cookie was set
    assert "veltrix_session" in res.cookies
    assert res.cookies["veltrix_session"] == data["session_token"]


@pytest.mark.asyncio
async def test_login_invalid_password(auth_client: httpx.AsyncClient) -> None:
    """Verify login with incorrect password returns generic 401."""
    res = await auth_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@veltrix.local",
            "password": "WrongPassword999!",
        },
    )
    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid email or password."
    assert "WWW-Authenticate" in res.headers


@pytest.mark.asyncio
async def test_login_unknown_email(auth_client: httpx.AsyncClient) -> None:
    """Verify login with non-existent email returns generic 401 without enumeration."""
    res = await auth_client.post(
        "/api/v1/auth/login",
        json={
            "email": "nonexistent@veltrix.local",
            "password": "WrongPassword999!",
        },
    )
    assert res.status_code == 401
    assert res.json()["detail"] == "Invalid email or password."


@pytest.mark.asyncio
async def test_me_endpoint_with_cookie_and_bearer(auth_client: httpx.AsyncClient) -> None:
    """Verify /api/v1/auth/me works via both cookie and Authorization header."""
    # Login to get session
    login_res = await auth_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@veltrix.local",
            "password": "AdminInitialPass2026!",
        },
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]

    # 1. Access using cookie
    me_res_cookie = await auth_client.get(
        "/api/v1/auth/me",
        cookies={"veltrix_session": token},
    )
    assert me_res_cookie.status_code == 200
    me_data = me_res_cookie.json()
    assert me_data["user"]["email"] == "admin@veltrix.local"
    assert me_data["role"] == "ORG_OWNER"

    # 2. Access using Bearer header
    me_res_bearer = await auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_res_bearer.status_code == 200
    assert me_res_bearer.json()["user"]["id"] == me_data["user"]["id"]

    # 3. Access without token fails 401 (clear cookie jar first)
    auth_client.cookies.clear()
    unauth_res = await auth_client.get("/api/v1/auth/me")
    assert unauth_res.status_code == 401


@pytest.mark.asyncio
async def test_switch_organization_and_token_rotation(
    auth_client: httpx.AsyncClient, auth_test_settings: Settings
) -> None:
    """Verify switching organizations rotates the session token and updates context."""
    # Create second organization and add user to it
    db = DatabaseManager(str(auth_test_settings.sqlite_path))
    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)

    admin_user = user_repo.get_by_email("admin@veltrix.local")
    assert admin_user is not None

    org_second = org_repo.create(name="Secondary Org", slug="secondary-org")
    membership_repo.add_member(admin_user.id, org_second.id, Role.FINOPS_ANALYST)

    # Login
    login_res = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminInitialPass2026!"},
    )
    old_token = login_res.json()["session_token"]

    # Switch organization
    switch_res = await auth_client.post(
        "/api/v1/auth/switch-org",
        headers={"Authorization": f"Bearer {old_token}"},
        json={"organization_id": org_second.id},
    )
    assert switch_res.status_code == 200
    switch_data = switch_res.json()
    new_token = switch_data["session_token"]

    # Crucial security check: Token MUST be rotated (anti-fixation)
    assert new_token != old_token
    assert switch_data["active_organization_id"] == org_second.id
    assert switch_data["role"] == "FINOPS_ANALYST"

    # Old token must now be invalid
    old_res = await auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {old_token}"},
    )
    assert old_res.status_code == 401

    # New token must be active
    new_res = await auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {new_token}"},
    )
    assert new_res.status_code == 200
    assert new_res.json()["active_organization"]["id"] == org_second.id
    assert new_res.json()["role"] == "FINOPS_ANALYST"


@pytest.mark.asyncio
async def test_change_password_and_revoke_sessions(
    auth_client: httpx.AsyncClient,
) -> None:
    """Verify changing password revokes existing sessions and validates new password."""
    # Login
    login_res = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminInitialPass2026!"},
    )
    token = login_res.json()["session_token"]

    # Change password
    change_res = await auth_client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "current_password": "AdminInitialPass2026!",
            "new_password": "BrandNewComplexPass2026!",
        },
    )
    assert change_res.status_code == 200

    # Old session token should now be revoked
    stale_res = await auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert stale_res.status_code == 401

    # Login with old password fails
    old_login = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminInitialPass2026!"},
    )
    assert old_login.status_code == 401

    # Login with new password succeeds
    new_login = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "BrandNewComplexPass2026!"},
    )
    assert new_login.status_code == 200


@pytest.mark.asyncio
async def test_logout_invalidates_session(auth_client: httpx.AsyncClient) -> None:
    """Verify logout invalidates token and deletes cookie."""
    login_res = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminInitialPass2026!"},
    )
    token = login_res.json()["session_token"]

    logout_res = await auth_client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert logout_res.status_code == 200

    # Cookie was cleared
    assert logout_res.headers.get("set-cookie") is not None

    # Using token after logout fails
    me_res = await auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_res.status_code == 401


@pytest.mark.asyncio
async def test_login_inactive_user_enumeration_oracle_resistance(
    auth_client: httpx.AsyncClient, auth_test_settings: Settings
) -> None:
    """Verify inactive users do not leak account existence via premature 403 (FIND-MS02-01)."""
    db = DatabaseManager(str(auth_test_settings.sqlite_path))
    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)

    # Create inactive user
    org = org_repo.get_by_slug("default-org")
    assert org is not None
    inactive_user = user_repo.create(
        email="inactive@veltrix.local",
        password_hash=hash_password("CorrectInactivePass2026!"),
        full_name="Inactive User",
        is_active=False,
    )
    membership_repo.add_member(inactive_user.id, org.id, Role.READ_ONLY_VIEWER)

    # 1. Inactive user with WRONG password MUST return generic 401 (not 403)
    wrong_pwd_res = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@veltrix.local", "password": "WrongPassword999!"},
    )
    assert wrong_pwd_res.status_code == 401
    assert wrong_pwd_res.json()["detail"] == "Invalid email or password."

    # 2. Inactive user with CORRECT password returns 403
    correct_pwd_res = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@veltrix.local", "password": "CorrectInactivePass2026!"},
    )
    assert correct_pwd_res.status_code == 403
    assert "inactive" in correct_pwd_res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_cookie_max_age_alignment(auth_client: httpx.AsyncClient) -> None:
    """Verify session cookie max_age aligns with session_idle_hours * 3600 (FIND-MS02-11)."""
    res = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminInitialPass2026!"},
    )
    assert res.status_code == 200
    set_cookie = res.headers.get("set-cookie", "")
    assert "Max-Age=28800" in set_cookie or "max-age=28800" in set_cookie
