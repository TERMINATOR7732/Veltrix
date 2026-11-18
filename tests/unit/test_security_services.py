"""Unit tests for direct service-layer tenant authorization in SecretService (MS-02.4).

Verifies:
- Normal operations require a valid TenantContext or InternalWorkerContext.
- Missing contexts are rejected with SecurityServiceError.
- Mismatched organization IDs are rejected with SecurityServiceError.
- Insufficient permissions (lacking sources:manage) are rejected.
- Ordinary tenants cannot use internal worker privileges or forge worker tokens.
- Internal worker authorization is strictly limited to designated operations and organization scope.
- Authorized tenant operations succeed through the service layer.
- Legitimate internal daemon operations succeed through explicit InternalWorkerContext.
"""

from pathlib import Path

import pytest

from veltrix_daemon.security.crypto import KeyManager
from veltrix_daemon.security.models import (
    InternalWorkerContext,
    InternalWorkerOperation,
    Permission,
    Role,
    TenantContext,
)
from veltrix_daemon.security.repositories import (
    AuditRepository,
    OrganizationRepository,
    SecretRepository,
    UserRepository,
)
from veltrix_daemon.security.services import (
    SecretService,
    SecurityServiceError,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


@pytest.fixture
def service_env(tmp_path: Path) -> tuple[SecretService, DatabaseManager, Path]:
    """Initialize a real isolated SQLite database and SecretService instance."""
    db_path = tmp_path / "test_service.db"
    db = DatabaseManager(str(db_path))
    run_migrations(db)

    # Seed required organizations and users for FK constraints
    org_repo = OrganizationRepository(db)
    org_repo.create(name="Org Alpha", slug="org-alpha", org_id="org_alpha")
    org_repo.create(name="Org Beta", slug="org-beta", org_id="org_beta")
    org_repo.create(name="Org Gamma", slug="org-gamma", org_id="org_gamma")

    user_repo = UserRepository(db)
    user_repo.create(
        email="owner@alpha.com",
        password_hash="dummy_hash",
        full_name="Owner Alpha",
        user_id="user_owner_001",
    )
    user_repo.create(
        email="viewer@alpha.com",
        password_hash="dummy_hash",
        full_name="Viewer Alpha",
        user_id="user_viewer_001",
    )

    km = KeyManager("test_secret_service_master_key_secret_32b!")
    secret_repo = SecretRepository(db)
    audit_repo = AuditRepository(db)
    service = SecretService(
        key_manager=km,
        secret_repo=secret_repo,
        db=db,
        audit_repo=audit_repo,
    )
    return service, db, tmp_path


@pytest.fixture
def tenant_context_owner(tmp_path: Path) -> TenantContext:
    """Create a legitimate ORG_OWNER TenantContext for org_alpha."""
    return TenantContext(
        user_id="user_owner_001",
        organization_id="org_alpha",
        role=Role.ORG_OWNER,
        permissions={
            Permission.SOURCES_MANAGE,
            Permission.ORG_ADMIN,
            Permission.COSTS_READ,
        },
        storage_dir=tmp_path / "org_alpha",
    )


@pytest.fixture
def tenant_context_viewer(tmp_path: Path) -> TenantContext:
    """Create a READ_ONLY_VIEWER TenantContext lacking sources:manage."""
    return TenantContext(
        user_id="user_viewer_001",
        organization_id="org_alpha",
        role=Role.READ_ONLY_VIEWER,
        permissions={Permission.COSTS_READ},
        storage_dir=tmp_path / "org_alpha",
    )


# ------------------------------------------------------------------------------
# Negative Tests: Direct Service-Layer Authorization Enforcement
# ------------------------------------------------------------------------------


def test_secret_service_missing_context_rejected(
    service_env: tuple[SecretService, DatabaseManager, Path],
) -> None:
    """Requirement: Normal operations must require a context; reject missing contexts."""
    service, _, _ = service_env
    org_id = "org_alpha"

    # 1. store_secret without context
    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.store_secret(org_id, "sec_1", b"val_1")

    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.store_secret(org_id, "sec_1", b"val_1", context=None)

    # 2. get_secret without context
    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.get_secret(org_id, "sec_1")

    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.get_secret(org_id, "sec_1", context=None)

    # 3. list_secrets without context
    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.list_secrets(org_id)

    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.list_secrets(org_id, context=None)

    # 4. delete_secret without context
    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.delete_secret(org_id, "sec_1")

    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.delete_secret(org_id, "sec_1", context=None)

    # 5. rotate_organization_secrets without context
    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.rotate_organization_secrets(org_id, new_key_version=2)

    with pytest.raises(SecurityServiceError, match="Authorization context is required"):
        service.rotate_organization_secrets(org_id, new_key_version=2, context=None)


def test_secret_service_mismatched_organization_rejected(
    service_env: tuple[SecretService, DatabaseManager, Path],
    tenant_context_owner: TenantContext,
) -> None:
    """Requirement: Verify organization ID equality; cross-tenant calls must be rejected."""
    service, _, _ = service_env
    target_foreign_org = "org_beta"

    with pytest.raises(SecurityServiceError, match="Cross-tenant secret access violation"):
        service.store_secret(target_foreign_org, "sec_1", b"val_1", context=tenant_context_owner)

    with pytest.raises(SecurityServiceError, match="Cross-tenant secret access violation"):
        service.get_secret(target_foreign_org, "sec_1", context=tenant_context_owner)

    with pytest.raises(SecurityServiceError, match="Cross-tenant secret access violation"):
        service.list_secrets(target_foreign_org, context=tenant_context_owner)

    with pytest.raises(SecurityServiceError, match="Cross-tenant secret access violation"):
        service.delete_secret(target_foreign_org, "sec_1", context=tenant_context_owner)

    with pytest.raises(SecurityServiceError, match="Cross-tenant secret access violation"):
        service.rotate_organization_secrets(
            target_foreign_org, new_key_version=2, context=tenant_context_owner
        )


def test_secret_service_insufficient_permission_rejected(
    service_env: tuple[SecretService, DatabaseManager, Path],
    tenant_context_owner: TenantContext,
    tenant_context_viewer: TenantContext,
) -> None:
    """Requirement: Verify relevant permission (sources:manage) for tenant operation."""
    service, _, _ = service_env
    org_id = "org_alpha"

    # Pre-populate a secret using the authorized owner
    service.store_secret(org_id, "sec_protected", b"secret_data", context=tenant_context_owner)

    # Viewer (lacking sources:manage) must be rejected across all operations
    with pytest.raises(SecurityServiceError, match="Actor lacks 'sources:manage' permission"):
        service.store_secret(org_id, "sec_viewer", b"forbidden", context=tenant_context_viewer)

    with pytest.raises(SecurityServiceError, match="Actor lacks 'sources:manage' permission"):
        service.get_secret(org_id, "sec_protected", context=tenant_context_viewer)

    with pytest.raises(SecurityServiceError, match="Actor lacks 'sources:manage' permission"):
        service.list_secrets(org_id, context=tenant_context_viewer)

    with pytest.raises(SecurityServiceError, match="Actor lacks 'sources:manage' permission"):
        service.delete_secret(org_id, "sec_protected", context=tenant_context_viewer)

    with pytest.raises(SecurityServiceError, match="Actor lacks 'sources:manage' permission"):
        service.rotate_organization_secrets(
            org_id, new_key_version=2, context=tenant_context_viewer
        )


def test_secret_service_ordinary_tenant_cannot_use_worker_privileges(
    service_env: tuple[SecretService, DatabaseManager, Path],
    tenant_context_owner: TenantContext,
) -> None:
    """Requirement: Ordinary tenants cannot use internal worker privileges or forge tokens."""
    service, _, _ = service_env
    org_id = "org_alpha"

    # 1. Tenant attempting to pass arbitrary object or forged worker context
    forged_worker_context = InternalWorkerContext(
        worker_id="forged_worker_daemon",
        organization_id=org_id,
        allowed_operations={"secrets:read", "secrets:write"},
        token="forged_hmac_token_not_signed_by_master_key",
    )

    with pytest.raises(SecurityServiceError, match="Invalid or forged internal worker token"):
        service.get_secret(org_id, "any_secret", context=forged_worker_context)

    with pytest.raises(SecurityServiceError, match="Invalid or forged internal worker token"):
        service.store_secret(org_id, "any_secret", b"val", context=forged_worker_context)


def test_secret_service_internal_worker_scope_and_operation_limits(
    service_env: tuple[SecretService, DatabaseManager, Path],
    tenant_context_owner: TenantContext,
) -> None:
    """Requirement: Worker authorization is limited to its intended operations and org scope."""
    service, _, _ = service_env
    org_alpha = "org_alpha"
    org_beta = "org_beta"

    # Pre-store a secret in org_alpha
    service.store_secret(org_alpha, "cloud_key", b"alpha_iam_token", context=tenant_context_owner)

    # Create a legitimate worker scoped strictly to org_alpha with READ-ONLY permission
    read_only_worker = service.create_internal_worker_context(
        worker_id="billing_sync_worker",
        organization_id=org_alpha,
        allowed_operations={InternalWorkerOperation.READ},
    )

    # 1. Organization Scope Mismatch: Worker for org_alpha cannot access org_beta
    with pytest.raises(SecurityServiceError, match="Internal worker organization scope mismatch"):
        service.get_secret(org_beta, "cloud_key", context=read_only_worker)

    # 2. Operation Limit: READ-only worker cannot execute WRITE
    with pytest.raises(SecurityServiceError, match="not authorized for operation 'secrets:write'"):
        service.store_secret(org_alpha, "new_key", b"val", context=read_only_worker)

    # 3. Operation Limit: READ-only worker cannot execute DELETE
    with pytest.raises(SecurityServiceError, match="not authorized for operation 'secrets:delete'"):
        service.delete_secret(org_alpha, "cloud_key", context=read_only_worker)

    # 4. Operation Limit: READ-only worker cannot execute ROTATE
    with pytest.raises(SecurityServiceError, match="not authorized for operation 'secrets:rotate'"):
        service.rotate_organization_secrets(org_alpha, new_key_version=2, context=read_only_worker)


# ------------------------------------------------------------------------------
# Positive Tests: Legitimate Tenant & Internal Worker Operations
# ------------------------------------------------------------------------------


def test_secret_service_authorized_tenant_operations(
    service_env: tuple[SecretService, DatabaseManager, Path],
    tenant_context_owner: TenantContext,
) -> None:
    """Requirement: Authorized tenant operations succeed."""
    service, _, _ = service_env
    org_id = "org_alpha"

    # 1. Store
    service.store_secret(
        org_id,
        "api_key",
        b"plaintext_secret_123",
        aad=b"custom_aad",
        context=tenant_context_owner,
    )

    # 2. List
    names = service.list_secrets(org_id, context=tenant_context_owner)
    assert "api_key" in names

    # 3. Get
    decrypted = service.get_secret(
        org_id, "api_key", aad=b"custom_aad", context=tenant_context_owner
    )
    assert decrypted == b"plaintext_secret_123"

    # 4. Rotate
    rotated = service.rotate_organization_secrets(
        org_id, new_key_version=2, context=tenant_context_owner
    )
    assert rotated == 1

    # 5. Get after rotation
    decrypted_v2 = service.get_secret(
        org_id, "api_key", aad=b"custom_aad", context=tenant_context_owner
    )
    assert decrypted_v2 == b"plaintext_secret_123"

    # 6. Delete
    deleted = service.delete_secret(org_id, "api_key", context=tenant_context_owner)
    assert deleted is True

    # 7. List empty
    assert "api_key" not in service.list_secrets(org_id, context=tenant_context_owner)


def test_secret_service_internal_worker_operations(
    service_env: tuple[SecretService, DatabaseManager, Path],
) -> None:
    """Requirement: Legitimate internal daemon operations succeed through explicit mechanism."""
    service, db, _ = service_env
    org_id = "org_gamma"

    # Daemon creates an internal worker context with explicit read, write, and list permissions
    worker_context = service.create_internal_worker_context(
        worker_id="cloud_ingestion_daemon",
        organization_id=org_id,
        allowed_operations={
            InternalWorkerOperation.READ,
            InternalWorkerOperation.WRITE,
            InternalWorkerOperation.LIST,
        },
    )

    # 1. Worker writes secret
    service.store_secret(
        org_id,
        "ibm_iam_token",
        b"worker_generated_token_xyz",
        context=worker_context,
    )

    # 2. Worker lists secrets
    names = service.list_secrets(org_id, context=worker_context)
    assert "ibm_iam_token" in names

    # 3. Worker reads secret
    decrypted = service.get_secret(org_id, "ibm_iam_token", context=worker_context)
    assert decrypted == b"worker_generated_token_xyz"

    # 4. Verify audit trail attributes worker_id accurately
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT event_type, details_json, user_id FROM audit_events WHERE organization_id = ?;",
            (org_id,),
        ).fetchall()
        assert len(rows) >= 2
        for r in rows:
            assert r["user_id"] is None
            assert "cloud_ingestion_daemon" in r["details_json"]
