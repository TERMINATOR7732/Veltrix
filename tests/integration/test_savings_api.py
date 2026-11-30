"""Integration tests for Scientific Savings Verification & Cryptographic Ledger APIs (MS-09)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan


@pytest.fixture
def savings_api_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "savings_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "savings_api_test.db",
        master_key_secret="savings_api_master_key_passphrase_32b!",
        jwt_secret="savings_api_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@savings-org.com",
        bootstrap_admin_password="SavingsAdminPass2026!",
        bootstrap_admin_org="Savings Verification Org",
    )


@pytest.fixture
def savings_app(savings_api_settings: Settings) -> FastAPI:
    return create_app(savings_api_settings)


@pytest.fixture
async def savings_client(savings_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        lifespan(savings_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=savings_app),
            base_url="http://127.0.0.1:8000",
            headers={"Host": "127.0.0.1"},
        ) as client,
    ):
        yield client


@pytest.mark.asyncio
async def test_savings_verification_and_ledger_lifecycle(
    savings_api_settings: Settings,
    savings_client: httpx.AsyncClient,
) -> None:
    """End-to-end integration test of baseline, verification, ledger, and checkpoints."""
    # 1. Login
    login_res = await savings_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@savings-org.com", "password": "SavingsAdminPass2026!"},
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]
    headers = {"Authorization": f"Bearer {token}"}

    target_crn = "crn:v1:bluemix:public:is:us-south:a/org::instance:vsi-prod-db-01"

    # 2. Create Baseline
    base_res = await savings_client.post(
        f"/api/v1/organizations/{org_id}/savings/baselines",
        headers=headers,
        json={
            "target_resource_crn": target_crn,
            "workload_class": "STANDARD_PRODUCTION",
        },
    )
    assert base_res.status_code == 201
    baseline_id = base_res.json()["baseline_id"]
    assert base_res.json()["status"] == "ACCUMULATING"

    # 3. Freeze Baseline
    freeze_res = await savings_client.post(
        f"/api/v1/organizations/{org_id}/savings/baselines/{baseline_id}/freeze",
        headers=headers,
        json={
            "window_start_utc": "2026-10-01T00:00:00Z",
            "window_end_utc": "2026-10-15T00:00:00Z",
            "total_observation_hours": 336,
            "cost_basis": "EFFECTIVE_COST",
            "native_currency": "USD",
            "mean_hourly_cost_micros": 352000,
            "peak_hourly_cost_micros": 520000,
        },
    )
    assert freeze_res.status_code == 200
    assert freeze_res.json()["status"] == "FROZEN"

    # 4. Record Implementation Proof
    impl_res = await savings_client.post(
        f"/api/v1/organizations/{org_id}/savings/implementations",
        headers=headers,
        json={
            "target_resource_crn": target_crn,
            "pre_change_config": {"profile": "bx2-8x32", "cores": 8, "memory_gib": 32},
            "post_change_config": {"profile": "bx2-4x16", "cores": 4, "memory_gib": 16},
            "change_ticket_ref": "CHG-202611-0042",
        },
    )
    assert impl_res.status_code == 201
    assert impl_res.json()["status"] == "CONFIRMED"

    # 5. Run SCM Verification with J = 19 donors
    j_donors = 19
    t_pre = 336
    t_post = 168

    donor_crns = [
        f"crn:v1:bluemix:public:is:us-south:a/org::instance:donor-{j}" for j in range(j_donors)
    ]
    treated_pre = [100.0] * t_pre
    treated_post = [40.0] * t_post
    donor_pre = [[100.0 + (col % 3) for col in range(j_donors)] for _ in range(t_pre)]
    donor_post = [[100.0 + (col % 3) for col in range(j_donors)] for _ in range(t_post)]

    verif_res = await savings_client.post(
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
            "implementation_cost_micros": 50000000,
            "in_guest_memory_available": True,
        },
    )
    assert verif_res.status_code == 200
    v_data = verif_res.json()
    assert v_data["verification_status"] == "VERIFIED"
    assert v_data["evidence_grade"] == "G-01"
    assert v_data["savings_classification"] == "VERIFIED"
    assert v_data["verified_cash_savings_micros"] > 0
    verif_id = v_data["verification_id"]

    # 6. Retrieve Verification
    get_v_res = await savings_client.get(
        f"/api/v1/organizations/{org_id}/savings/verifications/{verif_id}",
        headers=headers,
    )
    assert get_v_res.status_code == 200
    assert get_v_res.json()["id"] == verif_id

    # 7. List Ledger Events
    events_res = await savings_client.get(
        f"/api/v1/organizations/{org_id}/savings/ledger/events",
        headers=headers,
    )
    assert events_res.status_code == 200
    events = events_res.json()
    assert len(events) >= 1
    assert events[0]["event_type"] == "SAVINGS_VERIFIED"
    assert len(events[0]["current_event_hash"]) == 64

    # 8. Replay & Audit Ledger
    audit_res = await savings_client.post(
        f"/api/v1/organizations/{org_id}/savings/ledger/verify",
        headers=headers,
    )
    assert audit_res.status_code == 200
    audit_data = audit_res.json()
    assert audit_data["is_continuous"] is True
    assert audit_data["tamper_detected"] is False
    assert audit_data["events_audited"] >= 1

    # 9. Create Signed Checkpoint
    chk_res = await savings_client.post(
        f"/api/v1/organizations/{org_id}/savings/ledger/checkpoints",
        headers=headers,
    )
    assert chk_res.status_code == 201
    chk_data = chk_res.json()
    assert chk_data["checkpoint_sequence"] == 1
    assert chk_data["detached_signature_b64"] is not None

    # 10. Cross-Tenant Isolation: accessing with foreign org_id rejected
    foreign_org_id = "018d45f3-9999-7000-8000-111122223333"
    bad_res = await savings_client.get(
        f"/api/v1/organizations/{foreign_org_id}/savings/ledger/events",
        headers=headers,
    )
    assert bad_res.status_code in (403, 401)

    # 11. MS-11: List Verifications Endpoint (AUDIT-01)
    list_v_res = await savings_client.get(
        f"/api/v1/organizations/{org_id}/savings/verifications",
        headers=headers,
    )
    assert list_v_res.status_code == 200
    v_list = list_v_res.json()
    assert len(v_list) >= 1
    assert v_list[0]["verification_id"] == verif_id
    assert v_list[0]["evidence_grade"] == "G-01"
    assert v_list[0]["is_synthetic"] is False

    # 12. MS-11: Retrieve 16-Component Financial Bridge (AUDIT-01)
    bridge_res = await savings_client.get(
        f"/api/v1/organizations/{org_id}/savings/verifications/{verif_id}/bridge",
        headers=headers,
    )
    assert bridge_res.status_code == 200
    bridge_data = bridge_res.json()
    assert bridge_data["baseline_spend_micros"] > 0
    assert "is_fully_conserved" in bridge_data

    # 13. MS-11: Cross-Tenant Isolation on Verifications Listing
    bad_list_res = await savings_client.get(
        f"/api/v1/organizations/{foreign_org_id}/savings/verifications",
        headers=headers,
    )
    assert bad_list_res.status_code in (403, 401)

    # 14. MS-11: Synthetic Provenance Flag Verification (AUDIT-04)
    synth_v_res = await savings_client.post(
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
            "is_synthetic": True,
        },
    )
    assert synth_v_res.status_code == 200
    synth_v_data = synth_v_res.json()
    assert synth_v_data["is_synthetic"] is True

    # Confirm synthetic verification is flagged in the listing
    list_again_res = await savings_client.get(
        f"/api/v1/organizations/{org_id}/savings/verifications",
        headers=headers,
    )
    assert list_again_res.status_code == 200
    items = list_again_res.json()
    assert any(
        item["verification_id"] == synth_v_data["verification_id"] and item["is_synthetic"] is True
        for item in items
    )
