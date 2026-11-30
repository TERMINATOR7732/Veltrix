"""Comprehensive Test Suite for Phase 1: Storage Root & Fail-Closed Security.

Validates:
- FIND-02: Dynamic storage path derivation under configured settings.data_dir
- FIND-02: Explicit storage path override preservation
- FIND-02: Tenant storage directory isolation and traversal prevention
- FIND-05: Fail-closed production secret validation and lifetime safeguards
- FIND-05: Unaltered development and test environment defaults
- FIND-05: Zero credential exposure in exception messages
- SCN-P07-2-002: Production refusal to fall back to development defaults
"""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from veltrix_daemon.api.dependencies import get_current_tenant_context
from veltrix_daemon.config import Settings, load_settings_safe
from veltrix_daemon.security.models import Organization, Permission, Role, TenantContext, User
from veltrix_daemon.security.services import (
    AuthService,
    OrganizationService,
    SecurityServiceError,
    resolve_tenant_storage_dir,
)

# ==============================================================================
# FIND-02: Storage Root Dynamic Path Derivation & Isolation
# ==============================================================================


def test_default_storage_paths() -> None:
    """Verify standard default storage paths when no data_dir override is specified."""
    settings = Settings()
    assert settings.data_dir == Path("data")
    assert settings.lakehouse_dir == Path("data/lakehouse")
    assert settings.sqlite_path == Path("data/veltrix.db")


def test_custom_data_dir_dynamic_derivation_via_kwargs(tmp_path: Path) -> None:
    """Verify lakehouse_dir and sqlite_path rebind when data_dir is passed via constructor."""
    custom_root = tmp_path / "custom_storage_root"
    settings = Settings(data_dir=custom_root)

    assert settings.data_dir == custom_root
    assert settings.lakehouse_dir == custom_root / "lakehouse"
    assert settings.sqlite_path == custom_root / "veltrix.db"


def test_custom_data_dir_dynamic_derivation_via_env(tmp_path: Path) -> None:
    """Verify lakehouse_dir and sqlite_path rebind when VELTRIX_DATA_DIR is set in env."""
    custom_root = tmp_path / "mnt_veltrix_data"
    with patch.dict(os.environ, {"VELTRIX_DATA_DIR": str(custom_root)}):
        settings = Settings()
        assert settings.data_dir == custom_root
        assert settings.lakehouse_dir == custom_root / "lakehouse"
        assert settings.sqlite_path == custom_root / "veltrix.db"


def test_explicit_storage_path_overrides_preserved(tmp_path: Path) -> None:
    """Verify explicit lakehouse_dir and sqlite_path overrides are not overwritten."""
    custom_root = tmp_path / "base_data"
    custom_sqlite = tmp_path / "dedicated_fast_ssd" / "veltrix.db"
    custom_lakehouse = tmp_path / "nfs_mount" / "lakehouse"

    settings = Settings(
        data_dir=custom_root,
        sqlite_path=custom_sqlite,
        lakehouse_dir=custom_lakehouse,
    )

    assert settings.data_dir == custom_root
    assert settings.sqlite_path == custom_sqlite
    assert settings.lakehouse_dir == custom_lakehouse


def test_explicit_storage_path_overrides_via_env_preserved(tmp_path: Path) -> None:
    """Verify explicit env overrides for sub-paths are preserved when VELTRIX_DATA_DIR is set."""
    custom_root = tmp_path / "base_data"
    custom_sqlite = tmp_path / "dedicated_ssd" / "db.sqlite"

    env_overrides = {
        "VELTRIX_DATA_DIR": str(custom_root),
        "VELTRIX_SQLITE_PATH": str(custom_sqlite),
    }
    with patch.dict(os.environ, env_overrides):
        settings = Settings()
        assert settings.data_dir == custom_root
        assert settings.sqlite_path == custom_sqlite
        # lakehouse_dir was not explicitly set, so it should dynamically rebind
        assert settings.lakehouse_dir == custom_root / "lakehouse"


