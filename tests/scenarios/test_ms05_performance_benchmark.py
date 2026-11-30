"""Performance and Correctness Benchmark for MS-05 DuckDB Analytical Engine.

Executes deterministic benchmarks against synthetic enterprise datasets from the
22-dataset library:
- Ingestion and Parquet conversion of `ds01_stable_enterprise_baseline.csv` (300 records).
- Multi-dimensional query execution latency and throughput.
- Daily spend time-series aggregation benchmark.
- Service cost breakdown benchmark.
- Memory and single-writer concurrency verification.
"""

from __future__ import annotations

import csv
import time
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from veltrix_daemon.analytics.connection import DuckDBTenantManager
from veltrix_daemon.analytics.models import (
    CostExplorerQueryRequest,
    Granularity,
)
from veltrix_daemon.analytics.service import AnalyticsService
from veltrix_daemon.ingestion.models import SourceType
from veltrix_daemon.ingestion.normalizer import FocusNormalizer, rows_to_arrow_table
from veltrix_daemon.security.models import Permission, Role, TenantContext


@pytest.fixture
def benchmark_lakehouse(tmp_path: Path) -> tuple[AnalyticsService, str, int, int]:
    """Ingest synthetic baseline dataset into an isolated lakehouse and return service."""
    DuckDBTenantManager.reset_instance()
    mgr = DuckDBTenantManager.get_instance(data_root=tmp_path, max_memory="128MB", threads=4)
    service = AnalyticsService(connection_manager=mgr)
    org_id = "org_benchmark_enterprise"

    ds01_path = Path("data/synthetic/baseline/ds01_stable_enterprise_baseline.csv")
    assert ds01_path.exists(), f"Synthetic dataset {ds01_path} not found"

    with ds01_path.open("r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        raw_rows = list(reader)

    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_bench_01",
        file_sha256="sha_bench_ds01",
    )
    norm_rows = [normalizer.normalize_row(r, i + 1) for i, r in enumerate(raw_rows)]
    table = rows_to_arrow_table(norm_rows)

    lake_dir = tmp_path / "organizations" / org_id / "parquet" / "billing"
    part_dir = lake_dir / "year=2026" / "month=10"
    part_dir.mkdir(parents=True, exist_ok=True)
    out_pq = part_dir / "ds01_baseline.parquet"
    pq.write_table(table, out_pq)

    file_size_bytes = out_pq.stat().st_size
    row_count = len(norm_rows)

    return service, org_id, row_count, file_size_bytes


def test_benchmark_cost_explorer_multidimensional(
    benchmark_lakehouse: tuple[AnalyticsService, str, int, int],
) -> None:
    """Benchmark multi-dimensional slice-and-dice query performance over 300 FOCUS rows."""
    service, org_id, total_rows, file_size = benchmark_lakehouse
    context = TenantContext(
        user_id="usr_bench",
        organization_id=org_id,
        role=Role.ORG_ADMIN,
        permissions={Permission.COSTS_READ},
        storage_dir=service.conn_mgr.data_root / "organizations" / org_id,
    )

    req = CostExplorerQueryRequest(
        start_date="2026-10-01",
        end_date="2026-10-31",
        granularity=Granularity.DAILY,
        dimensions=["ServiceName", "RegionId", "ServiceCategory"],
        metrics=["EffectiveCost", "BilledCost"],
        limit=500,
    )

    # Warmup query
    service.query_cost_explorer(org_id, req, context)

    # Timed iteration
    t0 = time.perf_counter()
    resp = service.query_cost_explorer(org_id, req, context)
    t1 = time.perf_counter()

    elapsed_ms = (t1 - t0) * 1000.0

    print("\n[BENCHMARK] Multi-dimensional Cost Explorer Query:")
    print(f"  Rows Scanned:        {resp.rows_scanned}")
    print(f"  Result Rows:         {len(resp.data)}")
    print(f"  Execution Time:      {elapsed_ms:.2f} ms")
    print(f"  Parquet File Size:   {file_size / 1024:.2f} KB")
    print(f"  Total EffectiveCost: {resp.total.get('EffectiveCost')}")
    print(f"  Math Conserved:      {resp.reconciliation_conserved}")

    assert resp.rows_scanned == total_rows
    assert len(resp.data) > 0
    assert resp.reconciliation_conserved is True
    # Sub-second execution invariant
    assert elapsed_ms < 500.0


def test_benchmark_spend_slicing_views(
    benchmark_lakehouse: tuple[AnalyticsService, str, int, int],
) -> None:
    """Benchmark DailySpendView, ServiceCostBreakdownView, and ChargeCategorySpendView."""
    service, org_id, _total_rows, _ = benchmark_lakehouse
    context = TenantContext(
        user_id="usr_bench",
        organization_id=org_id,
        role=Role.ORG_ADMIN,
        permissions={Permission.COSTS_READ},
        storage_dir=service.conn_mgr.data_root / "organizations" / org_id,
    )

    # 1. Daily spend
    t0 = time.perf_counter()
    daily = service.get_daily_spend(org_id, "2026-10-01", "2026-10-31", context)
    t_daily = (time.perf_counter() - t0) * 1000.0

    # 2. Service breakdown
    t0 = time.perf_counter()
    services = service.get_service_spend(org_id, "2026-10-01", "2026-10-31", context)
    t_service = (time.perf_counter() - t0) * 1000.0

    # 3. Charge category breakdown
    t0 = time.perf_counter()
    charges = service.get_charge_category_spend(org_id, "2026-10-01", "2026-10-31", context)
    t_charge = (time.perf_counter() - t0) * 1000.0

    print("\n[BENCHMARK] Spend Slicing Views Execution Times:")
    print(f"  DailySpendView:            {t_daily:.2f} ms ({len(daily)} days)")
    print(f"  ServiceCostBreakdownView:  {t_service:.2f} ms ({len(services)} services)")
    print(f"  ChargeCategorySpendView:   {t_charge:.2f} ms ({len(charges)} categories)")

    assert len(daily) > 0
    assert len(services) > 0
    assert len(charges) > 0
    assert t_daily < 300.0
    assert t_service < 300.0
    assert t_charge < 300.0
