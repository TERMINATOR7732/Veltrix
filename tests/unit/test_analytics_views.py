"""Unit tests for analytical view registration and schema compliance.

Tests empty-state tolerance, Parquet view registration, DailySpendView,
ResourceSpendView, ServiceCostBreakdownView, and exact decimal arithmetic.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from veltrix_daemon.analytics.connection import DuckDBConnectionManager
from veltrix_daemon.analytics.views import register_analytical_views
from veltrix_daemon.ingestion.models import SourceType
from veltrix_daemon.ingestion.normalizer import FocusNormalizer, rows_to_arrow_table


@pytest.fixture
def sample_parquet(tmp_path: Path) -> Path:
    """Create a valid canonical FOCUS 1.2 Parquet partition for testing."""
    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_test",
        file_sha256="sha_views_123",
    )
    csv_rows = [
        {
            "ChargePeriodStart": "2026-10-01T00:00:00Z",
            "ChargePeriodEnd": "2026-10-01T01:00:00Z",
            "BilledCost": "100.500000",
            "EffectiveCost": "95.250000",
            "ListCost": "100.500000",
            "BillingAccountId": "acc-123",
            "BillingCurrency": "USD",
            "ServiceName": "Virtual Server for VPC",
            "ServiceCategory": "Compute",
            "ResourceId": "crn:v1:bluemix:public:is:us-south:a/acc-123::instance:inst-01",
            "RegionId": "us-south",
            "ChargeCategory": "Usage",
            "UsageQuantity": "1.0",
            "UsageUnit": "Hours",
            "PricingQuantity": "1.0",
            "PricingUnit": "Hours",
        },
        {
            "ChargePeriodStart": "2026-10-01T02:00:00Z",
            "ChargePeriodEnd": "2026-10-01T03:00:00Z",
            "BilledCost": "50.000000",
            "EffectiveCost": "45.000000",
            "ListCost": "50.000000",
            "BillingAccountId": "acc-123",
            "BillingCurrency": "USD",
            "ServiceName": "Cloud Object Storage",
            "ServiceCategory": "Storage",
            "ResourceId": "crn:v1:bluemix:public:cos:global:a/acc-123::bucket:bkt-01",
            "RegionId": "global",
            "ChargeCategory": "Usage",
            "UsageQuantity": "500.0",
            "UsageUnit": "GigabyteHours",
            "PricingQuantity": "500.0",
            "PricingUnit": "GigabyteHours",
        },
    ]

    normalized = [normalizer.normalize_row(r, i + 1) for i, r in enumerate(csv_rows)]
    table = rows_to_arrow_table(normalized)

    pq_path = tmp_path / "charges_202610.parquet"
    pq.write_table(table, pq_path)
    return pq_path


def test_views_empty_state_tolerance(tmp_path: Path) -> None:
    """Verify analytical views register and query cleanly when no Parquet files exist."""
    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path)

    with mgr.read_connection("org_empty") as conn:
        register_analytical_views(conn, [])

        # DailySpendView should return 0 rows without failing
        cur = conn.cursor()
        cur.execute("SELECT * FROM DailySpendView;")
        rows = cur.fetchall()
        assert len(rows) == 0

        # ResourceSpendView
        cur.execute("SELECT * FROM ResourceSpendView;")
        assert len(cur.fetchall()) == 0

        # ServiceCostBreakdownView
        cur.execute("SELECT * FROM ServiceCostBreakdownView;")
        assert len(cur.fetchall()) == 0


def test_views_with_populated_parquet(tmp_path: Path, sample_parquet: Path) -> None:
    """Verify DailySpendView, ResourceSpendView, and ServiceCostBreakdownView rollups."""
    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path)

    with mgr.read_connection("org_populated") as conn:
        register_analytical_views(conn, [sample_parquet])

        # 1. Test DailySpendView
        daily_rows = conn.execute(
            """
            SELECT
                charge_date,
                total_effective_cost,
                total_billed_cost,
                record_count
            FROM DailySpendView;
            """
        ).fetchall()
        assert len(daily_rows) == 1
        row = daily_rows[0]
        # Total effective: 95.250000 + 45.000000 = 140.250000
        # Total billed: 100.500000 + 50.000000 = 150.500000
        assert Decimal(str(row[1])) == Decimal("140.250000")
        assert Decimal(str(row[2])) == Decimal("150.500000")
        assert int(row[3]) == 2

        # 2. Test ResourceSpendView
        resource_rows = conn.execute(
            """
            SELECT ResourceId, ServiceName, total_effective_cost
            FROM ResourceSpendView
            ORDER BY total_effective_cost DESC;
            """
        ).fetchall()
        assert len(resource_rows) == 2
        assert "instance:inst-01" in str(resource_rows[0][0])
        assert Decimal(str(resource_rows[0][2])) == Decimal("95.250000")

        # 3. Test ServiceCostBreakdownView
        svc_rows = conn.execute(
            """
            SELECT ServiceName, ServiceCategory, total_effective_cost, unique_resources
            FROM ServiceCostBreakdownView
            ORDER BY total_effective_cost DESC;
            """
        ).fetchall()
        assert len(svc_rows) == 2
        assert svc_rows[0][0] == "Virtual Server for VPC"
        assert svc_rows[0][1] == "Compute"
        assert Decimal(str(svc_rows[0][2])) == Decimal("95.250000")
        assert svc_rows[0][3] == 1

        # 4. Test WeeklySpendView
        weekly_rows = conn.execute(
            """
            SELECT week_start, total_effective_cost, record_count
            FROM WeeklySpendView;
            """
        ).fetchall()
        assert len(weekly_rows) == 1
        assert Decimal(str(weekly_rows[0][1])) == Decimal("140.250000")
        assert int(weekly_rows[0][2]) == 2

        # 5. Test MonthlySpendView
        monthly_rows = conn.execute(
            """
            SELECT month_start, total_effective_cost, record_count
            FROM MonthlySpendView;
            """
        ).fetchall()
        assert len(monthly_rows) == 1
        assert Decimal(str(monthly_rows[0][1])) == Decimal("140.250000")
        assert int(monthly_rows[0][2]) == 2

        # 6. Test AccountSpendView
        acct_rows = conn.execute(
            """
            SELECT BillingAccountId, total_effective_cost, total_billed_cost
            FROM AccountSpendView;
            """
        ).fetchall()
        assert len(acct_rows) == 1
        assert acct_rows[0][0] == "acc-123"
        assert Decimal(str(acct_rows[0][1])) == Decimal("140.250000")

        # 7. Test ChargeCategorySpendView
        charge_rows = conn.execute(
            """
            SELECT ChargeCategory, total_effective_cost, total_billed_cost
            FROM ChargeCategorySpendView;
            """
        ).fetchall()
        assert len(charge_rows) == 2
        total_eff = sum(Decimal(str(r[1])) for r in charge_rows)
        assert total_eff == Decimal("140.250000")

        # 8. Test OrganizationalSpendView
        org_rows = conn.execute(
            """
            SELECT project, environment, team, total_effective_cost
            FROM OrganizationalSpendView;
            """
        ).fetchall()
        assert len(org_rows) == 1
        # No tags provided in sample_parquet -> must be (None), never fabricated
        assert org_rows[0][0] == "(None)"
        assert org_rows[0][1] == "(None)"
        assert org_rows[0][2] == "(None)"
        assert Decimal(str(org_rows[0][3])) == Decimal("140.250000")


def test_views_currency_separation_invariance(tmp_path: Path) -> None:
    """Verify that multiple currencies in a dataset are separated and never aggregated."""
    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_multi_currency",
        file_sha256="sha_views_multi",
    )
    rows = [
        {
            "ChargePeriodStart": "2026-10-01T00:00:00Z",
            "ChargePeriodEnd": "2026-10-01T01:00:00Z",
            "BilledCost": "100.000000",
            "EffectiveCost": "100.000000",
            "BillingCurrency": "USD",
            "ServiceName": "Service-USD",
        },
        {
            "ChargePeriodStart": "2026-10-01T00:00:00Z",
            "ChargePeriodEnd": "2026-10-01T01:00:00Z",
            "BilledCost": "200.000000",
            "EffectiveCost": "200.000000",
            "BillingCurrency": "EUR",
            "ServiceName": "Service-EUR",
        },
    ]
    norm_rows = [normalizer.normalize_row(r, i + 1) for i, r in enumerate(rows)]
    table = rows_to_arrow_table(norm_rows)
    pq_path = tmp_path / "multi_curr.parquet"
    pq.write_table(table, pq_path)

    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path)

    with mgr.read_connection("org_multi_curr") as conn:
        register_analytical_views(conn, [pq_path])

        # DailySpendView must group by currency
        daily = conn.execute(
            """
            SELECT BillingCurrency, total_effective_cost
            FROM DailySpendView
            ORDER BY BillingCurrency ASC;
            """
        ).fetchall()
        assert len(daily) == 2
        assert daily[0][0] == "EUR"
        assert Decimal(str(daily[0][1])) == Decimal("200.000000")
        assert daily[1][0] == "USD"
        assert Decimal(str(daily[1][1])) == Decimal("100.000000")
