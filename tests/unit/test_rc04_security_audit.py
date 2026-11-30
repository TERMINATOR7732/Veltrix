"""RC-04 security, financial conservation, and operational readiness regression tests."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.analytics.connection import DuckDBTenantManager
from veltrix_daemon.analytics.engine import CostExplorerEngine, QueryValidationError
from veltrix_daemon.analytics.models import (
    CostExplorerQueryRequest,
    FilterOperator,
    QueryFilter,
)
from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.ingestion.reconciliation import ReconciliationEngine
from veltrix_daemon.lifecycle import lifespan

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_cost_explorer_blocks_sql_injection_in_tag_dimensions_and_filters(tmp_path: Path) -> None:
    """Verify Tags.* dimensions and filters reject DuckDB SQL injection payloads."""
    mgr = DuckDBTenantManager(tmp_path)
    try:
        engine = CostExplorerEngine(mgr)

        # Injection attempt containing '_' previously bypassed `isalnum() or '_' in tag_key`
        bad_dim_req = CostExplorerQueryRequest(
            start_date="2026-10-01",
            end_date="2026-10-31",
            dimensions=["Tags.env' OR 1=1; -- _"],
        )
        with pytest.raises(QueryValidationError, match="Invalid tag key"):
            engine.execute_query("org_test_sqli", bad_dim_req)

        # Injection attempt in filter dimension (previously completely unvalidated)
        bad_filter_req = CostExplorerQueryRequest(
            start_date="2026-10-01",
            end_date="2026-10-31",
            dimensions=["ServiceName"],
            filters=[
                QueryFilter(
                    dimension="Tags.env']) OR 1=1 --",
                    operator=FilterOperator.EQUALS,
                    value="prod",
                )
            ],
        )
        with pytest.raises(QueryValidationError, match="Invalid tag key"):
            engine.execute_query("org_test_sqli", bad_filter_req)

        # Valid tag key works cleanly over empty view
        ok_req = CostExplorerQueryRequest(
            start_date="2026-10-01",
            end_date="2026-10-31",
            dimensions=["Tags.Environment_1-prod"],
            filters=[
                QueryFilter(
                    dimension="Tags.Cost_Center-2",
                    operator=FilterOperator.EQUALS,
                    value="eng",
                )
            ],
        )
        resp = engine.execute_query("org_test_sqli", ok_req)
        assert resp.reconciliation_conserved is True
    finally:
        mgr.close_all()


def test_reconciliation_conserves_duplicate_fingerprint_rows() -> None:
    """Ensure multiple lines sharing the same RecordFingerprint aggregate without dropping cost."""
    base_rows = [
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-dup",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-cpu",
            "BilledCost": Decimal("10.000000"),
            "EffectiveCost": Decimal("9.000000"),
        },
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-dup",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-cpu",
            "BilledCost": Decimal("15.000000"),
            "EffectiveCost": Decimal("14.000000"),
        },
    ]
    restated_rows = [
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-dup",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-cpu",
            "BilledCost": Decimal("30.000000"),
            "EffectiveCost": Decimal("28.000000"),
        }
    ]
    res = ReconciliationEngine.reconcile_versions(
        base_rows=base_rows,
        restated_rows=restated_rows,
        base_import_id="imp_1",
        restated_import_id="imp_2",
        billing_period="2026-11",
    )
    assert res.total_base_cost == Decimal("25.000000")
    assert res.total_restated_cost == Decimal("30.000000")
    assert res.net_cost_delta == Decimal("5.000000")
    assert res.is_conserved is True


def test_production_settings_derives_pid_file_inside_data_dir(tmp_path: Path) -> None:
    """Verify pid_file moves into writable data_dir for read-only containers and systemd."""
    prod_data = tmp_path / "prod_data"
    settings = Settings(
        env="production",
        data_dir=prod_data,
        master_key_secret="A" * 40,
        jwt_secret="B" * 40,
        bootstrap_admin_email="ops@example.com",
        bootstrap_admin_password="StrongProdPassword!2026",
    )
    assert settings.pid_file == prod_data / "daemon.pid"


def test_dockerfile_enforces_hashes_and_spa_dist_dir() -> None:
    """Verify Dockerfile pins production requirements hashes and configures SPA path."""
    dockerfile = (REPO_ROOT / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert "--require-hashes -r requirements-prod.lock" in dockerfile
    assert "VELTRIX_FRONTEND_DIST_DIR=/app/packages/frontend/dist" in dockerfile


@pytest.mark.asyncio
async def test_auth_switch_org_expired_token_upload_limit_and_cookie_clearing(
    tmp_path: Path,
) -> None:
    """Verify switch-org 401 on invalid token, change-password cookie clear, and 413 cap."""
    data_dir = tmp_path / "rc04_api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        env="test",
        data_dir=data_dir,
        sqlite_path=data_dir / "rc04_test.db",
        max_body_size_mb=1,
        session_idle_hours=2,
        session_max_hours=12,
        master_key_secret="rc04_test_master_key_secret_32_bytes!",
        jwt_secret="rc04_test_jwt_secret_secret_32_bytes!",
        bootstrap_admin_email="rc04@veltrix.test",
        bootstrap_admin_password="Rc04StrongPass!2026",
        bootstrap_admin_org="RC04 Org",
    )
    app: FastAPI = create_app(settings)

    async with (
        lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:8000",
            headers={"Host": "127.0.0.1"},
        ) as client,
    ):
        # 1. Expired/bogus token on switch-org returns 401 instead of 500
        bad_switch = await client.post(
            "/api/v1/auth/switch-org",
            json={"organization_id": "nonexistent"},
            headers={"Authorization": "Bearer " + ("x" * 32)},
        )
        assert bad_switch.status_code == 401

        # 2. Login cleanly
        login_res = await client.post(
            "/api/v1/auth/login",
            json={"email": "rc04@veltrix.test", "password": "Rc04StrongPass!2026"},
        )
        assert login_res.status_code == 200
        token = login_res.json()["session_token"]
        org_id = login_res.json()["active_organization"]["id"]

        # 3. Upload exceeding 1 MB max_body_size_mb fails fast with 413
        oversized = b"A" * (1024 * 1024 + 1024)
        upload_res = await client.post(
            f"/api/v1/organizations/{org_id}/ingest/upload",
            files={"file": ("too_big.csv", oversized, "text/csv")},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert upload_res.status_code == 413

        # 4. change-password clears veltrix_session cookie
        chpwd_res = await client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "Rc04StrongPass!2026",
                "new_password": "Rc04NewStrongPass!2026",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert chpwd_res.status_code == 200
        set_cookie = chpwd_res.headers.get("set-cookie", "")
        assert "veltrix_session=" in set_cookie
        assert "Max-Age=0" in set_cookie or 'veltrix_session=""' in set_cookie

        # Verify AuthService uses settings.session_idle_hours/session_max_hours
        from veltrix_daemon.api.dependencies import get_auth_service

        auth_svc = get_auth_service(
            db_provider=app.state.db_provider,
            user_repo=SimpleNamespace(),
            org_repo=SimpleNamespace(),
            membership_repo=SimpleNamespace(),
            session_repo=SimpleNamespace(),
            audit_repo=SimpleNamespace(),
            settings=settings,
        )
        assert auth_svc.idle_timeout_hours == 2
        assert auth_svc.max_lifetime_hours == 12
        assert datetime.now(UTC).year >= 2026
