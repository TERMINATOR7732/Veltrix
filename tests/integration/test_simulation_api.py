"""Integration tests for Simulation, Bin-Packing and Optimizer Execution REST APIs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.storage.db import DatabaseManager


@pytest.fixture
def sim_api_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "sim_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "sim_api_test.db",
        master_key_secret="sim_api_test_master_key_passphrase_32b!",
        jwt_secret="sim_api_test_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@sim-org.com",
        bootstrap_admin_password="SimAdminPass2026!",
        bootstrap_admin_org="Simulation Test Org",
    )


@pytest.fixture
def sim_app(sim_api_settings: Settings) -> FastAPI:
    return create_app(sim_api_settings)


@pytest.fixture
async def sim_client(sim_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        lifespan(sim_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=sim_app),
            base_url="http://127.0.0.1:8000",
            headers={"Host": "127.0.0.1"},
        ) as client,
    ):
        yield client


@pytest.mark.asyncio
async def test_simulation_complete_lifecycle(
    sim_api_settings: Settings,
    sim_client: httpx.AsyncClient,
) -> None:
    """Verify simulation scenarios, bin-packing, and dry-run actions via REST API."""
    # 1. Login
    login_res = await sim_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@sim-org.com", "password": "SimAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Create What-If Scenario
    scenario_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/simulations/scenarios",
        headers=headers,
        json={
            "name": "Weekend Dev Cluster Scale-Down",
            "scenario_type": "SIM-01",
            "target_resource_ids": ["res_vm_01"],
            "parameters": {"target_profile": "bx2-4x16"},
        },
    )
    assert scenario_res.status_code == 201
    scenario_id = scenario_res.json()["id"]
    assert scenario_res.json()["name"] == "Weekend Dev Cluster Scale-Down"

    # 3. Retrieve Scenario
    get_scen_res = await sim_client.get(
        f"/api/v1/organizations/{org_id}/simulations/scenarios/{scenario_id}",
        headers=headers,
    )
    assert get_scen_res.status_code == 200
    assert get_scen_res.json()["id"] == scenario_id

    # 4. Run Compute Counterfactual Simulation
    sim_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/simulations/counterfactual/compute",
        headers=headers,
        json={
            "scenario_id": scenario_id,
            "resource_id": "res_vm_01",
            "current_vcpus": 8.0,
            "current_ram_gib": 32.0,
            "proposed_vcpus": 4.0,
            "proposed_ram_gib": 16.0,
            "observed_cpu_utilization": [0.20] * 50,
            "observed_ram_utilization": [0.20] * 50,
            "surge_multiplier": 1.0,
            "current_monthly_cost": 256.96,
            "proposed_monthly_cost": 128.48,
        },
    )
    assert sim_res.status_code == 200
    sim_data = sim_res.json()
    assert sim_data["simulated_peak"] == 0.40
    assert sim_data["oom_violation"] is False
    assert sim_data["is_safe"] is True
    assert sim_data["financial_impact_monthly_usd"] == "128.48"

    # 5. Run Container Bin-Packing
    gib = 1024 * 1024 * 1024
    binpack_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/simulations/binpacking",
        headers=headers,
        json={
            "cluster_id": "iks-cluster-dev",
            "nodes": [
                {
                    "id": "node-1",
                    "name": "Worker 1",
                    "zone": "us-south-1",
                    "raw_cpu_cores": 8.0,
                    "raw_memory_gib": 32.0,
                    "allocatable_cpu_mcpu": 7400,
                    "allocatable_memory_bytes": int(28.2 * gib),
                    "monthly_cost_usd": 256.96,
                },
                {
                    "id": "node-2",
                    "name": "Worker 2",
                    "zone": "us-south-1",
                    "raw_cpu_cores": 8.0,
                    "raw_memory_gib": 32.0,
                    "allocatable_cpu_mcpu": 7400,
                    "allocatable_memory_bytes": int(28.2 * gib),
                    "monthly_cost_usd": 256.96,
                },
            ],
            "pods": [
                {
                    "id": "pod-1",
                    "name": "Pod 1",
                    "cpu_mcpu": 1000,
                    "memory_bytes": 2 * gib,
                }
            ],
        },
    )
    assert binpack_res.status_code == 200
    bp_data = binpack_res.json()
    assert bp_data["status"] == "OPTIMIZED"
    assert bp_data["initial_nodes_count"] == 2
    assert bp_data["optimized_nodes_count"] == 1
    assert len(bp_data["removable_node_ids"]) == 1

    # 6. Execute Recommendation Dry-Run
    # First create resource and recommendation in DB so FKs exist
    db_mgr = DatabaseManager(sim_api_settings.sqlite_path)
    with db_mgr.transaction() as conn:
        conn.execute(
            """
            INSERT INTO resources (
                id, organization_id, crn, provider_native_id, name,
                resource_type, region, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "res_vm_01",
                org_id,
                "crn:test:01",
                "nat-01",
                "Dev VM",
                "ibm_vpc_instance",
                "us-south",
                "running",
            ),
        )
        conn.execute(
            """
            INSERT INTO rightsizing_recommendations (
                id, organization_id, resource_id, current_profile, recommended_profile,
                workload_class, risk_tier, current_cost_monthly, projected_cost_monthly,
                net_monthly_savings, cpu_headroom, ram_headroom, evidence_json, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "rec_test_01",
                org_id,
                "res_vm_01",
                "bx2-8x32",
                "bx2-4x16",
                "STANDARD_PRODUCTION",
                "LOW_RISK",
                "256.96",
                "128.48",
                "128.48",
                0.35,
                0.40,
                "{}",
                "GENERATED",
            ),
        )

    dry_run_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/actions/dry-run",
        headers=headers,
        json={
            "recommendation": {
                "id": "rec_test_01",
                "organization_id": org_id,
                "resource_id": "res_vm_01",
                "resource_name": "Dev VM",
                "current_profile": "bx2-8x32",
                "recommended_profile": "bx2-4x16",
                "workload_class": "STANDARD_PRODUCTION",
                "risk_tier": "LOW_RISK",
                "current_cost_monthly": "256.96",
                "projected_cost_monthly": "128.48",
                "net_monthly_savings": "128.48",
                "cpu_headroom": 0.35,
                "ram_headroom": 0.40,
                "evidence": {},
                "status": "GENERATED",
                "created_at": "2026-11-09T12:00:00Z",
            }
        },
    )
    assert dry_run_res.status_code == 200
    action_data = dry_run_res.json()
    assert action_data["state"] == "EXECUTING"
    assert action_data["dry_run"] is True
    action_id = action_data["id"]

    # 7. Rollback Action
    rollback_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/actions/{action_id}/rollback",
        headers=headers,
        json={"anomaly_reason": "Post-change latency exceeded SLA threshold"},
    )
    assert rollback_res.status_code == 200
    rb_data = rollback_res.json()
    assert rb_data["state"] == "ROLLED_BACK"
    assert rb_data["rollback_triggered"] is True

    # 8. Cross-Tenant Isolation Rejection
    other_org_id = "org_other_tenant_999"
    cross_res = await sim_client.post(
        f"/api/v1/organizations/{other_org_id}/simulations/scenarios",
        headers=headers,
        json={
            "name": "Cross Tenant Attempt",
            "scenario_type": "SIM-01",
        },
    )
    assert cross_res.status_code == 403
    assert "Tenant mismatch" in cross_res.json()["detail"]


@pytest.mark.asyncio
async def test_recommendation_lifecycle_and_verification_api(
    sim_api_settings: Settings,
    sim_client: httpx.AsyncClient,
) -> None:
    """Verify recommendation lifecycle (approve, reject, dry-run, verify) via REST API."""
    # 1. Login
    login_res = await sim_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@sim-org.com", "password": "SimAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Seed resource and recommendations in DB
    db_mgr = DatabaseManager(sim_api_settings.sqlite_path)
    with db_mgr.transaction() as conn:
        conn.execute(
            """
            INSERT INTO resources (
                id, organization_id, crn, provider_native_id, name,
                resource_type, region, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO NOTHING;
            """,
            (
                "res_vm_lifecycle",
                org_id,
                "crn:test:lifecycle:01",
                "nat-lifecycle-01",
                "Production App Instance",
                "ibm_vpc_instance",
                "us-south",
                "running",
            ),
        )
        conn.execute(
            """
            INSERT INTO rightsizing_recommendations (
                id, organization_id, resource_id, current_profile, recommended_profile,
                workload_class, risk_tier, current_cost_monthly, projected_cost_monthly,
                net_monthly_savings, cpu_headroom, ram_headroom, evidence_json, status,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO NOTHING;
            """,
            (
                "rec_lifecycle_01",
                org_id,
                "res_vm_lifecycle",
                "bx2-8x32",
                "bx2-4x16",
                "STANDARD_PRODUCTION",
                "SAFE",
                "256.96",
                "128.48",
                "128.48",
                0.40,
                0.30,
                '{"pareto": "optimal"}',
                "GENERATED",
                "2026-11-09T00:00:00Z",
            ),
        )

    # 3. List recommendations
    list_res = await sim_client.get(
        f"/api/v1/organizations/{org_id}/optimizer/recommendations",
        headers=headers,
    )
    assert list_res.status_code == 200
    recs = list_res.json()
    assert any(r["id"] == "rec_lifecycle_01" for r in recs)

    # 4. Get recommendation by ID
    get_res = await sim_client.get(
        f"/api/v1/organizations/{org_id}/optimizer/recommendations/rec_lifecycle_01",
        headers=headers,
    )
    assert get_res.status_code == 200
    assert get_res.json()["recommended_profile"] == "bx2-4x16"
    assert get_res.json()["status"] == "GENERATED"

    # 5. Approve recommendation (GENERATED -> APPROVED)
    approve_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/recommendations/rec_lifecycle_01/approve",
        headers=headers,
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["status"] == "APPROVED"

    # 6. Execute Dry-Run Action (APPROVED -> EXECUTING)
    rec_obj = approve_res.json()
    dry_run_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/actions/dry-run",
        headers=headers,
        json={"recommendation": rec_obj},
    )
    assert dry_run_res.status_code == 200
    action_data = dry_run_res.json()
    action_id = action_data["id"]
    assert action_data["state"] == "EXECUTING"

    # 7. List Actions
    actions_res = await sim_client.get(
        f"/api/v1/organizations/{org_id}/optimizer/actions",
        headers=headers,
    )
    assert actions_res.status_code == 200
    actions_list = actions_res.json()
    assert any(a["id"] == action_id for a in actions_list)

    # 8. Premature verification (< 14 days) must be rejected with HTTP 400
    intervention_dt = datetime.fromisoformat(action_data["intervention_timestamp"])
    premature_time = (intervention_dt + timedelta(days=3)).isoformat()
    premature_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/actions/{action_id}/verify",
        headers=headers,
        json={"current_time": premature_time},
    )
    assert premature_res.status_code == 400
    assert "Post-intervention window not satisfied" in premature_res.json()["detail"]

    # 9. Mature verification (>= 14 days) succeeds with HTTP 200
    mature_time = (intervention_dt + timedelta(days=15)).isoformat()
    mature_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/actions/{action_id}/verify",
        headers=headers,
        json={"current_time": mature_time},
    )
    assert mature_res.status_code == 200
    verified_data = mature_res.json()
    assert verified_data["state"] == "VERIFIED"

    # 10. Rejection of another recommendation
    with db_mgr.transaction() as conn:
        conn.execute(
            """
            INSERT INTO rightsizing_recommendations (
                id, organization_id, resource_id, current_profile, recommended_profile,
                workload_class, risk_tier, current_cost_monthly, projected_cost_monthly,
                net_monthly_savings, cpu_headroom, ram_headroom, evidence_json, status,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO NOTHING;
            """,
            (
                "rec_reject_01",
                org_id,
                "res_vm_lifecycle",
                "cx2-8x16",
                "cx2-4x8",
                "STANDARD_PRODUCTION",
                "SAFE",
                "233.60",
                "116.80",
                "116.80",
                0.35,
                0.25,
                "{}",
                "GENERATED",
                "2026-11-09T00:00:00Z",
            ),
        )

    reject_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/recommendations/rec_reject_01/reject",
        headers=headers,
        json={"reason": "Workload planned for deprecation next sprint"},
    )
    assert reject_res.status_code == 200
    assert reject_res.json()["status"] == "REJECTED"
    assert "rejection_reason" in reject_res.json()["evidence"]


@pytest.mark.asyncio
async def test_recommendation_generate_and_hysteresis_api(
    sim_api_settings: Settings,
    sim_client: httpx.AsyncClient,
) -> None:
    """Verify recommendation generation, Pareto evidence and 14-day stability hysteresis via API."""
    # 1. Login
    login_res = await sim_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@sim-org.com", "password": "SimAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    # 2. Seed compute resource and continuous metric samples in DB
    db_mgr = DatabaseManager(sim_api_settings.sqlite_path)
    now = datetime.now(UTC)
    now_str = now.isoformat()
    with db_mgr.transaction() as conn:
        conn.execute(
            """
            INSERT INTO resources (
                id, organization_id, crn, provider_native_id, name,
                resource_type, region, status, configuration_json,
                first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET configuration_json = excluded.configuration_json;
            """,
            (
                "res_vm_gen_01",
                org_id,
                "crn:test:gen:01",
                "nat-gen-01",
                "Analytics Worker",
                "ibm_vpc_instance",
                "us-south",
                "running",
                '{"profile": "bx2-8x32"}',
                now_str,
                now_str,
            ),
        )
        # Insert 30 metric samples for CPU and RAM (20% utilization -> low demand)
        for i in range(30):
            sample_time = (now - timedelta(hours=30 - i)).isoformat()
            conn.execute(
                """
                INSERT INTO resource_metric_samples (
                    id, organization_id, resource_id, metric_name, value, unit, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    f"m_cpu_{i}",
                    org_id,
                    "res_vm_gen_01",
                    "cpu_utilization",
                    0.20,
                    "fraction",
                    sample_time,
                ),
            )
            conn.execute(
                """
                INSERT INTO resource_metric_samples (
                    id, organization_id, resource_id, metric_name, value, unit, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    f"m_mem_{i}",
                    org_id,
                    "res_vm_gen_01",
                    "memory_utilization",
                    0.25,
                    "fraction",
                    sample_time,
                ),
            )

    # 3. Generate recommendations via API
    gen_res = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/recommendations/generate",
        headers=headers,
        json={"workload_class": "STANDARD_PRODUCTION"},
    )
    assert gen_res.status_code == 200
    recs = gen_res.json()
    assert len(recs) >= 1
    rec = next(r for r in recs if r["resource_id"] == "res_vm_gen_01")
    assert rec["recommended_profile"] == "bx2-4x16"
    assert rec["current_profile"] == "bx2-8x32"
    assert rec["status"] == "ACTIONABLE"
    assert "pareto_evaluation" in rec["evidence"]
    pareto_info = rec["evidence"]["pareto_evaluation"]
    assert "bx2-4x16" in pareto_info["pareto_frontier"]
    assert "Optimal non-dominated Pareto candidate" in pareto_info["selection_rationale"]

    # 4. Inject an oscillating action (UPSIZE 3 days ago) to test 14-day stability hysteresis
    with db_mgr.transaction() as conn:
        conn.execute(
            """
            INSERT INTO optimization_actions (
                id, organization_id, recommendation_id, resource_id, state,
                dry_run, execution_lock, intervention_timestamp,
                post_intervention_window_days, rollback_reason, rollback_triggered,
                manifest_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "act_osc_01",
                org_id,
                rec["id"],
                "res_vm_gen_01",
                "EXECUTING",
                1,
                None,
                (now - timedelta(days=3)).isoformat(),
                14,
                None,
                0,
                '{"direction": "UPSIZE"}',
                (now - timedelta(days=3)).isoformat(),
                (now - timedelta(days=3)).isoformat(),
            ),
        )

    # 5. Rerun generate recommendations: workload should now be suppressed by hysteresis!
    gen_res2 = await sim_client.post(
        f"/api/v1/organizations/{org_id}/optimizer/recommendations/generate",
        headers=headers,
        json={"workload_class": "STANDARD_PRODUCTION"},
    )
    assert gen_res2.status_code == 200
    recs2 = gen_res2.json()
    # Resource res_vm_gen_01 should NOT be re-generated because hysteresis suppressed it
    assert not any(r["resource_id"] == "res_vm_gen_01" for r in recs2)
