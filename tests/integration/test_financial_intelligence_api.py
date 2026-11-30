"""Integration tests for Financial Intelligence, Allocation, Anomaly & Forecast REST Endpoints.

Verifies:
- Cost allocation rule creation, listing, and execution via REST API.
- CUSUM cost anomaly detection and listing via REST API.
- End-of-month run-rate and multi-step forecasting via REST API.
- Financial KPI and unit economics endpoint via REST API.
- Tenant isolation and unauthenticated rejection (401/403).
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan


@pytest.fixture
def fin_api_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for financial intelligence API integration testing."""
    data_dir = tmp_path / "fin_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "fin_api_test.db",
        master_key_secret="fin_api_test_master_key_passphrase_32b!",
        jwt_secret="fin_api_test_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@fin-org.com",
        bootstrap_admin_password="FinAdminPass2026!",
        bootstrap_admin_org="Financial Test Org",
    )


@pytest.fixture
def fin_app(fin_api_settings: Settings) -> FastAPI:
    """Create test application for financial intelligence routes."""
    return create_app(fin_api_settings)


@pytest.fixture
async def fin_client(fin_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(fin_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fin_app),
            base_url="http://127.0.0.1:8000",
            headers={"Host": "127.0.0.1"},
        ) as client,
    ):
        yield client


@pytest.mark.asyncio
async def test_financial_allocation_lifecycle(fin_client: httpx.AsyncClient) -> None:
    """Verify complete cost allocation lifecycle: rule creation -> listing -> execution."""
    # 1. Login
    login_res = await fin_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@fin-org.com", "password": "FinAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    assert len(org_id) > 0
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Create allocation rule
    rule_payload = {
        "name": "Platform Shared Split",
        "rule_type": "FIXED_PERCENTAGE",
        "filter_predicates": {"ServiceName": "Cloud Object Storage"},
        "targets": [
            {"target_id": "team_core", "target_name": "Core Team", "percentage": 60.0},
            {"target_id": "team_edge", "target_name": "Edge Team", "percentage": 40.0},
        ],
        "effective_start_date": "2026-10-01",
    }
    create_res = await fin_client.post(
        "/api/v1/analytics/allocations/rules",
        headers=headers,
        json=rule_payload,
    )
    assert create_res.status_code == 201
    rule_data = create_res.json()
    rule_id = rule_data["id"]
    assert rule_data["name"] == "Platform Shared Split"

    # 3. List allocation rules
    list_res = await fin_client.get(
        "/api/v1/analytics/allocations/rules",
        headers=headers,
    )
    assert list_res.status_code == 200
    rules = list_res.json()
    assert len(rules) >= 1
    assert any(r["id"] == rule_id for r in rules)

    # 4. Execute allocation run
    exec_payload = {
        "rule_id": rule_id,
        "billing_period": "2026-10",
        "source_cost_override": "1000.000000",
    }
    exec_res = await fin_client.post(
        "/api/v1/analytics/allocations/execute",
        headers=headers,
        json=exec_payload,
    )
    assert exec_res.status_code == 200
    run_report = exec_res.json()
    assert run_report["is_conserved"] is True
    assert run_report["total_source_cost"] == "1000.000000"
    assert run_report["total_allocated_cost"] == "1000.000000"
    assert len(run_report["shares"]) == 2

    # 5. List historical allocation runs
    runs_res = await fin_client.get(
        "/api/v1/analytics/allocations/runs",
        headers=headers,
    )
    assert runs_res.status_code == 200
    assert len(runs_res.json()) >= 1


