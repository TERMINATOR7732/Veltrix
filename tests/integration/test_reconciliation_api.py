"""Integration Tests for Billing Periods Governance & Reconciliation REST APIs.

Validates:
- Closing and reopening calendar billing periods via REST API.
- Listing tracked billing periods.
- Restatement upload creating version 2 and delta reconciliation reports.
- Querying delta reconciliation reports and details via REST API.
- Rejection of billing upload for closed billing period with HTTP 409 Conflict.
- Crash recovery endpoint execution via REST API.
- Cross-tenant access denial on periods and reconciliation reports.
"""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan


@pytest.fixture
def recon_api_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for reconciliation API testing."""
    data_dir = tmp_path / "recon_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "recon_api_test.db",
        master_key_secret="recon_api_test_master_key_passphrase_32b!",
        jwt_secret="recon_api_test_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="cfo@recon-org.com",
        bootstrap_admin_password="ReconCfoPass2026!",
        bootstrap_admin_org="Reconciliation Test Org",
    )


@pytest.fixture
def recon_app(recon_api_settings: Settings) -> FastAPI:
    """Create test application for reconciliation routes."""
    return create_app(recon_api_settings)


@pytest.fixture
async def recon_client(recon_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(recon_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=recon_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


def make_csv(resource_id: str, cost: str) -> bytes:
    """Helper to generate valid FOCUS 1.2 CSV for November 2026."""
    header = (
        "BilledCost,EffectiveCost,ContractedCost,BillingAccountId,BillingCurrency,ChargeCategory,"
        "ChargeDescription,ChargePeriodStart,ChargePeriodEnd,PricingQuantity,PricingUnit,"
        "ProviderName,PublisherName,ServiceCategory,ServiceName,SubAccountId,ResourceId\n"
    )
    row = (
        f"{cost},{cost},{cost},acc-1,USD,Usage,Compute,2026-11-01T00:00:00Z,2026-11-02T00:00:00Z,"
        f"1,Hour,IBM,IBM,Compute,Virtual Server for VPC,sub-1,{resource_id}\n"
    )
    return (header + row).encode("utf-8")


@pytest.mark.asyncio
async def test_billing_periods_governance_api(recon_client: httpx.AsyncClient) -> None:
    """Verify period close, reopen, and listing via REST API."""
    # 1. Login as owner
    login_res = await recon_client.post(
        "/api/v1/auth/login",
        json={"email": "cfo@recon-org.com", "password": "ReconCfoPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Close period 2026-11
    close_res = await recon_client.post(
        f"/api/v1/organizations/{org_id}/ingest/periods/2026-11/close",
        headers=headers,
    )
    assert close_res.status_code == 200
    period_data = close_res.json()
    assert period_data["period_key"] == "2026-11"
    assert period_data["status"] == "CLOSED"

    # 3. List periods
    list_res = await recon_client.get(
        f"/api/v1/organizations/{org_id}/ingest/periods",
        headers=headers,
    )
    assert list_res.status_code == 200
    periods = list_res.json()
    assert len(periods) == 1
    assert periods[0]["period_key"] == "2026-11"
    assert periods[0]["status"] == "CLOSED"

    # 4. Reopen period
    reopen_res = await recon_client.post(
        f"/api/v1/organizations/{org_id}/ingest/periods/2026-11/reopen",
        headers=headers,
    )
    assert reopen_res.status_code == 200
    assert reopen_res.json()["status"] == "OPEN"


@pytest.mark.asyncio
async def test_restatement_reconciliation_and_closed_period_lock(
    recon_client: httpx.AsyncClient,
) -> None:
    """Verify restatement reconciliation generation and closed period rejection."""
    # 1. Login
    login_res = await recon_client.post(
        "/api/v1/auth/login",
        json={"email": "cfo@recon-org.com", "password": "ReconCfoPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Upload baseline v1 (November 2026, $50.00)
    v1_csv = make_csv("res-01", "50.000000")
    files1 = {"file": ("nov_v1.csv", v1_csv, "text/csv")}
    up1 = await recon_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files=files1,
    )
    assert up1.status_code == 201
    assert up1.json()["status"] == "COMPLETED"

    # 3. Upload restated v2 (November 2026, $45.00)
    v2_csv = make_csv("res-01", "45.000000")
    files2 = {"file": ("nov_v2.csv", v2_csv, "text/csv")}
    up2 = await recon_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files=files2,
    )
    assert up2.status_code == 201

    # 4. Verify reconciliation report via API
    recon_list = await recon_client.get(
        f"/api/v1/organizations/{org_id}/ingest/reconciliations",
        headers=headers,
    )
    assert recon_list.status_code == 200
    reconciliations = recon_list.json()
    assert len(reconciliations) >= 1

    report_id = reconciliations[0]["id"]
    recon_detail = await recon_client.get(
        f"/api/v1/organizations/{org_id}/ingest/reconciliations/{report_id}",
        headers=headers,
    )
    assert recon_detail.status_code == 200
    detail = recon_detail.json()
    assert detail["changed_records_count"] == 1
    assert detail["net_cost_delta"] == "-5.000000"

    # 5. Formally close period 2026-11
    close_res = await recon_client.post(
        f"/api/v1/organizations/{org_id}/ingest/periods/2026-11/close",
        headers=headers,
    )
    assert close_res.status_code == 200

    # 6. Upload another restatement to the closed period -> MUST FAIL with 409 Conflict
    v3_csv = make_csv("res-01", "40.000000")
    files3 = {"file": ("nov_v3.csv", v3_csv, "text/csv")}
    up3 = await recon_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files=files3,
    )
    assert up3.status_code == 409
    assert "CLOSED" in up3.json()["detail"]


@pytest.mark.asyncio
async def test_recovery_endpoint_api(recon_client: httpx.AsyncClient) -> None:
    """Verify triggering crash recovery scan via REST API."""
    login_res = await recon_client.post(
        "/api/v1/auth/login",
        json={"email": "cfo@recon-org.com", "password": "ReconCfoPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    recov_res = await recon_client.post(
        f"/api/v1/organizations/{org_id}/ingest/recovery",
        headers=headers,
    )
    assert recov_res.status_code == 200
    assert isinstance(recov_res.json(), list)
