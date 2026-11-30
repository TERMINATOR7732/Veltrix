"""Integration tests for Analytics, Cost Explorer, and Spend OLAP REST API endpoints.

Tests:
- POST /api/v1/analytics/cost-explorer/query
- GET /api/v1/analytics/spend/daily
- GET /api/v1/analytics/spend/service
- GET /api/v1/analytics/spend/summary
- Cross-tenant isolation enforcement.
- Unauthenticated rejection (401).
- Query parameter validation rejection (400).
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
def analytics_api_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for analytics API integration testing."""
    data_dir = tmp_path / "analytics_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "analytics_api_test.db",
        master_key_secret="analytics_api_test_master_key_passphrase_32b!",
        jwt_secret="analytics_api_test_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@analytics-org.com",
        bootstrap_admin_password="AnalyticsAdminPass2026!",
        bootstrap_admin_org="Analytics Test Org",
    )


@pytest.fixture
def analytics_app(analytics_api_settings: Settings) -> FastAPI:
    """Create test application for analytics routes."""
    return create_app(analytics_api_settings)


@pytest.fixture
async def analytics_client(analytics_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(analytics_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=analytics_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


@pytest.mark.asyncio
async def test_analytics_api_lifecycle(analytics_client: httpx.AsyncClient) -> None:
    """Verify Cost Explorer, daily spend, service spend, and summary APIs with ingested data."""
    # 1. Login as bootstrap admin
    login_res = await analytics_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@analytics-org.com",
            "password": "AnalyticsAdminPass2026!",
        },
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Ingest billing data into the lakehouse
    header = (
        b"ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,"
        b"BillingAccountId,BillingCurrency,ServiceName,ServiceCategory,"
        b"ResourceId,RegionId,PricingQuantity,UsageQuantity\n"
    )
    r1 = (
        b"2026-10-10T00:00:00Z,2026-10-10T01:00:00Z,100.000000,90.000000,"
        b"acc-01,USD,Virtual Server for VPC,Compute,res-1,us-south,1.0,1.0\n"
    )
    r2 = (
        b"2026-10-11T00:00:00Z,2026-10-11T01:00:00Z,50.000000,45.000000,"
        b"acc-01,USD,Cloud Object Storage,Storage,res-2,us-south,100.0,100.0\n"
    )
    csv_content = header + r1 + r2

    upload_res = await analytics_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("billing_oct.csv", io.BytesIO(csv_content), "text/csv")},
    )
    assert upload_res.status_code in (200, 201)

    # 3. POST /api/v1/analytics/cost-explorer/query
    query_payload = {
        "start_date": "2026-10-01",
        "end_date": "2026-10-31",
        "granularity": "DAILY",
        "dimensions": ["ServiceName", "RegionId"],
        "metrics": ["EffectiveCost", "BilledCost"],
    }
    ce_res = await analytics_client.post(
        "/api/v1/analytics/cost-explorer/query",
        headers=headers,
        json=query_payload,
    )
    assert ce_res.status_code == 200
    ce_data = ce_res.json()
    assert Decimal(ce_data["total"]["EffectiveCost"]) == Decimal("135.000000")
    assert Decimal(ce_data["total"]["BilledCost"]) == Decimal("150.000000")
    assert ce_data["reconciliation_conserved"] is True
    assert len(ce_data["data"]) == 2

    # 4. GET /api/v1/analytics/spend/daily
    daily_res = await analytics_client.get(
        "/api/v1/analytics/spend/daily?start_date=2026-10-01&end_date=2026-10-31",
        headers=headers,
    )
    assert daily_res.status_code == 200
    daily_items = daily_res.json()
    assert len(daily_items) == 2
    assert daily_items[0]["date"] == "2026-10-10"
    assert Decimal(daily_items[0]["effective_cost"]) == Decimal("90.000000")

    # 5. GET /api/v1/analytics/spend/service
    svc_res = await analytics_client.get(
        "/api/v1/analytics/spend/service?start_date=2026-10-01&end_date=2026-10-31",
        headers=headers,
    )
    assert svc_res.status_code == 200
    svc_items = svc_res.json()
    assert len(svc_items) == 2
    assert svc_items[0]["service_name"] == "Virtual Server for VPC"
    assert Decimal(svc_items[0]["effective_cost"]) == Decimal("90.000000")

    # 6. GET /api/v1/analytics/spend/summary
    summary_res = await analytics_client.get(
        "/api/v1/analytics/spend/summary?start_date=2026-10-01&end_date=2026-10-31",
        headers=headers,
    )
    assert summary_res.status_code == 200
    summary_data = summary_res.json()
    assert Decimal(summary_data["total_effective_cost"]) == Decimal("135.000000")
    assert Decimal(summary_data["total_billed_cost"]) == Decimal("150.000000")
    assert len(summary_data["top_services"]) == 2


