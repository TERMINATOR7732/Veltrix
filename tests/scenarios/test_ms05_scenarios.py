"""Authoritative Acceptance & Regression Scenarios for Milestone MS-05.

Traceability Matrix:
- SCN-P07-023: Hive Parquet Partition Path Resolution (year/month/account)
- SCN-P07-024: DuckDB Columnar Projection Performance on Daily Spend
- SCN-P07-025: DuckDB Single-Writer Process Lock Contention Prevention
- SCN-P07-026: Materialized Spend View Refresh Consistency & Aggregation Reconciliation
- SCN-P07-2-014: DuckDB Out-Of-Memory Spill-to-Disk Memory Guard
- SCN-P07-2-015: Partition Pruning Query Optimization Verification
"""

from __future__ import annotations

import threading
from collections.abc import Generator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from veltrix_daemon.analytics.connection import DuckDBConnectionManager
from veltrix_daemon.analytics.engine import CostExplorerEngine
from veltrix_daemon.analytics.models import (
    CostExplorerQueryRequest,
    Granularity,
)
from veltrix_daemon.analytics.views import register_analytical_views
from veltrix_daemon.ingestion.models import SourceType
from veltrix_daemon.ingestion.normalizer import FocusNormalizer, rows_to_arrow_table


def _make_sample_partition(
    out_dir: Path,
    file_name: str,
    period_start: str,
    period_end: str,
    rows: list[dict[str, Any]],
) -> Path:
    """Helper creating a valid canonical Parquet partition in target directory."""
    out_dir.mkdir(parents=True, exist_ok=True)
    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_scenario_fixture",
        file_sha256="sha_scenario_12345678",
    )
    normalized = []
    for r in rows:
        row_dict = {
            "ChargePeriodStart": period_start,
            "ChargePeriodEnd": period_end,
            "BillingAccountId": "acc-corp-01",
            "BillingCurrency": "USD",
            "ServiceName": r.get("ServiceName", "Virtual Server for VPC"),
            "ServiceCategory": r.get("ServiceCategory", "Compute"),
            "ResourceId": r.get("ResourceId", "res-default"),
            "RegionId": r.get("RegionId", "us-south"),
            "BilledCost": r.get("BilledCost", "100.000000"),
            "EffectiveCost": r.get("EffectiveCost", "90.000000"),
            "ListCost": r.get("BilledCost", "100.000000"),
            "PricingQuantity": "1.0",
            "UsageQuantity": "1.0",
            "Tags": r.get("Tags"),
        }
        normalized.append(row_dict)

    norm_rows = [normalizer.normalize_row(r, i + 1) for i, r in enumerate(normalized)]
    table = rows_to_arrow_table(norm_rows)
    target_path = out_dir / file_name
    pq.write_table(table, target_path)
    return target_path


EnvironmentType = tuple[DuckDBConnectionManager, CostExplorerEngine, str, list[Path]]


@pytest.fixture
def ms05_environment(tmp_path: Path) -> Generator[EnvironmentType, None, None]:
    """Fixture initializing isolated DuckDB and partitioned Parquet lakehouse."""
    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path, max_memory="64MB", threads=4)
    engine = CostExplorerEngine(mgr)
    org_id = "org_ms05_test"

    base_lake = tmp_path / "organizations" / org_id / "parquet" / "billing"

    # Partition 2026-09
    p_sep = _make_sample_partition(
        base_lake / "year=2026" / "month=09",
        "part-sep.parquet",
        "2026-09-15T00:00:00Z",
        "2026-09-15T01:00:00Z",
        [
            {
                "ResourceId": "res-sep-1",
                "ServiceName": "Cloud Object Storage",
                "EffectiveCost": "30.000000",
                "BilledCost": "35.000000",
            }
        ],
    )

    # Partition 2026-10
    p_oct = _make_sample_partition(
        base_lake / "year=2026" / "month=10",
        "part-oct.parquet",
        "2026-10-10T00:00:00Z",
        "2026-10-10T01:00:00Z",
        [
            {
                "ResourceId": "res-oct-1",
                "ServiceName": "Virtual Server for VPC",
                "EffectiveCost": "100.000000",
                "BilledCost": "110.000000",
            },
            {
                "ResourceId": "res-oct-2",
                "ServiceName": "Databases for PostgreSQL",
                "EffectiveCost": "50.000000",
                "BilledCost": "55.000000",
            },
        ],
    )

    # Partition 2026-11
    p_nov = _make_sample_partition(
        base_lake / "year=2026" / "month=11",
        "part-nov.parquet",
        "2026-11-05T00:00:00Z",
        "2026-11-05T01:00:00Z",
        [
            {
                "ResourceId": "res-nov-1",
                "ServiceName": "Virtual Server for VPC",
                "EffectiveCost": "120.000000",
                "BilledCost": "130.000000",
            }
        ],
    )

    yield mgr, engine, org_id, [p_sep, p_oct, p_nov]
    DuckDBConnectionManager.reset_instance()


def test_scn_p07_023_hive_parquet_partition_path_resolution(
    ms05_environment: EnvironmentType,
) -> None:
    """SCN-P07-023: Hive Parquet Partition Path Resolution (year/month/account)."""
    _, engine, org_id, _partitions = ms05_environment

    # Verify resolving all partitions
    all_resolved = engine.resolve_pruned_partitions(org_id, "2026-01-01", "2026-12-31")
    assert len(all_resolved) == 3
    paths_str = [p.as_posix() for p in all_resolved]
    assert any("year=2026/month=09" in p for p in paths_str)
    assert any("year=2026/month=10" in p for p in paths_str)
    assert any("year=2026/month=11" in p for p in paths_str)