@pytest.mark.asyncio
async def test_tenant_context_uses_configured_data_dir(tmp_path: Path) -> None:
    """Verify TenantContext resolves storage_dir under configured settings.data_dir."""
    custom_data = tmp_path / "mnt_persistent_block"
    settings = Settings(data_dir=custom_data)

    mock_request = MagicMock()
    mock_request.headers = {"Authorization": "Bearer valid_test_token"}
    mock_request.cookies = {}
    mock_request.client.host = "127.0.0.1"

    test_org_id = "org-alpha-1234"
    test_user = User(
        id="user-001",
        email="test@example.com",
        password_hash="hash",
        full_name="Test User",
        is_active=True,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    test_org = Organization(
        id=test_org_id,
        name="Org Alpha",
        slug="org-alpha",
        status="ACTIVE",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )

    mock_auth_service = MagicMock(spec=AuthService)
    mock_auth_service.authenticate_session.return_value = (
        MagicMock(),  # session
        test_user,
        test_org,
        Role.PLATFORM_ADMIN,
        {Permission.RESOURCES_READ},
    )

    mock_org_repo = MagicMock()
    mock_membership_repo = MagicMock()

    context = await get_current_tenant_context(
        request=mock_request,
        auth_service=mock_auth_service,
        org_repo=mock_org_repo,
        membership_repo=mock_membership_repo,
        settings=settings,
        x_veltrix_org_id=None,
    )

    expected_storage = custom_data / "organizations" / test_org_id
    assert context.storage_dir == expected_storage
    assert context.organization_id == test_org_id


@pytest.mark.asyncio
async def test_tenant_context_isolation_between_organizations(tmp_path: Path) -> None:
    """Verify two distinct tenants resolve to separate directories under data_dir."""
    custom_data = tmp_path / "shared_data_root"
    settings = Settings(data_dir=custom_data)

    async def make_context_call(org_id: str, org_name: str) -> TenantContext:
        mock_request = MagicMock()
        mock_request.headers = {"Authorization": "Bearer token"}
        mock_request.cookies = {}
        mock_request.client.host = "127.0.0.1"

        user = User(
            id="u1",
            email="u@test.local",
            password_hash="h",
            full_name="User One",
            is_active=True,
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
        org = Organization(
            id=org_id,
            name=org_name,
            slug=org_name.lower(),
            status="ACTIVE",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )

        auth_service = MagicMock(spec=AuthService)
        auth_service.authenticate_session.return_value = (
            MagicMock(),
            user,
            org,
            Role.PLATFORM_ADMIN,
            {Permission.RESOURCES_READ},
        )

        return await get_current_tenant_context(
            request=mock_request,
            auth_service=auth_service,
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            settings=settings,
        )

    ctx_a = await make_context_call("org-tenant-alpha", "Tenant Alpha")
    ctx_b = await make_context_call("org-tenant-beta", "Tenant Beta")

    assert ctx_a.storage_dir != ctx_b.storage_dir
    assert ctx_a.storage_dir == custom_data / "organizations" / "org-tenant-alpha"
    assert ctx_b.storage_dir == custom_data / "organizations" / "org-tenant-beta"


@pytest.mark.asyncio
async def test_tenant_context_traversal_rejection(tmp_path: Path) -> None:
    """Verify path traversal payloads in organization IDs trigger HTTP 400."""
    settings = Settings(data_dir=tmp_path / "data")

    mock_request = MagicMock()
    mock_request.headers = {"Authorization": "Bearer token"}
    mock_request.cookies = {}
    mock_request.client.host = "127.0.0.1"

    user = User(
        id="u1",
        email="u@test.local",
        password_hash="h",
        full_name="User One",
        is_active=True,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    # Traversal org ID attempting to escape organizations/
    traversal_org = Organization(
        id="../../outside",
        name="Malicious Org",
        slug="malicious",
        status="ACTIVE",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )

    mock_auth_service = MagicMock(spec=AuthService)
    mock_auth_service.authenticate_session.return_value = (
        MagicMock(),
        user,
        traversal_org,
        Role.PLATFORM_ADMIN,
        {Permission.RESOURCES_READ},
    )

    with pytest.raises(HTTPException) as exc_info:
        await get_current_tenant_context(
            request=mock_request,
            auth_service=mock_auth_service,
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            settings=settings,
        )

    assert exc_info.value.status_code == 400
    assert (
        "Invalid organization identifier format" in exc_info.value.detail
        or "Directory traversal violation detected" in exc_info.value.detail
    )


def test_auth_service_switch_organization_uses_custom_data_dir(tmp_path: Path) -> None:
    """Verify AuthService.switch_organization constructs storage_dir relative to self.data_dir."""
    custom_data = tmp_path / "custom_data_dir"
    db_mock = MagicMock()
    user_repo_mock = MagicMock()
    org_repo_mock = MagicMock()
    membership_repo_mock = MagicMock()
    session_repo_mock = MagicMock()
    audit_repo_mock = MagicMock()

    auth_svc = AuthService(
        db=db_mock,
        user_repo=user_repo_mock,
        org_repo=org_repo_mock,
        membership_repo=membership_repo_mock,
        session_repo=session_repo_mock,
        audit_repo=audit_repo_mock,
        data_dir=custom_data,
    )

    # Setup session & org mocks
    target_org_id = "org-target-99"
    target_org = Organization(
        id=target_org_id,
        name="Target Org",
        slug="target-org",
        status="ACTIVE",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    user = User(
        id="user-1",
        email="user@test.local",
        password_hash="h",
        full_name="User One",
        is_active=True,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    session = MagicMock()
    session.user_id = user.id
    session.active_organization_id = "org-old"
    session.is_revoked = False

    session_repo_mock.get_by_token_hash.return_value = session
    user_repo_mock.get_by_id.return_value = user
    org_repo_mock.get_by_id.return_value = target_org

    membership = MagicMock()
    membership.role = Role.FINOPS_ANALYST
    membership_repo_mock.get_membership.return_value = membership

    auth_svc.authenticate_session = MagicMock(  # type: ignore[method-assign]
        return_value=(session, user, target_org, Role.FINOPS_ANALYST, {Permission.RESOURCES_READ})
    )

    _, new_context, returned_org = auth_svc.switch_organization(
        raw_token="current_valid_token_32_characters_long",
        target_org_id=target_org_id,
    )

    assert returned_org.id == target_org_id
    assert new_context.storage_dir == custom_data / "organizations" / target_org_id


# ==============================================================================
# FIND-05: Fail-Closed Production Security & Lifetime Safeguards
# ==============================================================================


def test_production_rejects_default_master_key_secret() -> None:
    """Verify production environment rejects default master_key_secret."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="development_master_key_secret_not_for_prod",
            jwt_secret="a" * 32,
        )
    assert "VELTRIX_MASTER_KEY_SECRET must be configured" in str(exc_info.value)


def test_production_rejects_empty_master_key_secret() -> None:
    """Verify production environment rejects empty master_key_secret."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="",
            jwt_secret="a" * 32,
        )
    assert "VELTRIX_MASTER_KEY_SECRET must be configured" in str(exc_info.value)


def test_production_rejects_short_master_key_secret() -> None:
    """Verify production environment rejects master_key_secret shorter than 32 characters."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="too_short_secret_only_24_c",
            jwt_secret="a" * 32,
        )
    assert "VELTRIX_MASTER_KEY_SECRET must be at least 32 characters" in str(exc_info.value)


def test_production_rejects_default_jwt_secret() -> None:
    """Verify production environment rejects default jwt_secret."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="a" * 32,
            jwt_secret="development_jwt_secret_not_for_prod",
        )
    assert "VELTRIX_JWT_SECRET must be configured" in str(exc_info.value)


def test_production_rejects_empty_jwt_secret() -> None:
    """Verify production environment rejects empty jwt_secret."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="a" * 32,
            jwt_secret="",
        )
    assert "VELTRIX_JWT_SECRET must be configured" in str(exc_info.value)


def test_production_rejects_short_jwt_secret() -> None:
    """Verify production environment rejects jwt_secret shorter than 32 characters."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="a" * 32,
            jwt_secret="short_jwt_20_chars__",
        )
    assert "VELTRIX_JWT_SECRET must be at least 32 characters" in str(exc_info.value)


def test_production_rejects_excessive_session_idle_hours() -> None:
    """Verify production environment rejects session_idle_hours > 24."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="a" * 32,
            jwt_secret="b" * 32,
            session_idle_hours=25,
        )
    assert "session_idle_hours cannot exceed 24 hours" in str(exc_info.value)


def test_production_rejects_excessive_session_max_hours() -> None:
    """Verify production environment rejects session_max_hours > 72."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="a" * 32,
            jwt_secret="b" * 32,
            session_max_hours=73,
        )
    assert "session_max_hours cannot exceed 72 hours" in str(exc_info.value)


def test_production_accepts_valid_configuration() -> None:
    """Verify production environment accepts strong non-default secrets and valid bounds."""
    settings = Settings(
        env="production",
        master_key_secret="m" * 32,
        jwt_secret="j" * 32,
        bootstrap_admin_password="ValidStrongAdminPass2026!",
        session_idle_hours=12,
        session_max_hours=48,
    )
    assert settings.env == "production"
    assert settings.master_key_secret == "m" * 32
    assert settings.jwt_secret == "j" * 32
    assert settings.bootstrap_admin_password == "ValidStrongAdminPass2026!"
    assert settings.session_idle_hours == 12
    assert settings.session_max_hours == 48


def test_development_and_test_allow_default_secrets() -> None:
    """Verify development and test environments preserve default secrets for DX."""
    dev_settings = Settings(env="development")
    assert dev_settings.env == "development"
    assert dev_settings.master_key_secret == "development_master_key_secret_not_for_prod"
    assert dev_settings.jwt_secret == "development_jwt_secret_not_for_prod"

    test_settings = Settings(env="test")
    assert test_settings.env == "test"
    assert test_settings.master_key_secret == "development_master_key_secret_not_for_prod"
    assert test_settings.jwt_secret == "development_jwt_secret_not_for_prod"


def test_zero_credential_exposure_in_error_messages() -> None:
    """Verify validation error messages never reflect raw secret contents."""
    sensitive_candidate = "super_secret_master_key_candidate_value_leaked"
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret=sensitive_candidate,
            jwt_secret="short",
        )
    error_msg = str(exc_info.value)
    # The sensitive master_key_secret candidate must NOT appear in the exception text
    assert sensitive_candidate not in error_msg
    # Nor the short jwt secret
    assert "short" not in error_msg