@pytest.mark.asyncio
async def test_analytics_cross_tenant_isolation(analytics_client: httpx.AsyncClient) -> None:
    """Verify tenant cannot query another organization's analytics."""
    login_res = await analytics_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@analytics-org.com",
            "password": "AnalyticsAdminPass2026!",
        },
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Query with another organization's ID in path
    bad_org_res = await analytics_client.post(
        "/api/v1/organizations/org_other_tenant_id/analytics/cost-explorer/query",
        headers=headers,
        json={
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
        },
    )
    assert bad_org_res.status_code == 403


@pytest.mark.asyncio
async def test_analytics_unauthenticated_rejection(analytics_client: httpx.AsyncClient) -> None:
    """Verify unauthenticated requests are rejected with 401 Unauthorized."""
    res = await analytics_client.get(
        "/api/v1/analytics/spend/daily?start_date=2026-10-01&end_date=2026-10-31"
    )
    assert res.status_code == 401


@pytest.mark.asyncio
async def test_analytics_invalid_query_validation(analytics_client: httpx.AsyncClient) -> None:
    """Verify invalid dimension query returns 400 Bad Request."""
    login_res = await analytics_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@analytics-org.com",
            "password": "AnalyticsAdminPass2026!",
        },
    )
    token = login_res.json()["session_token"]
    headers = {"Authorization": f"Bearer {token}"}

    res = await analytics_client.post(
        "/api/v1/analytics/cost-explorer/query",
        headers=headers,
        json={
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
            "dimensions": ["IllegalColumn;--"],
        },
    )
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_analytics_new_ms05_endpoints(analytics_client: httpx.AsyncClient) -> None:
    """Verify charge-category, period-comparison, dimensions, and readiness APIs."""
    login_res = await analytics_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@analytics-org.com",
            "password": "AnalyticsAdminPass2026!",
        },
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Ingest sample data for September and October as separate monthly partitions
    sept_csv = (
        b"ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,"
        b"BillingAccountId,BillingCurrency,ServiceName,ServiceCategory,"
        b"ResourceId,RegionId,PricingQuantity,UsageQuantity,ChargeCategory\n"
        b"2026-09-15T00:00:00Z,2026-09-15T01:00:00Z,80.000000,75.000000,"
        b"acc-01,USD,Virtual Server for VPC,Compute,res-1,us-south,1.0,1.0,Usage\n"
    )
    oct_csv = (
        b"ChargePeriodStart,ChargePeriodEnd,BilledCost,EffectiveCost,"
        b"BillingAccountId,BillingCurrency,ServiceName,ServiceCategory,"
        b"ResourceId,RegionId,PricingQuantity,UsageQuantity,ChargeCategory\n"
        b"2026-10-15T00:00:00Z,2026-10-15T01:00:00Z,120.000000,110.000000,"
        b"acc-01,USD,Virtual Server for VPC,Compute,res-1,us-south,1.0,1.0,Usage\n"
    )
    res_sept = await analytics_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("billing_sept.csv", io.BytesIO(sept_csv), "text/csv")},
    )
    assert res_sept.status_code in (200, 201)

    res_oct = await analytics_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": ("billing_oct.csv", io.BytesIO(oct_csv), "text/csv")},
    )
    assert res_oct.status_code in (200, 201)

    # 2. GET /api/v1/analytics/spend/charge-category
    cc_res = await analytics_client.get(
        "/api/v1/analytics/spend/charge-category?start_date=2026-09-01&end_date=2026-10-31",
        headers=headers,
    )
    assert cc_res.status_code == 200
    cc_items = cc_res.json()
    assert len(cc_items) >= 1
    assert cc_items[0]["charge_category"] == "Usage"

    # 3. GET /api/v1/analytics/spend/period-comparison
    comp_res = await analytics_client.get(
        "/api/v1/analytics/spend/period-comparison?base_period=2026-09&comparison_period=2026-10",
        headers=headers,
    )
    assert comp_res.status_code == 200
    comp_data = comp_res.json()
    assert comp_data["base_period"] == "2026-09"
    assert comp_data["comparison_period"] == "2026-10"
    assert Decimal(comp_data["base_total_effective"]) == Decimal("75.000000")
    assert Decimal(comp_data["comparison_total_effective"]) == Decimal("110.000000")
    assert Decimal(comp_data["net_delta"]) == Decimal("35.000000")

    # 4. GET /api/v1/analytics/dimensions
    dim_res = await analytics_client.get(
        "/api/v1/analytics/dimensions",
        headers=headers,
    )
    assert dim_res.status_code == 200
    dim_data = dim_res.json()
    assert dim_data["count"] > 10
    dim_names = [d["name"] for d in dim_data["dimensions"]]
    assert "ServiceName" in dim_names
    assert "ChargeCategory" in dim_names
    assert "BillingCurrency" in dim_names

    # 5. GET /api/v1/analytics/readiness
    readiness_res = await analytics_client.get(
        "/api/v1/analytics/readiness",
        headers=headers,
    )
    assert readiness_res.status_code == 200
    r_data = readiness_res.json()
    assert r_data["is_ready"] is True
    assert r_data["total_partitions"] >= 1
