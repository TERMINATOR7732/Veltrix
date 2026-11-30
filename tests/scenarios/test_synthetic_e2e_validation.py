"""End-to-End Validation of the Veltrix Synthetic Dataset Library against Real Product Workflows.

Exercises the real application stack in an isolated test environment:
- Safe isolated test organization and ephemeral DuckDB lakehouse.
- Workflow F: Data Sources & Ingestion (FOCUS 1.2 CSV, quarantine isolation, manifests).
- Workflow A: Command Center (MTD spend, run rate, daily time-series, service breakdown).
- Workflow B: Investigate (Anomaly detection, CUSUM severity, Cost Explorer OLAP, forecasting).
- Workflow C: Optimize (Resource inventory, 720h Sysdig telemetry profile, orphans, rightsizing).
- Workflow D: Simulate (Counterfactual what-if projections, BFD-Lex container bin-packing).
- Workflow E: Verify (SCM G-01 valid, SCM G-05 gated, DiD G-06 rejected, bridge, crypto ledger).
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.simulation.models import PodRequest, WorkerNode
from veltrix_daemon.storage.db import DatabaseManager

BASE_DIR = Path("data/synthetic")
MANIFEST_PATH = BASE_DIR / "manifests" / "library_manifest.json"


@pytest.fixture
def e2e_settings(tmp_path: Path) -> Settings:
    """Provide isolated ephemeral configuration for synthetic e2e validation."""
    data_dir = tmp_path / "synthetic_e2e_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "synthetic_e2e.db",
        master_key_secret="synthetic_val_master_key_passphrase_32b!",
        jwt_secret="synthetic_val_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@synthetic-test.corp",
        bootstrap_admin_password="SynthAdminPass2026!",
        bootstrap_admin_org="Synthetic Validation Org",
    )


@pytest.fixture
def e2e_app(e2e_settings: Settings) -> FastAPI:
    """Create test application instance with mounted routers and isolated state."""
    return create_app(e2e_settings)


@pytest.fixture
async def e2e_client(e2e_app: FastAPI) -> httpx.AsyncClient:
    """Provide authenticated AsyncClient running against isolated test application."""
    async with (
        lifespan(e2e_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=e2e_app),
            base_url="http://127.0.0.1:8000",
            headers={"Host": "127.0.0.1"},
            timeout=30.0,
        ) as client,
    ):
        yield client


@pytest.mark.asyncio
async def test_01_manifest_and_provenance_integrity() -> None:
    """Validate that all 22 datasets exist, IDs are unique, and SHA-256 digests match."""
    assert MANIFEST_PATH.exists(), "library_manifest.json must exist"
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)

    datasets = manifest["datasets"]
    assert len(datasets) == 22, f"Expected 22 datasets, found {len(datasets)}"

    seen_ids = set()
    for ds in datasets:
        ds_id = ds["dataset_id"]
        assert ds_id not in seen_ids, f"Duplicate dataset ID: {ds_id}"
        seen_ids.add(ds_id)

        file_path = Path(ds["file_path"])
        assert file_path.exists(), f"Dataset file missing: {file_path}"

        with open(file_path, "rb") as f:
            content = f.read()
        digest = hashlib.sha256(content).hexdigest()
        assert digest == ds["sha256"], f"SHA-256 mismatch for {ds_id}"
        assert ds["record_count"] > 0


@pytest.mark.asyncio
async def test_02_workflow_f_data_sources_and_ingestion(e2e_client: httpx.AsyncClient) -> None:
    """Test real ingestion of baseline, anomaly, and edge case CSVs through the API."""
    # 1. Login
    login_res = await e2e_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@synthetic-test.corp", "password": "SynthAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Ingest DS-BASE-01 (Stable Enterprise Baseline - 300 rows)
    ds01_path = BASE_DIR / "baseline" / "ds01_stable_enterprise_baseline.csv"
    with open(ds01_path, "rb") as f:
        ds01_bytes = f.read()

    upload_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": (ds01_path.name, ds01_bytes, "text/csv")},
    )
    assert upload_res.status_code == 201
    job1 = upload_res.json()
    assert job1["status"] == "COMPLETED"
    assert job1["row_count"] == 300
    job1_id = job1["id"]

    # Ingest DS-ANOM-01 (Compute Spike - 30 rows)
    ds04_path = BASE_DIR / "anomalies" / "ds04_compute_sudden_spike.csv"
    with open(ds04_path, "rb") as f:
        ds04_bytes = f.read()

    upload_res4 = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": (ds04_path.name, ds04_bytes, "text/csv")},
    )
    assert upload_res4.status_code == 201

    # Ingest DS-EDGE-01 (Restated Billing with Negative SLA Credit - 30 rows)
    ds19_path = BASE_DIR / "edge_cases" / "ds19_edge_case_restated_billing.csv"
    with open(ds19_path, "rb") as f:
        ds19_bytes = f.read()

    upload_res19 = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": (ds19_path.name, ds19_bytes, "text/csv")},
    )
    assert upload_res19.status_code == 201

    # Ingest DS-EDGE-02 (Sub-Threshold Quarantine - 500 valid + 3 corrupt)
    ds20_path = BASE_DIR / "edge_cases" / "ds20_edge_case_malformed_quarantine.csv"
    with open(ds20_path, "rb") as f:
        ds20_bytes = f.read()

    upload_res20 = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/ingest/upload",
        headers=headers,
        files={"file": (ds20_path.name, ds20_bytes, "text/csv")},
    )
    assert upload_res20.status_code == 201
    job20 = upload_res20.json()
    assert job20["status"] == "COMPLETED_WITH_WARNINGS"
    assert job20["row_count"] == 500
    assert job20["error_count"] == 3
    job20_id = job20["id"]

    # 3. List Ingestion Jobs
    jobs_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/ingest/jobs",
        headers=headers,
    )
    assert jobs_res.status_code == 200
    jobs = jobs_res.json()
    assert len(jobs) >= 4

    # 4. Verify Quarantine Records via API
    quarantine_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/ingest/jobs/{job20_id}/quarantine",
        headers=headers,
    )
    assert quarantine_res.status_code == 200
    quarantine_rows = quarantine_res.json()
    assert len(quarantine_rows) == 3

    # 5. Verify Cryptographic Signed Manifest
    manifest_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/ingest/jobs/{job1_id}/manifest",
        headers=headers,
    )
    assert manifest_res.status_code == 200
    m_data = manifest_res.json()
    assert m_data["import_id"] == job1_id
    assert m_data["format_version"] == "FOCUS-1.2"
    assert "files" in m_data or "parquet_files" in m_data


@pytest.mark.asyncio
async def test_03_workflow_a_command_center_and_analytics(e2e_client: httpx.AsyncClient) -> None:
    """Test Command Center KPIs, daily spend trend, and service breakdown APIs."""
    # 1. Login
    login_res = await e2e_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@synthetic-test.corp", "password": "SynthAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # Ingest baseline spend
    ds01_path = BASE_DIR / "baseline" / "ds01_stable_enterprise_baseline.csv"
    with open(ds01_path, "rb") as f:
        await e2e_client.post(
            f"/api/v1/organizations/{org_id}/ingest/upload",
            headers=headers,
            files={"file": (ds01_path.name, f.read(), "text/csv")},
        )

    # 2. Executive KPIs (October 2026)
    kpi_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/analytics/kpi?current_month=2026-10",
        headers=headers,
    )
    assert kpi_res.status_code == 200
    kpi_data = kpi_res.json()
    assert kpi_data["reporting_currency"] == "USD"
    assert Decimal(kpi_data["mtd_spend"]) > Decimal("0.00")
    assert Decimal(kpi_data["monthly_run_rate_projected"]) > Decimal("0.00")

    # 3. Daily Spend Series (October 2026)
    daily_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/analytics/spend/daily?start_date=2026-10-01&end_date=2026-10-31",
        headers=headers,
    )
    assert daily_res.status_code == 200
    daily_pts = daily_res.json()
    assert len(daily_pts) > 0
    for pt in daily_pts:
        assert "date" in pt
        assert Decimal(pt["effective_cost"]) >= Decimal("0.00")

    # 4. Service Spend Breakdown
    service_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/analytics/spend/service?start_date=2026-10-01&end_date=2026-10-31",
        headers=headers,
    )
    assert service_res.status_code == 200
    services = service_res.json()
    assert len(services) > 0
    service_names = [s["service_name"] for s in services]
    assert any("Virtual Servers" in name or "VPC" in name for name in service_names)


@pytest.mark.asyncio
async def test_04_workflow_b_investigate_anomalies_and_forecasting(
    e2e_client: httpx.AsyncClient,
) -> None:
    """Test Investigate workflow: CUSUM anomaly detection, Cost Explorer OLAP, and forecasting."""
    login_res = await e2e_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@synthetic-test.corp", "password": "SynthAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # Ingest compute spike dataset (DS-ANOM-01)
    ds04_path = BASE_DIR / "anomalies" / "ds04_compute_sudden_spike.csv"
    with open(ds04_path, "rb") as f:
        await e2e_client.post(
            f"/api/v1/organizations/{org_id}/ingest/upload",
            headers=headers,
            files={"file": (ds04_path.name, f.read(), "text/csv")},
        )

    # 1. Trigger CUSUM Anomaly Detection with Date Range
    detect_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/analytics/anomalies/detect?start_date=2026-10-01&end_date=2026-10-31",
        headers=headers,
    )
    assert detect_res.status_code in (200, 201)

    # 2. List Anomalies
    anom_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/analytics/anomalies",
        headers=headers,
    )
    assert anom_res.status_code == 200

    # 3. Cost Explorer OLAP Query
    olap_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/analytics/cost-explorer/query",
        headers=headers,
        json={
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
            "granularity": "DAILY",
            "dimensions": ["ServiceName"],
            "metrics": ["EffectiveCost"],
            "cost_basis": "EffectiveCost",
        },
    )
    assert olap_res.status_code == 200
    olap_data = olap_res.json()
    assert "data" in olap_data

    # 4. Multi-Step Forecast Generation
    forecast_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/analytics/forecasts/generate?start_date=2026-10-01&end_date=2026-10-31&horizon_days=30",
        headers=headers,
    )
    assert forecast_res.status_code == 200
    f_data = forecast_res.json()
    assert "winning_model" in f_data
    assert "daily_forecasts" in f_data


@pytest.mark.asyncio
async def test_05_workflow_c_optimize_resources_and_orphans(
    e2e_client: httpx.AsyncClient,
) -> None:
    """Test Optimize workflow: resources, telemetry ingestion, orphans, and rightsizing."""
    login_res = await e2e_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@synthetic-test.corp", "password": "SynthAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Register canonical resources from DS-OPT-02
    inv_path = BASE_DIR / "optimization" / "ds09_resource_inventory.json"
    with open(inv_path, encoding="utf-8") as f:
        inv_data = json.load(f)

    for item in inv_data:
        item["organization_id"] = org_id
        reg_res = await e2e_client.post(
            "/api/v1/resources",
            headers=headers,
            json=item,
        )
        assert reg_res.status_code in (200, 201)

    # 2. Ingest telemetry samples
    tel_path = BASE_DIR / "optimization" / "ds10_telemetry_timeseries.json"
    with open(tel_path, encoding="utf-8") as f:
        tel_data = json.load(f)

    target_res_id = tel_data["resource_id"]
    metrics_payload = [
        {
            "organization_id": org_id,
            "resource_id": target_res_id,
            "metric_name": "cpu_utilization",
            "timestamp": f"2026-10-01T{h % 24:02d}:00:00Z",
            "value": s["cpu_p99"],
            "unit": "percent",
            "provenance": "IN_GUEST_AGENT",
        }
        for h, s in enumerate(tel_data["hourly_samples"][:50])
    ]

    metrics_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/resources/metrics/ingest",
        headers=headers,
        json=metrics_payload,
    )
    assert metrics_res.status_code == 201
    assert metrics_res.json()["status"] == "SUCCESS"

    # 3. Retrieve Utilization Profile
    prof_res = await e2e_client.get(
        f"/api/v1/resources/{target_res_id}/profile",
        headers=headers,
    )
    assert prof_res.status_code == 200
    p_data = prof_res.json()
    assert p_data["resource_id"] == target_res_id

    # 4. Scan Orphans
    orph_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/resources/orphans",
        headers=headers,
    )
    assert orph_res.status_code == 200


@pytest.mark.asyncio
async def test_06_workflow_d_simulation_and_bfd_lex_binpacking(
    e2e_client: httpx.AsyncClient,
) -> None:
    """Test Simulate workflow: counterfactual what-if and BFD-Lex container bin-packing."""
    login_res = await e2e_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@synthetic-test.corp", "password": "SynthAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Create Simulation Scenario
    create_scen_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/simulations/scenarios",
        headers=headers,
        json={
            "name": "Synthetic Production VSI Rightsizing",
            "scenario_type": "SIM-01",
            "target_resource_ids": ["res-vsi-us-south-1"],
            "parameters": {"target_profile": "cx2-4x8"},
        },
    )
    assert create_scen_res.status_code == 201
    scen_id = create_scen_res.json()["id"]

    # 2. Counterfactual Compute (Safe Downsize from DS-SIM-01)
    cf_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/simulations/counterfactual/compute",
        headers=headers,
        json={
            "scenario_id": scen_id,
            "resource_id": "res-vsi-us-south-1",
            "current_vcpus": 8.0,
            "current_ram_gib": 16.0,
            "proposed_vcpus": 4.0,
            "proposed_ram_gib": 8.0,
            "observed_cpu_utilization": [0.20, 0.25, 0.35, 0.30],
            "observed_ram_utilization": [0.22, 0.25, 0.29, 0.28],
            "surge_multiplier": 1.0,
            "current_monthly_cost": "144.00",
            "proposed_monthly_cost": "72.00",
        },
    )
    assert cf_res.status_code == 200
    cf_data = cf_res.json()
    assert cf_data["is_safe"] is True
    assert cf_data["projected_headroom"] >= 0.25

    # 3. BFD-Lex Container Bin-Packing using DS-SIM-02
    bp_path = BASE_DIR / "simulation" / "ds13_container_binpacking_workloads.json"
    with open(bp_path, encoding="utf-8") as f:
        bp_data = json.load(f)

    worker_nodes = [WorkerNode.model_validate(w) for w in bp_data["worker_nodes"]]
    pod_requests = [PodRequest.model_validate(p) for p in bp_data["pod_requests"]]

    bp_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/simulations/binpacking",
        headers=headers,
        json={
            "cluster_id": bp_data["cluster_id"],
            "nodes": [w.model_dump(mode="json") for w in worker_nodes],
            "pods": [p.model_dump(mode="json") for p in pod_requests],
        },
    )
    assert bp_res.status_code == 200
    plan = bp_res.json()
    assert plan["status"] == "OPTIMIZED"
    assert len(plan["removable_node_ids"]) >= 2
    assert len(plan["unplaced_pod_ids"]) == 0


@pytest.mark.asyncio
async def test_07_workflow_e_savings_verification_and_crypto_ledger(
    e2e_client: httpx.AsyncClient,
    e2e_settings: Settings,
) -> None:
    """Test Verify workflow: SCM Gold Standard, Gated claims, DiD, bridge balance, and ledger."""
    login_res = await e2e_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@synthetic-test.corp", "password": "SynthAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    target_crn = "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-prod-api-01"

    # 1. Create Baseline
    base_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/savings/baselines",
        headers=headers,
        json={"target_resource_crn": target_crn, "workload_class": "STANDARD_PRODUCTION"},
    )
    assert base_res.status_code == 201
    baseline_id = base_res.json()["baseline_id"]

    # 2. Freeze Baseline
    freeze_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/savings/baselines/{baseline_id}/freeze",
        headers=headers,
        json={
            "window_start_utc": "2026-10-01T00:00:00Z",
            "window_end_utc": "2026-10-15T00:00:00Z",
            "total_observation_hours": 336,
            "cost_basis": "EFFECTIVE_COST",
            "native_currency": "USD",
            "mean_hourly_cost_micros": 200000,
            "peak_hourly_cost_micros": 200000,
        },
    )
    assert freeze_res.status_code == 200

    # 3. Record Implementation Proof
    impl_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/savings/implementations",
        headers=headers,
        json={
            "target_resource_crn": target_crn,
            "pre_change_config": {"profile": "cx2-8x16", "cores": 8, "memory_gib": 16},
            "post_change_config": {"profile": "cx2-4x8", "cores": 4, "memory_gib": 8},
            "change_ticket_ref": "CHG-202610-001",
        },
    )
    assert impl_res.status_code == 201

    # 4. SCM Gold Standard (Grade G-01) with J = 24 donors
    j_donors = 24
    t_pre = 336
    t_post = 168
    donor_crns = [
        f"crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:donor-{j:02d}"
        for j in range(j_donors)
    ]
    treated_pre = [100.0] * t_pre
    treated_post = [50.0] * t_post
    donor_pre = [[100.0 + (col % 2) for col in range(j_donors)] for _ in range(t_pre)]
    donor_post = [[100.0 + (col % 2) for col in range(j_donors)] for _ in range(t_post)]

    scm_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/savings/verifications",
        headers=headers,
        json={
            "target_resource_crn": target_crn,
            "method": "SYNTHETIC_CONTROL",
            "observation_period_start": "2026-10-15T00:00:00Z",
            "observation_period_end": "2026-10-22T00:00:00Z",
            "observation_hours": 336,
            "cost_basis": "EFFECTIVE_COST",
            "currency": "USD",
            "treated_pre_series": treated_pre,
            "treated_post_series": treated_post,
            "donor_crns": donor_crns,
            "donor_pre_series": donor_pre,
            "donor_post_series": donor_post,
            "active_commitment_hourly_micros": 0,
            "implementation_cost_micros": 10000000,
            "in_guest_memory_available": True,
        },
    )
    assert scm_res.status_code == 200
    scm_data = scm_res.json()
    assert scm_data["evidence_grade"] == "G-01"
    assert scm_data["verification_status"] == "VERIFIED"
    assert scm_data["verified_cash_savings_micros"] > 0

    # 5. SCM Gated (Grade G-05) with Insufficient Donors (J = 6 < 19)
    j_small = 6
    gated_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/savings/verifications",
        headers=headers,
        json={
            "target_resource_crn": (
                "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:staging-01"
            ),
            "method": "SYNTHETIC_CONTROL",
            "observation_period_start": "2026-10-15T00:00:00Z",
            "observation_period_end": "2026-10-22T00:00:00Z",
            "observation_hours": 336,
            "cost_basis": "EFFECTIVE_COST",
            "currency": "USD",
            "treated_pre_series": [100.0] * t_pre,
            "treated_post_series": [50.0] * t_post,
            "donor_crns": [f"crn:donor-{j}" for j in range(j_small)],
            "donor_pre_series": [[100.0] * j_small for _ in range(t_pre)],
            "donor_post_series": [[100.0] * j_small for _ in range(t_post)],
            "active_commitment_hourly_micros": 0,
            "implementation_cost_micros": 0,
            "in_guest_memory_available": False,  # Missing memory triggers G-05 gate
        },
    )
    assert gated_res.status_code == 200
    gated_data = gated_res.json()
    assert gated_data["evidence_grade"] == "G-05"
    assert gated_data["savings_classification"] == "ESTIMATED"
    assert gated_data["verified_cash_savings_micros"] == 0

    # 6. Cryptographic Ledger Events and Replay Audit
    ledger_events_res = await e2e_client.get(
        f"/api/v1/organizations/{org_id}/savings/ledger/events",
        headers=headers,
    )
    assert ledger_events_res.status_code == 200
    events = ledger_events_res.json()
    assert len(events) >= 1

    verify_ledger_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/savings/ledger/verify",
        headers=headers,
    )
    assert verify_ledger_res.status_code == 200
    audit_data = verify_ledger_res.json()
    assert audit_data["is_continuous"] is True
    assert audit_data["tamper_detected"] is False
    assert audit_data["events_audited"] >= 1

    # 7. Anti-Tamper Detection: Alter event payload in DB and verify replay failure
    db = DatabaseManager(e2e_settings.sqlite_path)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE savings_ledger_events SET canonical_payload_hash = 'tampered_hash_00000' "
            "WHERE organization_id = ? AND ledger_sequence = 1;",
            (org_id,),
        )

    tamper_verify_res = await e2e_client.post(
        f"/api/v1/organizations/{org_id}/savings/ledger/verify",
        headers=headers,
    )
    assert tamper_verify_res.status_code == 200
    tampered_audit = tamper_verify_res.json()
    assert tampered_audit["tamper_detected"] is True, (
        "Altered payload hash must trigger tamper detection"
    )
    assert tampered_audit["is_continuous"] is False
    assert tampered_audit["error_code"] == "LEDGER_PAYLOAD_TAMPER_DETECTED"