def test_production_load_settings_safe_fails_closed() -> None:
    """Verify load_settings_safe refuses to fall back to dev defaults when in production."""
    prod_env = {
        "VELTRIX_ENV": "production",
        "VELTRIX_MASTER_KEY_SECRET": "development_master_key_secret_not_for_prod",
    }
    with patch.dict(os.environ, prod_env), pytest.raises(ValidationError):
        load_settings_safe()


# ==============================================================================
# PHASE 1.1: Final Storage & Security Closure Regressions
# ==============================================================================


def test_auth_service_requires_explicit_data_dir() -> None:
    """Verify AuthService refuses to instantiate without explicit Path for data_dir."""
    # 1. Missing positional argument
    with pytest.raises(TypeError):
        AuthService(  # type: ignore[call-arg]
            db=MagicMock(),
            user_repo=MagicMock(),
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            session_repo=MagicMock(),
            audit_repo=MagicMock(),
        )

    # 2. None provided
    with pytest.raises(ValueError, match="requires an explicit Path"):
        AuthService(
            db=MagicMock(),
            user_repo=MagicMock(),
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            session_repo=MagicMock(),
            audit_repo=MagicMock(),
            data_dir=None,  # type: ignore[arg-type]
        )

    # 3. Non-Path string provided
    with pytest.raises(ValueError, match="requires an explicit Path"):
        AuthService(
            db=MagicMock(),
            user_repo=MagicMock(),
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            session_repo=MagicMock(),
            audit_repo=MagicMock(),
            data_dir="relative/string/path",  # type: ignore[arg-type]
        )


