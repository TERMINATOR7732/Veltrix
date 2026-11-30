import json
from pathlib import Path

import httpx

BASE_URL = "http://127.0.0.1:8000"
DATA_DIR = Path("data/synthetic")


def seed() -> None:
    client = httpx.Client(base_url=BASE_URL, timeout=60.0)

    # 1. Login
    print("1. Logging in as admin@veltrix.local...")
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "Admin@Veltrix2026!"},
    )
    assert login_res.status_code == 200, f"Login failed: {login_res.text}"
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}
    print(f"   Authenticated. Org ID: {org_id}")

    # 2. Ingest Ingestion Datasets
    print("2. Ingesting billing CSVs...")
    files_to_upload = [
        ("DS-BASE-01", DATA_DIR / "baseline" / "ds01_stable_enterprise_baseline.csv"),
        ("DS-ANOM-01", DATA_DIR / "anomalies" / "ds04_compute_sudden_spike.csv"),
        ("DS-EDGE-01", DATA_DIR / "edge_cases" / "ds19_edge_case_restated_billing.csv"),
        ("DS-EDGE-02", DATA_DIR / "edge_cases" / "ds20_edge_case_malformed_quarantine.csv"),
    ]
    for label, path in files_to_upload:
        with open(path, "rb") as f:
            up_res = client.post(
                f"/api/v1/organizations/{org_id}/ingest/upload",
                headers=headers,
                files={"file": (path.name, f.read(), "text/csv")},
            )
            res_status = up_res.json().get("status")
            print(f"   {label} ({path.name}): status {up_res.status_code}, result: {res_status}")

    # 3. Detect Anomalies & Generate Forecast
    print("3. Triggering CUSUM anomaly detection & forecast...")
    det_res = client.post(
        f"/api/v1/organizations/{org_id}/analytics/anomalies/detect"
        "?start_date=2026-10-01&end_date=2026-10-31",
        headers=headers,
    )
    print(f"   Anomaly detection status: {det_res.status_code}")

    fc_res = client.post(
        f"/api/v1/organizations/{org_id}/analytics/forecasts/generate"
        "?start_date=2026-10-01&end_date=2026-10-31&horizon_days=30",
        headers=headers,
    )
    print(f"   Forecast status: {fc_res.status_code}, model: {fc_res.json().get('winning_model')}")

    # 4. Resources and Telemetry
    print("4. Registering resources and telemetry...")
    with open(DATA_DIR / "optimization" / "ds09_resource_inventory.json") as f:
        inv_data = json.load(f)
    for res_item in inv_data:
        res_item["organization_id"] = org_id
        client.post("/api/v1/resources", headers=headers, json=res_item)
    print(f"   Registered {len(inv_data)} resources.")

    with open(DATA_DIR / "optimization" / "ds10_telemetry_timeseries.json") as f:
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
    met_res = client.post(
        f"/api/v1/organizations/{org_id}/resources/metrics/ingest",
        headers=headers,
        json=metrics_payload,
    )
    print(f"   Ingested {len(metrics_payload)} telemetry samples: status {met_res.status_code}")

    # 5. Simulations
    print("5. Running simulations...")
    scen_res = client.post(
        f"/api/v1/organizations/{org_id}/simulations/scenarios",
        headers=headers,
        json={
            "name": "Production VSI Rightsizing Scenario",
            "scenario_type": "SIM-01",
            "target_resource_ids": [target_res_id],
            "parameters": {"target_profile": "cx2-4x8"},
        },
    )
    scen_id = scen_res.json()["id"]
    cf_res = client.post(
        f"/api/v1/organizations/{org_id}/simulations/counterfactual/compute",
        headers=headers,
        json={
            "scenario_id": scen_id,
            "resource_id": target_res_id,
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
    safe_flag = cf_res.json().get("is_safe")
    print(f"   Counterfactual simulation: status {cf_res.status_code}, safe: {safe_flag}")

    # 6. Savings Verification & Ledger
    print("6. Executing savings verification...")
    target_crn = "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-prod-api-01"
    b_res = client.post(
        f"/api/v1/organizations/{org_id}/savings/baselines",
        headers=headers,
        json={"target_resource_crn": target_crn, "workload_class": "STANDARD_PRODUCTION"},
    )
    base_id = b_res.json()["baseline_id"]
    client.post(
        f"/api/v1/organizations/{org_id}/savings/baselines/{base_id}/freeze",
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
    client.post(
        f"/api/v1/organizations/{org_id}/savings/implementations",
        headers=headers,
        json={
            "target_resource_crn": target_crn,
            "pre_change_config": {"profile": "cx2-8x16", "cores": 8, "memory_gib": 16},
            "post_change_config": {"profile": "cx2-4x8", "cores": 4, "memory_gib": 8},
            "change_ticket_ref": "CHG-202610-001",
        },
    )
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

    v_res = client.post(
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
            "is_synthetic": True,
        },
    )
    ev_grade = v_res.json().get("evidence_grade")
    ver_savings = v_res.json().get("verified_cash_savings_micros")
    print(
        f"   Verification G-01: status {v_res.status_code}, "
        f"grade: {ev_grade}, savings: {ver_savings}"
    )

    # Ledger audit
    audit_res = client.post(
        f"/api/v1/organizations/{org_id}/savings/ledger/verify",
        headers=headers,
    )
    cont_flag = audit_res.json().get("is_continuous")
    ev_count = audit_res.json().get("events_audited")
    print(
        f"   Ledger audit: status {audit_res.status_code}, "
        f"continuous: {cont_flag}, events: {ev_count}"
    )
    print("SUCCESS: Live application successfully seeded with deterministic synthetic datasets.")


if __name__ == "__main__":
    seed()
