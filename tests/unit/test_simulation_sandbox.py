"""Unit tests for Ephemeral in-memory DuckDB simulation sandbox."""

from __future__ import annotations

import pytest

from veltrix_daemon.simulation.sandbox import DuckDBSandbox


def test_duckdb_sandbox_lifecycle() -> None:
    """Test clean startup, query execution, and teardown of in-memory sandbox."""
    with DuckDBSandbox(organization_id="org_sandbox_01", memory_limit_mb=256) as sandbox:
        assert sandbox.connection is not None

        # Verify sandbox tables created
        res = sandbox.query(
            """
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = 'main' ORDER BY table_name;
            """
        )
        table_names = [r[0] for r in res]
        assert "sandbox_metric_samples" in table_names
        assert "sandbox_workload_demands" in table_names
        assert "sandbox_container_pods" in table_names

        # Load samples and query
        data = [
            ("2026-11-09 12:00:00", 0.45, "ratio"),
            ("2026-11-09 12:05:00", 0.55, "ratio"),
        ]
        sandbox.load_metric_series("res_01", "cpu_usage", data)

        rows = sandbox.query(
            "SELECT AVG(value), COUNT(*) FROM sandbox_metric_samples WHERE resource_id = ?;",
            ["res_01"],
        )
        assert rows[0][0] == pytest.approx(0.50, rel=1e-3)
        assert rows[0][1] == 2

    # After exiting with block, connection should be closed
    assert sandbox._is_closed is True
    with pytest.raises(RuntimeError, match="Sandbox connection is closed"):
        _ = sandbox.connection
