"""Ephemeral in-memory DuckDB simulation sandbox.

Implements MS-08 Section 4 & 5 isolation and lifecycle requirements:
- Ephemeral in-memory DuckDB connection (duckdb.connect(":memory:")).
- Complete isolation from production persistent Parquet files and SQLite records.
- Multi-tenant data segregation.
- Bounded execution limits and deterministic lifecycle cleanup.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from types import TracebackType
from typing import Any

import duckdb

logger = logging.getLogger("veltrix_daemon.simulation.sandbox")


class DuckDBSandbox:
    """Isolated, ephemeral in-memory analytical environment for what-if scenarios."""

    def __init__(
        self,
        organization_id: str,
        memory_limit_mb: int = 512,
        threads: int = 2,
    ) -> None:
        self.organization_id = organization_id
        self.memory_limit_mb = memory_limit_mb
        self.threads = threads
        self.sandbox_id = f"sandbox_{uuid.uuid4().hex[:12]}"
        self._conn: duckdb.DuckDBPyConnection | None = None
        self._is_closed = False

    def __enter__(self) -> DuckDBSandbox:
        self.initialize()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def initialize(self) -> None:
        """Create the ephemeral in-memory database and configure safety limits."""
        if self._conn is not None:
            return

        self._conn = duckdb.connect(":memory:")
        # Configure resource governance bounds
        self._conn.execute(f"SET memory_limit = '{self.memory_limit_mb}MB';")
        self._conn.execute(f"SET threads = {self.threads};")

        # Bootstrap sandbox baseline tables
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sandbox_metric_samples (
                timestamp TIMESTAMP,
                resource_id VARCHAR,
                metric_name VARCHAR,
                value DOUBLE,
                unit VARCHAR
            );

            CREATE TABLE IF NOT EXISTS sandbox_workload_demands (
                timestamp TIMESTAMP,
                resource_id VARCHAR,
                cpu_demand DOUBLE,
                memory_demand DOUBLE,
                iops_demand DOUBLE
            );

            CREATE TABLE IF NOT EXISTS sandbox_container_pods (
                pod_id VARCHAR,
                name VARCHAR,
                cpu_mcpu INTEGER,
                memory_bytes BIGINT,
                zone_constraint VARCHAR
            );
            """
        )
        logger.debug(
            "Initialized ephemeral DuckDB simulation sandbox %s for org %s",
            self.sandbox_id,
            self.organization_id,
        )

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        if self._conn is None or self._is_closed:
            raise RuntimeError("Sandbox connection is closed or not initialized.")
        return self._conn

    def load_metric_series(
        self,
        resource_id: str,
        metric_name: str,
        data: Sequence[tuple[str, float, str]],  # (timestamp, value, unit)
    ) -> None:
        """Load historical telemetry points into the isolated sandbox."""
        if not data:
            return
        conn = self.connection
        conn.executemany(
            """
            INSERT INTO sandbox_metric_samples (timestamp, resource_id, metric_name, value, unit)
            VALUES (CAST(? AS TIMESTAMP), ?, ?, ?, ?);
            """,
            [(ts, resource_id, metric_name, val, unit) for ts, val, unit in data],
        )

    def load_workload_demands(
        self,
        resource_id: str,
        demands: Sequence[tuple[str, float, float, float]],  # (ts, cpu, mem, iops)
    ) -> None:
        """Load pre-computed multidimensional physical demand series into sandbox."""
        if not demands:
            return
        conn = self.connection
        conn.executemany(
            """
            INSERT INTO sandbox_workload_demands (
                timestamp, resource_id, cpu_demand, memory_demand, iops_demand
            )
            VALUES (CAST(? AS TIMESTAMP), ?, ?, ?, ?);
            """,
            [(ts, resource_id, c, m, i) for ts, c, m, i in demands],
        )

    def query(self, sql: str, params: Sequence[Any] | None = None) -> list[tuple[Any, ...]]:
        """Execute a query within the isolated sandbox with parameter binding."""
        conn = self.connection
        if params is not None:
            return conn.execute(sql, list(params)).fetchall()
        return conn.execute(sql).fetchall()

    def close(self) -> None:
        """Safely release the in-memory DuckDB database and resources."""
        if not self._is_closed and self._conn is not None:
            try:
                self._conn.close()
            except Exception as e:
                logger.warning("Error closing DuckDB sandbox %s: %s", self.sandbox_id, e)
            finally:
                self._conn = None
                self._is_closed = True
                logger.debug("Released DuckDB simulation sandbox %s", self.sandbox_id)
