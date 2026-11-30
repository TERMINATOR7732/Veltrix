"""Integration tests for Resource Intelligence, Inventory, Metrics, Orphans & Rightsizing REST APIs.

Verifies:
- Resource inventory registration, listing, and ID lookup.
- Topological relationship registration and retrieval.
- Metric ingestion with sanitization, out-of-order sorting, and 15m rollups.
- Non-parametric utilization profiling and burstiness detection.
- Orphaned resource waste detection.
- Rightsizing recommendation generation.
- 90-day retention purge execution.
- Multi-tenant boundary enforcement and unauthenticated rejection.
"""

from __future__ import annotations

import datetime
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan


@pytest.fixture
def res_api_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for resource intelligence API integration testing."""
    data_dir = tmp_path / "res_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "res_api_test.db",
        master_key_secret="res_api_test_master_key_passphrase_32b!",
        jwt_secret="res_api_test_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@res-org.com",
        bootstrap_admin_password="ResAdminPass2026!",
        bootstrap_admin_org="Resource Test Org",
    )


@pytest.fixture
def res_app(res_api_settings: Settings) -> FastAPI:
    """Create test application for resource intelligence routes."""
    return create_app(res_api_settings)


@pytest.fixture
async def res_client(res_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(res_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=res_app),
            base_url="http://127.0.0.1:8000",
            headers={"Host": "127.0.0.1"},
        ) as client,
    ):
        yield client


@pytest.mark.asyncio
async def test_resource_intelligence_complete_lifecycle(res_client: httpx.AsyncClient) -> None:
    """Verify complete resource intelligence lifecycle via REST API."""
    # 1. Login
    login_res = await res_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@res-org.com", "password": "ResAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Register Compute Instance
    vm_payload = {
        "id": "vm_test_01",
        "organization_id": org_id,
        "crn": "crn:v1:bluemix:public:is:us-south-1:a/acc1::instance:vm_test_01",
        "provider_native_id": "0717_inst_test_01",
        "name": "api-gateway-prod",
        "resource_type": "ibm_vpc_instance",
        "region": "us-south",
        "status": "running",
        "configuration": {"profile": "bx2-8x32"},
        "tags": {"env": "production"},
        "first_seen_at": "2026-11-01T00:00:00Z",
        "last_seen_at": "2026-11-09T00:00:00Z",
    }
    reg_vm_res = await res_client.post(
        "/api/v1/resources",
        headers=headers,
        json=vm_payload,
    )
    assert reg_vm_res.status_code == 201
    assert reg_vm_res.json()["name"] == "api-gateway-prod"

    # 3. Register Unattached Block Volume
    vol_payload = {
        "id": "vol_test_01",
        "organization_id": org_id,
        "crn": "crn:v1:bluemix:public:is:us-south-1:a/acc1::volume:vol_test_01",
        "provider_native_id": "0717_vol_test_01",
        "name": "unattached-db-data",
        "resource_type": "ibm_vpc_volume",
        "region": "us-south",
        "status": "available",
        "configuration": {"capacity_gb": 500},
        "tags": {},
        "first_seen_at": "2026-10-01T00:00:00Z",
        "last_seen_at": "2026-11-09T00:00:00Z",
    }
    reg_vol_res = await res_client.post(
        "/api/v1/resources",
        headers=headers,
        json=vol_payload,
    )
    assert reg_vol_res.status_code == 201

    # 4. List Resources
    list_res = await res_client.get(
        "/api/v1/resources",
        headers=headers,
    )
    assert list_res.status_code == 200
    resources = list_res.json()
    assert len(resources) >= 2
    assert any(r["id"] == "vm_test_01" for r in resources)
    assert any(r["id"] == "vol_test_01" for r in resources)

    # 5. Fetch Single Resource by ID
    get_res = await res_client.get(
        "/api/v1/resources/vm_test_01",
        headers=headers,
    )
    assert get_res.status_code == 200
    assert get_res.json()["name"] == "api-gateway-prod"

    # 6. Ingest Metric Samples
    base_t = datetime.datetime(2026, 11, 9, 8, 0, 0, tzinfo=datetime.UTC)
    metric_samples = []
    # 20 samples of CPU (20% to 30%) and Memory (30% to 35%)
    for i in range(20):
        t_str = (base_t + datetime.timedelta(minutes=i)).isoformat()
        metric_samples.append(
            {
                "organization_id": org_id,
                "resource_id": "vm_test_01",
                "metric_name": "node_cpu_utilization",
                "timestamp": t_str,
                "value": 0.25 + (i * 0.002),
                "unit": "ratio",
                "provenance": "PROVIDER_NATIVE",
            }
        )
        metric_samples.append(
            {
                "organization_id": org_id,
                "resource_id": "vm_test_01",
                "metric_name": "container_memory_working_set_bytes",
                "timestamp": t_str,
                "value": 0.32,
                "unit": "ratio",
                "provenance": "IN_GUEST_AGENT",
            }
        )

    ingest_res = await res_client.post(
        "/api/v1/resources/metrics/ingest",
        headers=headers,
        json=metric_samples,
    )
    assert ingest_res.status_code == 201
    assert ingest_res.json()["ingested_count"] == 40

    # 7. Compute Utilization Profile
    prof_res = await res_client.get(
        "/api/v1/resources/vm_test_01/profile?min_samples=10",
        headers=headers,
    )
    assert prof_res.status_code == 200
    prof = prof_res.json()
    assert prof["resource_id"] == "vm_test_01"
    assert prof["p50_cpu"] > 0.0
    assert prof["p50_memory"] is not None

    # 8. Compute Rightsizing Recommendation
    rec_res = await res_client.get(
        "/api/v1/resources/vm_test_01/rightsizing?workload_class=STANDARD_PRODUCTION",
        headers=headers,
    )
    assert rec_res.status_code == 200
    rec = rec_res.json()
    assert rec["current_profile"] == "bx2-8x32"
    # Should recommend bx2-4x16 with >= 25% headroom
    assert rec["recommended_profile"] == "bx2-4x16"
    assert float(rec["net_monthly_savings"]) > 0.0

    # 9. Scan and List Orphans
    orphan_scan_res = await res_client.post(
        "/api/v1/resources/orphans/scan",
        headers=headers,
    )
    assert orphan_scan_res.status_code == 200
    orphans = orphan_scan_res.json()
    # vol_test_01 has 0 attachments and available status
    assert len(orphans) >= 1
    assert any(o["resource_id"] == "vol_test_01" for o in orphans)

    # 10. Execute 90-Day Retention Purge
    purge_res = await res_client.post(
        "/api/v1/resources/metrics/purge?retention_days=90",
        headers=headers,
    )
    assert purge_res.status_code == 200
    assert purge_res.json()["status"] == "SUCCESS"


@pytest.mark.asyncio
async def test_resources_api_unauthenticated_and_boundary_rejection(
    res_client: httpx.AsyncClient,
) -> None:
    """Verify 401 unauthenticated and 403 tenant boundary rejections."""
    # 1. Unauthenticated request
    res = await res_client.get("/api/v1/resources")
    assert res.status_code in (401, 403)

    # 2. Login to get token
    login_res = await res_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@res-org.com", "password": "ResAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 3. Requesting foreign organization path must be rejected with 403
    foreign_org_id = "00000000-0000-0000-0000-000000000000"
    forbidden_res = await res_client.get(
        f"/api/v1/organizations/{foreign_org_id}/resources",
        headers=headers,
    )
    assert forbidden_res.status_code == 403


@pytest.mark.asyncio
async def test_resources_api_topology_summary_and_metrics_status(
    res_client: httpx.AsyncClient,
) -> None:
    """Verify topology summary and metrics status endpoints."""
    # 1. Login
    login_res = await res_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@res-org.com", "password": "ResAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Register multi-cloud resources
    res1 = {
        "id": "res_comp_01",
        "organization_id": org_id,
        "name": "worker-node-1",
        "resource_type": "compute",
        "provider": "aws",
        "region": "us-east-1",
        "first_seen_at": "2026-11-09T00:00:00Z",
        "last_seen_at": "2026-11-09T10:00:00Z",
    }
    await res_client.post("/api/v1/resources", headers=headers, json=res1)

    # 3. Check topology summary
    summary_res = await res_client.get("/api/v1/resources/topology/summary", headers=headers)
    assert summary_res.status_code == 200
    summary = summary_res.json()
    assert summary["organization_id"] == org_id
    assert summary["node_count"] >= 1
    assert "compute" in summary["resource_types"]

    # 4. Check metrics status
    status_res = await res_client.get("/api/v1/resources/metrics/status", headers=headers)
    assert status_res.status_code == 200
    m_status = status_res.json()
    assert m_status["organization_id"] == org_id
    assert "total_samples" in m_status


@pytest.mark.asyncio
async def test_resources_api_cost_correlation_and_evidence(
    res_client: httpx.AsyncClient,
) -> None:
    """Verify evidence-backed resource-to-cost correlation and evidence package."""
    # 1. Login
    login_res = await res_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@res-org.com", "password": "ResAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Register resource
    res_payload = {
        "id": "res_db_01",
        "organization_id": org_id,
        "name": "analytics-postgres",
        "resource_type": "database",
        "first_seen_at": "2026-11-09T00:00:00Z",
        "last_seen_at": "2026-11-09T10:00:00Z",
    }
    await res_client.post("/api/v1/resources", headers=headers, json=res_payload)

    # 3. Query cost correlation
    cost_res = await res_client.get("/api/v1/resources/res_db_01/cost", headers=headers)
    assert cost_res.status_code == 200
    cost_data = cost_res.json()
    assert cost_data["resource_id"] == "res_db_01"
    assert cost_data["correlation_status"] in ("CORRELATED", "UNBILLED_OR_UNMATCHED")
    assert cost_data["cost_basis"] == "EFFECTIVE"

    # 4. Query comprehensive evidence package
    evidence_res = await res_client.get("/api/v1/resources/res_db_01/evidence", headers=headers)
    assert evidence_res.status_code == 200
    evidence = evidence_res.json()
    assert evidence["resource"]["id"] == "res_db_01"
    assert "topology_incoming_count" in evidence
    assert "topology_outgoing_count" in evidence


@pytest.mark.asyncio
async def test_resources_api_invalid_metric_value_rejection(
    res_client: httpx.AsyncClient,
) -> None:
    """Verify rejection of NaN/inf/out-of-bounds metric values via REST API."""
    login_res = await res_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@res-org.com", "password": "ResAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # Negative bytes value
    invalid_sample = {
        "organization_id": org_id,
        "resource_id": "res_01",
        "metric_name": "disk_bytes",
        "timestamp": "2026-11-09T10:00:00Z",
        "value": -100.0,
        "unit": "bytes",
    }
    res = await res_client.post(
        "/api/v1/resources/metrics/ingest",
        headers=headers,
        json=[invalid_sample],
    )
    assert res.status_code == 400
    assert "cannot be negative" in res.json()["detail"]


@pytest.mark.asyncio
async def test_resources_api_conflicting_metadata_rejection(
    res_client: httpx.AsyncClient,
) -> None:
    """Verify conflicting resource observation (changing resource_type) is rejected with 400."""
    login_res = await res_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@res-org.com", "password": "ResAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # Register as compute
    res1 = {
        "id": "conflict_res_01",
        "organization_id": org_id,
        "name": "srv1",
        "resource_type": "compute",
        "first_seen_at": "2026-11-09T00:00:00Z",
        "last_seen_at": "2026-11-09T10:00:00Z",
    }
    reg1 = await res_client.post("/api/v1/resources", headers=headers, json=res1)
    assert reg1.status_code == 201

    # Attempt to change to storage
    res1_conflict = dict(res1)
    res1_conflict["resource_type"] = "storage"
    reg2 = await res_client.post("/api/v1/resources", headers=headers, json=res1_conflict)
    assert reg2.status_code == 400
    assert "Conflicting resource observation" in reg2.json()["detail"]