@pytest.mark.asyncio
async def test_financial_anomalies_and_forecast_apis(fin_client: httpx.AsyncClient) -> None:
    """Verify anomaly detection, run-rate forecasting, and KPI endpoints."""
    # 1. Login
    login_res = await fin_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@fin-org.com", "password": "FinAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    assert len(org_id) > 0
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Ingest billing data into lakehouse
    cols = (
        "ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,"
        "BillingAccountId,BillingCurrency,ServiceName,ServiceCategory,"
        "ResourceId,RegionId,PricingQuantity,UsageQuantity\n"
    )
    csv_rows = [cols]
    for day in range(1, 20):
        d_str = f"2026-10-{day:02d}"
        row = (
            f"{d_str}T00:00:00Z,{d_str}T01:00:00Z,100.000000,90.000000,"
            "acc-01,USD,Virtual Server for VPC,Compute,res-1,us-south,1.0,1.0\n"
        )
        csv_rows.append(row)
    csv_bytes = "".join(csv_rows).encode("utf-8")

    upload_res = await fin_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("billing_oct.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert upload_res.status_code in (200, 201)

    # 3. Detect anomalies endpoint
    anom_res = await fin_client.post(
        "/api/v1/anomalies/detect?start_date=2026-10-01&end_date=2026-10-19",
        headers=headers,
    )
    assert anom_res.status_code == 200
    assert isinstance(anom_res.json(), list)

    # 4. List anomalies endpoint
    list_anom_res = await fin_client.get(
        "/api/v1/anomalies",
        headers=headers,
    )
    assert list_anom_res.status_code == 200

    # 5. Run-rate forecasting endpoint
    fc_res = await fin_client.get(
        "/api/v1/forecasts/run-rate",
        headers=headers,
    )
    assert fc_res.status_code == 200
    fc_data = fc_res.json()
    assert "status" in fc_data
    assert "winning_model" in fc_data
    assert "daily_forecasts" in fc_data

    # 6. Financial KPI endpoint
    kpi_res = await fin_client.get(
        "/api/v1/analytics/kpi?current_month=2026-10",
        headers=headers,
    )
    assert kpi_res.status_code == 200
    kpi_data = kpi_res.json()
    assert "mtd_spend" in kpi_data
    assert Decimal(kpi_data["mtd_spend"]) > Decimal("0")


@pytest.mark.asyncio
async def test_financial_api_unauthenticated_rejection(fin_client: httpx.AsyncClient) -> None:
    """Verify unauthenticated requests are rejected with 401 Unauthorized."""
    res1 = await fin_client.get("/api/v1/analytics/allocations/rules")
    assert res1.status_code == 401

    res2 = await fin_client.get("/api/v1/anomalies")
    assert res2.status_code == 401

    res3 = await fin_client.get("/api/v1/forecasts/run-rate")
    assert res3.status_code == 401

    res4 = await fin_client.get("/api/v1/analytics/kpi")
    assert res4.status_code == 401


@pytest.mark.asyncio
async def test_financial_modified_z_score_and_backtest_endpoints(
    fin_client: httpx.AsyncClient,
) -> None:
    """Verify Modified Z-Score anomaly detection and rolling-origin backtest REST endpoints."""
    # 1. Login
    login_res = await fin_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@fin-org.com", "password": "FinAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Ingest 25 days of billing data
    cols = (
        "ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,"
        "BillingAccountId,BillingCurrency,ServiceName,ServiceCategory,"
        "ResourceId,RegionId,PricingQuantity,UsageQuantity\n"
    )
    csv_rows = [cols]
    for day in range(1, 26):
        d_str = f"2026-10-{day:02d}"
        cost = "100.000000" if day != 18 else "850.000000"  # Spike on day 18
        row = (
            f"{d_str}T00:00:00Z,{d_str}T01:00:00Z,{cost},{cost},"
            "acc-01,USD,Virtual Server for VPC,Compute,res-1,us-south,1.0,1.0\n"
        )
        csv_rows.append(row)
    csv_bytes = "".join(csv_rows).encode("utf-8")

    upload_res = await fin_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("billing_oct_anom.csv", io.BytesIO(csv_bytes), "text/csv")},
    )
    assert upload_res.status_code in (200, 201)

    # 3. Detect anomalies with Modified Z-Score
    anom_res = await fin_client.post(
        "/api/v1/anomalies/detect?start_date=2026-10-01&end_date=2026-10-25"
        "&method=MODIFIED_Z_SCORE&cost_basis=EFFECTIVE&currency=USD&threshold=3.5",
        headers=headers,
    )
    assert anom_res.status_code == 200
    anomalies = anom_res.json()
    assert len(anomalies) >= 1
    oct18_anom = next((a for a in anomalies if a["anomaly_date"] == "2026-10-18"), None)
    assert oct18_anom is not None
    assert oct18_anom["direction"] == "SPIKE"
    assert oct18_anom["currency"] == "USD"
    assert oct18_anom["cost_basis"] == "EFFECTIVE"

    # 4. Execute rolling-origin backtest endpoint
    bt_res = await fin_client.post(
        "/api/v1/forecasts/backtest?start_date=2026-10-01&end_date=2026-10-25"
        "&min_train=14&horizon=7&step=7&phi=0.95&cost_basis=EFFECTIVE&currency=USD",
        headers=headers,
    )
    assert bt_res.status_code == 200
    bt_data = bt_res.json()
    assert bt_data["no_future_leakage_verified"] is True
    assert bt_data["folds_evaluated"] >= 1
    assert "average_wape" in bt_data
    assert "average_mase" in bt_data
    assert len(bt_data["folds"]) >= 1


@pytest.mark.asyncio
async def test_financial_api_cross_tenant_access_denial(
    fin_client: httpx.AsyncClient,
) -> None:
    """Verify that a tenant token cannot access another organization's financial routes."""
    # 1. Login
    login_res = await fin_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@fin-org.com", "password": "FinAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Access another organization's hierarchical anomaly endpoint
    foreign_org_id = "org_other_tenant_9999"
    denied_res = await fin_client.get(
        f"/api/v1/organizations/{foreign_org_id}/anomalies",
        headers=headers,
    )
    # Must be 403 Forbidden
    assert denied_res.status_code == 403