def test_organization_service_requires_explicit_base_data_dir() -> None:
    """Verify OrganizationService refuses to instantiate without explicit Path for base_data_dir."""
    # 1. Missing positional argument
    with pytest.raises(TypeError):
        OrganizationService(  # type: ignore[call-arg]
            db=MagicMock(),
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            user_repo=MagicMock(),
            session_repo=MagicMock(),
            audit_repo=MagicMock(),
        )

    # 2. None provided
    with pytest.raises(ValueError, match="requires an explicit Path"):
        OrganizationService(
            db=MagicMock(),
            org_repo=MagicMock(),
            membership_repo=MagicMock(),
            user_repo=MagicMock(),
            session_repo=MagicMock(),
            audit_repo=MagicMock(),
            base_data_dir=None,  # type: ignore[arg-type]
        )


def test_tenant_storage_symlink_escape_rejection(tmp_path: Path) -> None:
    """Verify symlink storage directories are rejected where supported."""
    custom_root = tmp_path / "custom_data_root"
    orgs_dir = custom_root / "organizations"
    orgs_dir.mkdir(parents=True, exist_ok=True)

    outside_dir = tmp_path / "outside_target"
    outside_dir.mkdir(parents=True, exist_ok=True)

    symlink_org_id = "symlink-org-01"
    symlink_path = orgs_dir / symlink_org_id

    try:
        os.symlink(outside_dir, symlink_path, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Platform symlink creation restricted: {exc}")

    # 1. Verify resolve_tenant_storage_dir rejects symlink
    with pytest.raises(SecurityServiceError, match="Symlink storage directories"):
        resolve_tenant_storage_dir(custom_root, symlink_org_id)

    # 2. Verify OrganizationService rejects symlink
    org_svc = OrganizationService(
        db=MagicMock(),
        org_repo=MagicMock(),
        membership_repo=MagicMock(),
        user_repo=MagicMock(),
        session_repo=MagicMock(),
        audit_repo=MagicMock(),
        base_data_dir=custom_root,
    )
    with pytest.raises(SecurityServiceError, match="Symlink storage directories"):
        org_svc.get_organization_storage_dir(symlink_org_id)


def test_production_rejects_default_bootstrap_admin_password() -> None:
    """Verify production environment rejects default bootstrap admin password."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="m" * 32,
            jwt_secret="j" * 32,
            bootstrap_admin_password="Admin@Veltrix2026!",
        )
    assert "VELTRIX_BOOTSTRAP_ADMIN_PASSWORD" in str(exc_info.value)


def test_production_rejects_short_bootstrap_admin_password() -> None:
    """Verify production environment rejects bootstrap admin password shorter than 12 chars."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="m" * 32,
            jwt_secret="j" * 32,
            bootstrap_admin_password="short_pass!",
        )
    assert "VELTRIX_BOOTSTRAP_ADMIN_PASSWORD" in str(exc_info.value)


def test_production_rejects_invalid_bootstrap_admin_email() -> None:
    """Verify production environment rejects invalid bootstrap admin email."""
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            env="production",
            master_key_secret="m" * 32,
            jwt_secret="j" * 32,
            bootstrap_admin_password="ValidStrongAdminPass2026!",
            bootstrap_admin_email="notanemail",
        )
    assert "VELTRIX_BOOTSTRAP_ADMIN_EMAIL" in str(exc_info.value)