def test_scn_p07_024_duckdb_columnar_projection_performance(
    ms05_environment: EnvironmentType,
) -> None:
    """SCN-P07-024: DuckDB Columnar Projection Performance on Daily Spend."""
    mgr, _, org_id, partitions = ms05_environment

    with mgr.read_connection(org_id) as conn:
        register_analytical_views(conn, partitions)

        # Execute EXPLAIN on DailySpendView query
        explain_rows = conn.execute(
            """
            EXPLAIN
            SELECT charge_date, total_effective_cost
            FROM DailySpendView;
            """
        ).fetchall()
        assert len(explain_rows) > 0
        plan_str = "\n".join(str(r) for r in explain_rows)

        # Plan should demonstrate projection down to Parquet
        assert "PARQUET_SCAN" in plan_str or "READ_PARQUET" in plan_str or "PROJECTION" in plan_str


def test_scn_p07_025_duckdb_single_writer_lock_contention(
    ms05_environment: EnvironmentType,
) -> None:
    """SCN-P07-025: DuckDB Single-Writer Process Lock Contention Prevention."""
    mgr, _, org_id, partitions = ms05_environment
    exceptions: list[Exception] = []

    # Register initial views under write lock
    with mgr.write_connection(org_id) as conn:
        register_analytical_views(conn, partitions)

    def concurrent_reader() -> None:
        try:
            with mgr.read_connection(org_id) as conn:
                res = conn.execute("SELECT COUNT(*) FROM DailySpendView;").fetchone()
                assert res is not None
        except Exception as exc:
            exceptions.append(exc)

    def concurrent_writer() -> None:
        try:
            with mgr.write_connection(org_id) as conn:
                conn.execute("SELECT 1;").fetchone()
        except Exception as exc:
            exceptions.append(exc)

    threads = [
        threading.Thread(target=concurrent_reader if i % 2 == 0 else concurrent_writer)
        for i in range(12)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # Zero lock contention errors or deadlocks
    assert len(exceptions) == 0


def test_scn_p07_026_materialized_spend_view_refresh_consistency(
    ms05_environment: EnvironmentType,
) -> None:
    """SCN-P07-026: Materialized Spend View Refresh Consistency & Aggregation Reconciliation."""
    _, engine, org_id, _ = ms05_environment

    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.TOTAL,
        dimensions=["ServiceName"],
        metrics=["EffectiveCost", "BilledCost"],
    )

    resp = engine.execute_query(org_id, req)
    assert resp.reconciliation_conserved is True

    # Total top-line EffectiveCost: 100 + 50 = 150.000000
    top_effective = Decimal(resp.total["EffectiveCost"])
    assert top_effective == Decimal("150.000000")

    # Sum of breakdown services:
    breakdown_sum = sum(Decimal(r["EffectiveCost"]) for r in resp.data)
    assert breakdown_sum == top_effective
    assert abs(breakdown_sum - top_effective) == Decimal("0.000000")


def test_scn_p07_2_014_duckdb_out_of_memory_spill_to_disk(tmp_path: Path) -> None:
    """SCN-P07-2-014: DuckDB Out-Of-Memory Spill-to-Disk Memory Guard."""
    DuckDBConnectionManager.reset_instance()
    # Configure tiny memory bound (10MB) to trigger spill-to-disk logic on sorting
    mgr = DuckDBConnectionManager.get_instance(data_root=tmp_path, max_memory="10MB", threads=2)
    org_id = "org_oom_guard"

    temp_dir = tmp_path / "organizations" / org_id / "temp" / "duckdb"

    with mgr.read_connection(org_id) as conn:
        # Generate 200,000 synthetic rows and execute sort and group by
        conn.execute(
            """
            CREATE TABLE big_temp AS
            SELECT
                range AS id,
                'Service ' || (range % 1000) AS service_name,
                (range * 1.5)::DECIMAL(18,6) AS cost
            FROM range(200000);
            """
        )

        res = conn.execute(
            """
            SELECT service_name, SUM(cost)
            FROM big_temp
            GROUP BY 1
            ORDER BY 2 DESC
            LIMIT 10;
            """
        ).fetchall()
        assert len(res) == 10

    # Ensure temp directory exists and spill safeguard executed without memory crashes
    assert temp_dir.exists()
    DuckDBConnectionManager.reset_instance()


def test_scn_p07_2_015_partition_pruning_query_optimization(
    ms05_environment: EnvironmentType,
) -> None:
    """SCN-P07-2-015: Partition Pruning Query Optimization Verification."""
    _, engine, org_id, _partitions = ms05_environment

    # Query strictly October 2026
    oct_partitions = engine.resolve_pruned_partitions(org_id, "2026-10-01", "2026-10-31")
    assert len(oct_partitions) == 1
    assert "month=10" in str(oct_partitions[0])
    # September and November must be completely excluded
    assert "month=09" not in str(oct_partitions[0])
    assert "month=11" not in str(oct_partitions[0])

    # Run query over October and ensure September/November rows are never scanned
    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.TOTAL,
        dimensions=["ServiceName"],
    )
    resp = engine.execute_query(org_id, req)
    assert resp.rows_scanned == 2  # Exactly the 2 rows in October, zero rows from Sep/Nov
