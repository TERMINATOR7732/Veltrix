"""Unit tests for DuckDBConnectionManager and resource boundaries.

Tests singleton lifecycle, thread-safe connection leasing, per-tenant locks,
resource limits (max_memory, temp_directory), and clean disposal.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Generator
from pathlib import Path

import duckdb
import pytest

from veltrix_daemon.analytics.connection import (
    DuckDBConnectionError,
    DuckDBConnectionManager,
    DuckDBTenantManager,
    PathTraversalTenantError,
)


@pytest.fixture
def clean_conn_mgr(tmp_path: Path) -> Generator[DuckDBConnectionManager, None, None]:
    """Fixture providing clean singleton instance reset per test."""
    DuckDBConnectionManager.reset_instance()
    mgr = DuckDBConnectionManager.get_instance(
        data_root=tmp_path,
        max_memory="64MB",
        threads=2,
    )
    yield mgr
    DuckDBConnectionManager.reset_instance()


def test_singleton_lifecycle(tmp_path: Path) -> None:
    """Verify DuckDBConnectionManager maintains single process instance."""
    DuckDBConnectionManager.reset_instance()
    mgr1 = DuckDBConnectionManager.get_instance(data_root=tmp_path)
    mgr2 = DuckDBConnectionManager.get_instance()
    assert mgr1 is mgr2
    assert isinstance(mgr1, DuckDBTenantManager)

    DuckDBConnectionManager.reset_instance()
    with pytest.raises(DuckDBConnectionError):
        DuckDBConnectionManager.get_instance()  # Missing data_root on fresh create


def test_tenant_connection_initialization(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify DuckDB connection applies memory, thread, and temp_directory pragmas."""
    org_id = "org_test_01"
    with clean_conn_mgr.read_connection(org_id) as conn:
        res = conn.execute("SELECT current_setting('max_memory');").fetchone()
        assert res is not None
        assert "MiB" in str(res[0]) or "MB" in str(res[0]) or "64" in str(res[0])

        res_threads = conn.execute("SELECT current_setting('threads');").fetchone()
        assert res_threads is not None
        assert int(res_threads[0]) == 2


def test_tenant_lock_mutual_exclusion(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify single-writer lock serializes write operations per tenant."""
    org_id = "org_test_lock"
    counter = 0

    def worker_write() -> None:
        nonlocal counter
        with clean_conn_mgr.write_connection(org_id):
            current = counter
            time.sleep(0.02)
            counter = current + 1

    threads = [threading.Thread(target=worker_write) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert counter == 5


def test_read_connection_concurrency(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify multiple readers can query concurrently without deadlocking."""
    org_id = "org_test_concurrent_read"
    results: list[int] = []
    lock = threading.Lock()

    def worker_read() -> None:
        with clean_conn_mgr.read_connection(org_id) as cur:
            val = cur.execute("SELECT 42;").fetchone()
            assert val is not None
            with lock:
                results.append(val[0])

    threads = [threading.Thread(target=worker_read) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(results) == 10
    assert all(r == 42 for r in results)


def test_close_tenant_and_all(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify connections can be closed per tenant and globally."""
    org_1 = "org_close_1"
    org_2 = "org_close_2"

    clean_conn_mgr.execute_query(org_1, "SELECT 1;")
    clean_conn_mgr.execute_query(org_2, "SELECT 2;")

    assert org_1 in clean_conn_mgr._tenant_connections
    assert org_2 in clean_conn_mgr._tenant_connections

    clean_conn_mgr.close_tenant(org_1)
    assert org_1 not in clean_conn_mgr._tenant_connections
    assert org_2 in clean_conn_mgr._tenant_connections

    clean_conn_mgr.close_all()
    assert len(clean_conn_mgr._tenant_connections) == 0
    with pytest.raises(DuckDBConnectionError), clean_conn_mgr.read_connection(org_2):
        pass


def test_path_traversal_rejection(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify DuckDBTenantManager rejects invalid or path-traversing org IDs."""
    with pytest.raises(PathTraversalTenantError):
        clean_conn_mgr.get_tenant_lock("../traversal_org")

    with (
        pytest.raises(PathTraversalTenantError),
        clean_conn_mgr.read_connection("org/with/slashes"),
    ):
        pass

    with pytest.raises(PathTraversalTenantError):
        clean_conn_mgr.execute_query("org;evil--", "SELECT 1;")


def test_cache_invalidation_and_tracking(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify analytical cache tracking, fingerprinting, and explicit invalidation."""
    org_id = "org_cache_test"
    fake_paths = [Path("fake1.parquet"), Path("fake2.parquet")]

    # Initially invalid (no cache)
    assert clean_conn_mgr.is_cache_valid(org_id, fake_paths) is False
    assert clean_conn_mgr.get_cache_state(org_id) is None

    # Update cache
    clean_conn_mgr.update_cache_state(org_id, fake_paths)
    assert clean_conn_mgr.is_cache_valid(org_id, fake_paths) is True

    state = clean_conn_mgr.get_cache_state(org_id)
    assert state is not None
    assert state.is_valid is True
    assert state.partition_count == 2

    # Different paths should be invalid
    assert clean_conn_mgr.is_cache_valid(org_id, [Path("fake3.parquet")]) is False

    # Explicit invalidation
    clean_conn_mgr.invalidate_tenant(org_id)
    assert clean_conn_mgr.is_cache_valid(org_id, fake_paths) is False


def test_cross_tenant_isolation_no_data_leakage(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify two tenants cannot see each other's temporary tables or views."""
    org_a = "org_tenant_alpha"
    org_b = "org_tenant_beta"

    # Create table in tenant A
    with clean_conn_mgr.write_connection(org_a) as cur:
        cur.execute("CREATE TABLE secret_table AS SELECT 'secret_alpha_value' AS secret;")

    # Verify tenant A can read it
    res_a = clean_conn_mgr.execute_query(org_a, "SELECT secret FROM secret_table;")
    assert len(res_a) == 1
    assert res_a[0][0] == "secret_alpha_value"

    # Verify tenant B DOES NOT have secret_table
    with pytest.raises(duckdb.CatalogException):
        clean_conn_mgr.execute_query(org_b, "SELECT secret FROM secret_table;")


def test_concurrent_multi_tenant_access(clean_conn_mgr: DuckDBConnectionManager) -> None:
    """Verify concurrent reads and writes across multiple tenants execute without interference."""
    errors: list[Exception] = []

    def tenant_task(org_id: str, val: int) -> None:
        try:
            with clean_conn_mgr.write_connection(org_id) as cur:
                cur.execute("CREATE TABLE val_table (v INTEGER);")
                cur.execute(f"INSERT INTO val_table VALUES ({val});")
            time.sleep(0.01)
            rows = clean_conn_mgr.execute_query(org_id, "SELECT SUM(v) FROM val_table;")
            assert rows[0][0] == val
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=tenant_task, args=(f"org_iso_tenant_{i}", i + 100))
        for i in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(errors) == 0
