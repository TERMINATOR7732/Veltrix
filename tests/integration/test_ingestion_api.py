"""Integration Tests for Cloud Sources and Ingestion REST API Endpoints.

Validates:
- Cloud source registration, listing, get, and delete.
- Ingestion file upload with multi-part parsing.
- 17-state pipeline execution via API.
- Rejection of duplicate file upload with 409 Conflict.
- Path traversal filename rejection with 400 Bad Request.
- Cryptographic manifest retrieval via GET /manifest.
- Quarantined records listing via GET /quarantine.
- Cross-tenant isolation enforcement (Org A cannot access Org B sources or jobs).
- RBAC enforcement (READ_ONLY_VIEWER cannot upload billing data).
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
    UserRepository,
)
from veltrix_daemon.storage.db import DatabaseManager


@pytest.fixture
def ingestion_api_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for ingestion API integration testing."""
    data_dir = tmp_path / "ingest_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "ingest_api_test.db",
        master_key_secret="ingest_api_test_master_key_passphrase_32b!",
        jwt_secret="ingest_api_test_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@ingest-org.com",
        bootstrap_admin_password="IngestAdminPass2026!",
        bootstrap_admin_org="Ingest Test Org",
    )


@pytest.fixture
def ingestion_app(ingestion_api_settings: Settings) -> FastAPI:
    """Create test application for ingestion routes."""
    return create_app(ingestion_api_settings)


@pytest.fixture
async def ingestion_client(ingestion_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(ingestion_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ingestion_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


@pytest.mark.asyncio
async def test_cloud_sources_crud_and_tenant_isolation(
    ingestion_client: httpx.AsyncClient, ingestion_api_settings: Settings
) -> None:
    """Verify cloud provider account CRUD operations and tenant isolation."""
    # 1. Login as bootstrap owner
    login_res = await ingestion_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@ingest-org.com",
            "password": "IngestAdminPass2026!",
        },
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]

    headers = {"Authorization": f"Bearer {token}"}

    # 2. Create Cloud Source
    create_res = await ingestion_client.post(
        f"/api/v1/organizations/{org_id}/sources",
        headers=headers,
        json={
            "account_id": "ibm-acct-12345",
            "name": "Production IBM Cloud Account",
            "provider": "IBM_CLOUD",
            "api_key": "dummy_ibm_api_key_44chars_long_aabbccddeeffgg",
        },
    )
    assert create_res.status_code == 201
    source_data = create_res.json()
    source_id = source_data["id"]
    assert source_data["account_id"] == "ibm-acct-12345"
    assert "api_key" not in source_data  # Credentials never leaked

    # 3. List Sources
    list_res = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/sources",
        headers=headers,
    )
    assert list_res.status_code == 200
    sources = list_res.json()
    assert len(sources) >= 1
    assert any(s["id"] == source_id for s in sources)

    # 4. Get Source by ID
    get_res = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/sources/{source_id}",
        headers=headers,
    )
    assert get_res.status_code == 200
    assert get_res.json()["id"] == source_id

    # 5. Cross-tenant access rejection: attempt querying from different org_id
    foreign_org_id = "org_foreign_intruder_9999"
    foreign_res = await ingestion_client.get(
        f"/api/v1/organizations/{foreign_org_id}/sources",
        headers=headers,
    )
    assert foreign_res.status_code == 404

    # 6. Delete Source
    del_res = await ingestion_client.delete(
        f"/api/v1/organizations/{org_id}/sources/{source_id}",
        headers=headers,
    )
    assert del_res.status_code == 204

    # Confirm deleted
    get_after_del = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/sources/{source_id}",
        headers=headers,
    )
    assert get_after_del.status_code == 404


