"""Unit tests for CostExplorerEngine and multi-dimensional query execution.

Tests partition resolution & pruning, dimension allowlisting, filter translation,
top-line mathematical reconciliation, and zero-baseline variance rules.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from veltrix_daemon.analytics.connection import DuckDBConnectionManager
from veltrix_daemon.analytics.engine import (
    CostExplorerEngine,
    QueryValidationError,
)
from veltrix_daemon.analytics.models import (
    CostExplorerQueryRequest,
    FilterOperator,
    Granularity,
    QueryFilter,
    calculate_percentage_variance,
)
from veltrix_daemon.ingestion.models import SourceType
from veltrix_daemon.ingestion.normalizer import FocusNormalizer, rows_to_arrow_table


@pytest.fixture
def populated_engine(tmp_path: Path) -> tuple[CostExplorerEngine, str]:
    """Fixture providing CostExplorerEngine with partitioned Parquet partitions."""
    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path)
    engine = CostExplorerEngine(mgr)
    org_id = "org_explorer_test"

    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_engine_test",
        file_sha256="sha_engine_test_123",
    )

    # Partition 1: October 2026
    oct_dir = tmp_path / "organizations" / org_id / "parquet" / "billing" / "year=2026" / "month=10"
    oct_dir.mkdir(parents=True, exist_ok=True)
    oct_rows = [
        {
            "ChargePeriodStart": "2026-10-15T00:00:00Z",
            "ChargePeriodEnd": "2026-10-15T01:00:00Z",
            "BilledCost": "200.000000",
            "EffectiveCost": "180.000000",
            "BillingAccountId": "acc-1",
            "BillingCurrency": "USD",
            "ServiceName": "Virtual Server for VPC",
            "ServiceCategory": "Compute",
            "ResourceId": "res-vm-01",
            "RegionId": "us-south",
            "Tags": '{"Environment": "Production", "Owner": "FinOps"}',
        },
        {
            "ChargePeriodStart": "2026-10-16T00:00:00Z",
            "ChargePeriodEnd": "2026-10-16T01:00:00Z",
            "BilledCost": "100.000000",
            "EffectiveCost": "90.000000",
            "BillingAccountId": "acc-1",
            "BillingCurrency": "USD",
            "ServiceName": "Cloud Object Storage",
            "ServiceCategory": "Storage",
            "ResourceId": "res-cos-01",
            "RegionId": "us-south",
            "Tags": '{"Environment": "Staging"}',
        },
    ]
    norm_oct = [normalizer.normalize_row(r, i + 1) for i, r in enumerate(oct_rows)]
    t_oct = rows_to_arrow_table(norm_oct)
    pq.write_table(t_oct, oct_dir / "part-oct.parquet")

    # Partition 2: November 2026
    nov_dir = tmp_path / "organizations" / org_id / "parquet" / "billing" / "year=2026" / "month=11"
    nov_dir.mkdir(parents=True, exist_ok=True)
    nov_rows = [
        {
            "ChargePeriodStart": "2026-11-05T00:00:00Z",
            "ChargePeriodEnd": "2026-11-05T01:00:00Z",
            "BilledCost": "300.000000",
            "EffectiveCost": "270.000000",
            "BillingAccountId": "acc-1",
            "BillingCurrency": "USD",
            "ServiceName": "Virtual Server for VPC",
            "ServiceCategory": "Compute",
            "ResourceId": "res-vm-02",
            "RegionId": "eu-de",
            "Tags": '{"Environment": "Production"}',
        }
    ]
    norm_nov = [normalizer.normalize_row(r, i + 1) for i, r in enumerate(nov_rows)]
    t_nov = rows_to_arrow_table(norm_nov)
    pq.write_table(t_nov, nov_dir / "part-nov.parquet")

    return engine, org_id


def test_partition_pruning_resolution(populated_engine: tuple[CostExplorerEngine, str]) -> None:
    """Verify resolve_pruned_partitions isolates only matching monthly folders."""
    engine, org_id = populated_engine

    # Query only October 2026
    oct_paths = engine.resolve_pruned_partitions(org_id, "2026-10-01", "2026-10-31")
    assert len(oct_paths) == 1
    assert "month=10" in str(oct_paths[0])
    assert "month=11" not in str(oct_paths[0])

    # Query both October and November 2026
    both_paths = engine.resolve_pruned_partitions(org_id, "2026-10-01", "2026-11-30")
    assert len(both_paths) == 2

    # Query out-of-range (December 2026)
    dec_paths = engine.resolve_pruned_partitions(org_id, "2026-12-01", "2026-12-31")
    assert len(dec_paths) == 0


def test_execute_query_multidimensional(populated_engine: tuple[CostExplorerEngine, str]) -> None:
    """Verify multi-dimensional query execution, grouping, and totals."""
    engine, org_id = populated_engine

    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.DAILY,
        dimensions=["ServiceName", "RegionId"],
        metrics=["EffectiveCost", "BilledCost"],
    )

    resp = engine.execute_query(org_id, req)
    assert resp.rows_scanned == 2
    assert Decimal(resp.total["EffectiveCost"]) == Decimal("270.000000")
    assert Decimal(resp.total["BilledCost"]) == Decimal("300.000000")
    assert resp.reconciliation_conserved is True
    assert len(resp.data) == 2


def test_query_filter_execution(populated_engine: tuple[CostExplorerEngine, str]) -> None:
    """Verify dimension filtering (EQUALS and CONTAINS)."""
    engine, org_id = populated_engine

    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.TOTAL,
        dimensions=["ServiceName"],
        filters=[
            QueryFilter(dimension="ServiceName", operator=FilterOperator.CONTAINS, value="VPC")
        ],
    )

    resp = engine.execute_query(org_id, req)
    assert len(resp.data) == 1
    assert resp.data[0]["ServiceName"] == "Virtual Server for VPC"
    assert Decimal(resp.data[0]["EffectiveCost"]) == Decimal("180.000000")


def test_tag_dimension_and_catchment(populated_engine: tuple[CostExplorerEngine, str]) -> None:
    """Verify custom tag dimensions and pseudo-dimension catchment for missing tags."""
    engine, org_id = populated_engine

    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.TOTAL,
        dimensions=["Tags.Environment", "Tags.Owner"],
    )

    resp = engine.execute_query(org_id, req)
    assert len(resp.data) == 2
    # One row has Owner: FinOps, the other lacks Owner -> should be '(Untagged)'
    owners = [r["tag_Owner"] for r in resp.data]
    assert "FinOps" in owners
    assert "(Untagged)" in owners
    assert resp.reconciliation_conserved is True


def test_query_validation_rejection(populated_engine: tuple[CostExplorerEngine, str]) -> None:
    """Verify unauthorized dimension injection is rejected with QueryValidationError."""
    engine, org_id = populated_engine

    # Malicious SQL injection in dimension
    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        dimensions=["ServiceName; DROP TABLE users;--"],
    )

    with pytest.raises(QueryValidationError):
        engine.execute_query(org_id, req)


def test_zero_baseline_governance_rules() -> None:
    """Verify percentage variance calculation rules for zero and negative baselines."""
    # Rule 1: Zero baseline (New spend) -> None
    assert calculate_percentage_variance(Decimal("1500.00"), Decimal("0.00")) is None

    # Rule 1b: Both zero -> Decimal("0.00")
    assert calculate_percentage_variance(Decimal("0.00"), Decimal("0.00")) == Decimal("0.00")

    # Rule 2: Negative credit baseline -> None
    assert calculate_percentage_variance(Decimal("100.00"), Decimal("-50.00")) is None

    # Rule 3: Normal positive baseline -> 25.00%
    var = calculate_percentage_variance(Decimal("125.00"), Decimal("100.00"))
    assert var == Decimal("25.00")


def test_path_traversal_rejection_in_engine(
    populated_engine: tuple[CostExplorerEngine, str],
) -> None:
    """Verify engine rejects path traversal attempts in organization_id."""
    engine, _ = populated_engine
    with pytest.raises(QueryValidationError):
        engine.resolve_pruned_partitions("../evil_org", "2026-10-01", "2026-10-31")

    with pytest.raises(QueryValidationError):
        engine.resolve_pruned_partitions("org/sub", "2026-10-01", "2026-10-31")


def test_empty_dataset_query_returns_cleanly(tmp_path: Path) -> None:
    """Verify querying an organization with no parquet datasets returns zero-rows cleanly."""
    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path)
    engine = CostExplorerEngine(mgr)
    org_id = "org_no_data"

    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.DAILY,
        dimensions=["ServiceName"],
    )

    resp = engine.execute_query(org_id, req)
    assert resp.rows_scanned == 0
    assert resp.total["EffectiveCost"] == "0.000000"
    assert resp.total["BilledCost"] == "0.000000"
    assert len(resp.data) == 0


def test_multi_currency_totals_separation(tmp_path: Path) -> None:
    """Verify engine separates totals when dataset contains multiple currencies."""
    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path)
    engine = CostExplorerEngine(mgr)
    org_id = "org_multi_curr_engine"

    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_multi_test",
        file_sha256="sha_multi_test",
    )
    rows = [
        {
            "ChargePeriodStart": "2026-10-01T00:00:00Z",
            "ChargePeriodEnd": "2026-10-01T01:00:00Z",
            "BilledCost": "100.000000",
            "EffectiveCost": "100.000000",
            "BillingCurrency": "USD",
            "ServiceName": "Svc-USD",
        },
        {
            "ChargePeriodStart": "2026-10-01T00:00:00Z",
            "ChargePeriodEnd": "2026-10-01T01:00:00Z",
            "BilledCost": "200.000000",
            "EffectiveCost": "200.000000",
            "BillingCurrency": "EUR",
            "ServiceName": "Svc-EUR",
        },
    ]
    norm_rows = [normalizer.normalize_row(r, i + 1) for i, r in enumerate(rows)]
    table = rows_to_arrow_table(norm_rows)
    lake_dir = tmp_path / "organizations" / org_id / "parquet" / "billing"
    part_dir = lake_dir / "year=2026" / "month=10"
    part_dir.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, part_dir / "part.parquet")

    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.TOTAL,
        dimensions=["BillingCurrency"],
    )

    resp = engine.execute_query(org_id, req)
    assert resp.rows_scanned == 2
    assert resp.currency == "MULTI"
    assert resp.totals_by_currency is not None
    assert "USD" in resp.totals_by_currency
    assert "EUR" in resp.totals_by_currency
    assert resp.totals_by_currency["USD"]["EffectiveCost"] == "100.000000"
    assert resp.totals_by_currency["EUR"]["EffectiveCost"] == "200.000000"
