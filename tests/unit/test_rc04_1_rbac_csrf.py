"""RC-04.1 Regression Tests: RBAC write permissions and CSRF Origin validation."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from fastapi import FastAPI, status
from fastapi.testclient import TestClient

from veltrix_daemon.api.dependencies import (
    get_current_tenant_context,
    get_resource_service,
)
from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.middleware.csrf import CSRFOriginMiddleware
from veltrix_daemon.resources.models import CanonicalResourceIdentity, ResourceType
from veltrix_daemon.security.models import Permission, Role, TenantContext
from veltrix_daemon.security.rbac import has_permission


def test_rbac_matrix_resources_write_separation() -> None:
    """Verify Role-to-Permission mapping correctly differentiates read vs write."""
    # Write capability granted to admin and infrastructure roles
    assert has_permission(Role.ORG_OWNER, Permission.RESOURCES_WRITE) is True
    assert has_permission(Role.ORG_ADMIN, Permission.RESOURCES_WRITE) is True
    assert has_permission(Role.INFRASTRUCTURE_ANALYST, Permission.RESOURCES_WRITE) is True

    # Write capability strictly denied to read-only, finops, and auditor roles
    assert has_permission(Role.READ_ONLY_VIEWER, Permission.RESOURCES_WRITE) is False
    assert has_permission(Role.FINOPS_ANALYST, Permission.RESOURCES_WRITE) is False
    assert has_permission(Role.AUDITOR, Permission.RESOURCES_WRITE) is False

    # Read capability preserved across all analyst and viewer roles
    assert has_permission(Role.READ_ONLY_VIEWER, Permission.RESOURCES_READ) is True
    assert has_permission(Role.FINOPS_ANALYST, Permission.RESOURCES_READ) is True
    assert has_permission(Role.INFRASTRUCTURE_ANALYST, Permission.RESOURCES_READ) is True
    assert has_permission(Role.AUDITOR, Permission.RESOURCES_READ) is True


def test_resource_write_endpoints_reject_read_only_viewer(tmp_path: Path) -> None:
    """Verify that POST/write endpoints on resources return 403 for READ_ONLY_VIEWER."""
    settings = Settings(
        env="test",
        data_dir=tmp_path,
        sqlite_path=tmp_path / "veltrix.db",
        trusted_origins=["http://127.0.0.1:8080", "http://localhost:5173"],
    )
    app = create_app(settings)

    viewer_context = TenantContext(
        user_id="user-viewer-01",
        organization_id="org-test-01",
        role=Role.READ_ONLY_VIEWER,
        permissions={Permission.RESOURCES_READ, Permission.COSTS_READ},
        storage_dir=tmp_path,
    )

    mock_service = MagicMock()
    app.dependency_overrides[get_current_tenant_context] = lambda: viewer_context
    app.dependency_overrides[get_resource_service] = lambda: mock_service

    client = TestClient(app)

    # 1. Register Resource POST must be rejected with 403 Forbidden
    resp = client.post(
        "/api/v1/resources",
        json={
            "id": "res-test-01",
            "organization_id": "org-test-01",
            "crn": "crn:v1:bluemix:public:is:us-south:a/acc::instance:01",
            "provider_native_id": "vsi-01",
            "name": "test-vsi",
            "resource_type": "ibm_vpc_instance",
            "region": "us-south",
            "status": "RUNNING",
        },
    )
    assert resp.status_code == status.HTTP_403_FORBIDDEN
    assert "resources:write" in resp.json()["detail"]

    # 2. Add Relationship POST must be rejected with 403 Forbidden
    resp = client.post(
        "/api/v1/resources/relationships",
        json={
            "id": "rel-test-01",
            "organization_id": "org-test-01",
            "source_resource_id": "res-test-01",
            "target_resource_id": "res-vol-01",
            "relationship_type": "ATTACHED_TO",
            "is_active": True,
            "observed_at": "2026-11-01T00:00:00Z",
        },
    )
    assert resp.status_code == status.HTTP_403_FORBIDDEN
    assert "resources:write" in resp.json()["detail"]

    # 3. Ingest Metrics POST must be rejected with 403 Forbidden
    resp = client.post(
        "/api/v1/resources/metrics/ingest",
        json=[
            {
                "resource_id": "res-test-01",
                "metric_name": "cpu_utilization_percent",
                "value": 45.2,
                "timestamp": "2026-11-01T12:00:00Z",
            }
        ],
    )
    assert resp.status_code == status.HTTP_403_FORBIDDEN
    assert "resources:write" in resp.json()["detail"]

    # 4. Purge Metrics POST must be rejected with 403 Forbidden
    resp = client.post("/api/v1/resources/metrics/purge?retention_days=90")
    assert resp.status_code == status.HTTP_403_FORBIDDEN
    assert "resources:write" in resp.json()["detail"]

    # 5. List Resources GET must be permitted for READ_ONLY_VIEWER
    mock_service.list_resources.return_value = []
    resp_get = client.get("/api/v1/resources")
    assert resp_get.status_code == status.HTTP_200_OK


def test_resource_write_endpoints_allow_infrastructure_analyst(tmp_path: Path) -> None:
    """Verify that POST/write endpoints on resources are permitted for INFRASTRUCTURE_ANALYST."""
    settings = Settings(
        env="test",
        data_dir=tmp_path,
        sqlite_path=tmp_path / "veltrix.db",
        trusted_origins=["http://127.0.0.1:8080", "http://localhost:5173"],
    )
    app = create_app(settings)

    infra_context = TenantContext(
        user_id="user-infra-01",
        organization_id="org-test-01",
        role=Role.INFRASTRUCTURE_ANALYST,
        permissions={
            Permission.RESOURCES_READ,
            Permission.RESOURCES_WRITE,
            Permission.EVIDENCE_RECORD,
        },
        storage_dir=tmp_path,
    )

    mock_service = MagicMock()
    registered_instance = CanonicalResourceIdentity(
        id="res-test-01",
        organization_id="org-test-01",
        crn="crn:v1:bluemix:public:is:us-south:a/acc::instance:01",
        provider_native_id="vsi-01",
        name="test-vsi",
        resource_type=ResourceType.IBM_VPC_INSTANCE,
        region="us-south",
        status="RUNNING",
        first_seen_at="2026-11-01T00:00:00Z",
        last_seen_at="2026-11-01T00:00:00Z",
    )
    mock_service.register_resource.return_value = registered_instance
    app.dependency_overrides[get_current_tenant_context] = lambda: infra_context
    app.dependency_overrides[get_resource_service] = lambda: mock_service

    client = TestClient(app)

    resp = client.post(
        "/api/v1/resources",
        json={
            "id": "res-test-01",
            "organization_id": "org-test-01",
            "crn": "crn:v1:bluemix:public:is:us-south:a/acc::instance:01",
            "provider_native_id": "vsi-01",
            "name": "test-vsi",
            "resource_type": "ibm_vpc_instance",
            "region": "us-south",
            "status": "RUNNING",
            "first_seen_at": "2026-11-01T00:00:00Z",
            "last_seen_at": "2026-11-01T00:00:00Z",
        },
    )
    # Status should be 201 Created (NOT 403 Forbidden)
    assert resp.status_code == status.HTTP_201_CREATED


def test_csrf_origin_middleware_validation() -> None:
    """Verify CSRF Origin middleware blocks untrusted origins and protects mutations."""
    settings = Settings(
        env="production",
        trusted_origins=["http://127.0.0.1:8080", "https://app.veltrix.internal"],
        master_key_secret="a_sufficiently_long_production_key_secret_32bytes",
        jwt_secret="a_sufficiently_long_production_jwt_secret_32bytes",
        bootstrap_admin_password="ProductionAdminPassword123!",
    )

    test_app = FastAPI()
    test_app.add_middleware(CSRFOriginMiddleware, settings=settings)

    @test_app.get("/api/safe")
    def safe_endpoint() -> dict[str, str]:
        return {"status": "ok"}

    @test_app.post("/api/mutate")
    def mutate_endpoint() -> dict[str, str]:
        return {"status": "mutated"}

    client = TestClient(test_app)

    # 1. Safe GET methods pass through even with untrusted origin
    resp_get = client.get("/api/safe", headers={"Origin": "https://malicious-attacker.com"})
    assert resp_get.status_code == status.HTTP_200_OK

    # 2. Mutating POST with untrusted Origin is blocked with 403
    resp_bad = client.post("/api/mutate", headers={"Origin": "https://malicious-attacker.com"})
    assert resp_bad.status_code == status.HTTP_403_FORBIDDEN
    assert resp_bad.json() == {"detail": "CSRF: Origin not allowed"}

    # 3. Mutating POST with configured trusted Origin succeeds
    resp_good = client.post("/api/mutate", headers={"Origin": "https://app.veltrix.internal"})
    assert resp_good.status_code == status.HTTP_200_OK
    assert resp_good.json() == {"status": "mutated"}

    # 4. Mutating POST with loopback Origin succeeds
    resp_loopback = client.post("/api/mutate", headers={"Origin": "http://127.0.0.1:8080"})
    assert resp_loopback.status_code == status.HTTP_200_OK

    # 5. Mutating POST with untrusted Referer is blocked
    resp_bad_ref = client.post("/api/mutate", headers={"Referer": "https://evil.com/phishing/link"})
    assert resp_bad_ref.status_code == status.HTTP_403_FORBIDDEN
    assert resp_bad_ref.json() == {"detail": "CSRF: Origin not allowed"}

    # 6. Mutating POST with trusted Referer succeeds
    resp_good_ref = client.post(
        "/api/mutate", headers={"Referer": "https://app.veltrix.internal/dashboard"}
    )
    assert resp_good_ref.status_code == status.HTTP_200_OK

    # 7. Mutating POST with explicit Bearer token succeeds without Origin
    resp_bearer = client.post("/api/mutate", headers={"Authorization": "Bearer veltrix_pat_123456"})
    assert resp_bearer.status_code == status.HTTP_200_OK