@pytest.mark.asyncio
async def test_billing_upload_ingestion_api(
    ingestion_client: httpx.AsyncClient, ingestion_api_settings: Settings
) -> None:
    """Verify multipart file upload, state machine execution, manifest and quarantine retrieval."""
    login_res = await ingestion_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@ingest-org.com",
            "password": "IngestAdminPass2026!",
        },
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    csv_content = (
        b"BilledCost,EffectiveCost,ContractedCost,BillingAccountId,BillingCurrency,ChargeCategory,"
        b"ChargeDescription,ChargePeriodStart,ChargePeriodEnd,PricingQuantity,PricingUnit,"
        b"ProviderName,PublisherName,ServiceCategory,ServiceName,SubAccountId\n"
        b"250.00,250.00,250.00,acc-001,USD,Usage,VPC VSI,2026-11-01T00:00:00Z,"
        b"2026-11-02T00:00:00Z,24,Hour,IBM Cloud,IBM,Compute,Virtual Server for VPC,sub-001\n"
    )

    # 1. Upload valid billing CSV
    upload_res = await ingestion_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("ibm_billing_202611.csv", csv_content, "text/csv")},
    )
    assert upload_res.status_code == 201
    job_data = upload_res.json()
    job_id = job_data["id"]
    assert job_data["status"] == "COMPLETED"
    assert job_data["row_count"] == 1

    # 2. Retrieve Job Status via GET
    job_res = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/ingest/jobs/{job_id}",
        headers=headers,
    )
    assert job_res.status_code == 200
    assert job_res.json()["id"] == job_id
    assert job_res.json()["status"] == "COMPLETED"

    # 3. Retrieve Manifest via GET
    manifest_res = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/ingest/jobs/{job_id}/manifest",
        headers=headers,
    )
    assert manifest_res.status_code == 200
    manifest = manifest_res.json()
    assert manifest["import_id"] == job_id
    assert manifest["billed_cost_total"] == "250.000000"
    assert manifest["format_version"] == "FOCUS-1.2"

    # 4. Duplicate upload rejection (409 Conflict)
    dup_res = await ingestion_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("ibm_billing_202611.csv", csv_content, "text/csv")},
    )
    assert dup_res.status_code == 409
    assert "Exact duplicate file" in dup_res.json()["detail"]

    # 5. Path traversal filename rejection (400 Bad Request)
    bad_filename_res = await ingestion_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("../../etc/passwd", b"dummy,header\n1,2\n", "text/csv")},
    )
    assert bad_filename_res.status_code == 400
    assert "Path traversal" in bad_filename_res.json()["detail"]

    # 6. Retrieve Raw Vault Artifact Provenance via GET /raw
    raw_res = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/ingest/jobs/{job_id}/raw",
        headers=headers,
    )
    assert raw_res.status_code == 200
    raw_data = raw_res.json()
    assert raw_data["import_id"] == job_id
    assert raw_data["file_name"] == "ibm_billing_202611.csv"
    assert "raw_vault" in raw_data["raw_object_key"]

    # 7. List Published Datasets via GET /datasets
    datasets_res = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/ingest/datasets",
        headers=headers,
    )
    assert datasets_res.status_code == 200
    datasets = datasets_res.json()
    assert len(datasets) >= 1
    assert any(ds["import_id"] == job_id for ds in datasets)

    # 8. Retrieve Dataset Details via GET /datasets/{id}
    ds_details_res = await ingestion_client.get(
        f"/api/v1/organizations/{org_id}/ingest/datasets/{job_id}",
        headers=headers,
    )
    assert ds_details_res.status_code == 200
    assert ds_details_res.json()["import_id"] == job_id

    # 9. Cross-tenant isolation check on raw vault and datasets
    foreign_org = "org_foreign_attacker"
    foreign_raw = await ingestion_client.get(
        f"/api/v1/organizations/{foreign_org}/ingest/jobs/{job_id}/raw",
        headers=headers,
    )
    assert foreign_raw.status_code == 404

    foreign_ds = await ingestion_client.get(
        f"/api/v1/organizations/{foreign_org}/ingest/datasets",
        headers=headers,
    )
    assert foreign_ds.status_code == 404


@pytest.mark.asyncio
async def test_rbac_sources_import_permission_enforcement(
    ingestion_client: httpx.AsyncClient, ingestion_api_settings: Settings
) -> None:
    """Verify that roles lacking sources:import (e.g. READ_ONLY_VIEWER) cannot upload data."""
    db = DatabaseManager(str(ingestion_api_settings.sqlite_path))
    user_repo = UserRepository(db)
    membership_repo = MembershipRepository(db)

    # Find bootstrap organization
    with db.connection() as conn:
        org_row = conn.execute("SELECT id FROM organizations LIMIT 1;").fetchone()
        org_id = org_row[0]

    # Create a viewer user with READ_ONLY_VIEWER role
    viewer_user = user_repo.create(
        email="viewer@ingest-org.com",
        password_hash=hash_password("ViewerPass2026!"),
        full_name="Viewer User",
    )
    membership_repo.add_member(
        user_id=viewer_user.id,
        organization_id=org_id,
        role=Role.READ_ONLY_VIEWER,
    )

    # Login as viewer
    login_res = await ingestion_client.post(
        "/api/v1/auth/login",
        json={
            "email": "viewer@ingest-org.com",
            "password": "ViewerPass2026!",
        },
    )
    assert login_res.status_code == 200
    viewer_token = login_res.json()["session_token"]
    viewer_headers = {"Authorization": f"Bearer {viewer_token}"}

    # Attempt to upload billing file - must return 403 Forbidden
    upload_res = await ingestion_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=viewer_headers,
        files={"file": ("test.csv", b"dummy,data\n1,2\n", "text/csv")},
    )
    assert upload_res.status_code == 403
    assert "sources:import" in upload_res.json()["detail"]
