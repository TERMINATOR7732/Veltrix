"""Singleton DuckDB Connection Manager and Resource Governance.

Implements WP-05.2 & SCN-P07-025:
- Singleton lifecycle management.
- Per-tenant connection and concurrency isolation.
- Single-writer process lock protection via tenant-specific mutexes.
- Out-of-memory spill-to-disk safeguards (max_memory, temp_directory).
- Thread-safe query execution and resource cleanup.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb

logger = logging.getLogger("veltrix_daemon.analytics.connection")


class DuckDBConnectionError(Exception):
    """Raised when DuckDB initialization or connection fails."""


class DuckDBConnectionManager:
    """Manages embedded DuckDB connections, resource boundaries, and concurrency."""

    _instance: DuckDBConnectionManager | None = None
    _singleton_lock: threading.Lock = threading.Lock()

    def __init__(
        self,
        data_root: Path | str,
        max_memory: str = "512MB",
        threads: int = 4,
    ) -> None:
        self.data_root = Path(data_root)
        self.max_memory = max_memory
        self.threads = threads
        self._tenant_locks: dict[str, threading.RLock] = {}
        self._tenant_connections: dict[str, duckdb.DuckDBPyConnection] = {}
        self._meta_lock: threading.Lock = threading.Lock()
        self._closed = False

    @classmethod
    def get_instance(
        cls,
        data_root: Path | str | None = None,
        max_memory: str = "512MB",
        threads: int = 4,
    ) -> DuckDBConnectionManager:
        """Retrieve or create process-level singleton instance."""
        target_root = Path(data_root) if data_root is not None else None
        if cls._instance is None or (
            target_root is not None and cls._instance.data_root != target_root
        ):
            with cls._singleton_lock:
                if cls._instance is None or (
                    target_root is not None and cls._instance.data_root != target_root
                ):
                    if cls._instance is not None:
                        cls._instance.close_all()
                    if target_root is None:
                        raise DuckDBConnectionError("data_root required for initial creation")
                    cls._instance = cls(target_root, max_memory=max_memory, threads=threads)
        return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Reset singleton (primarily for test teardowns)."""
        with cls._singleton_lock:
            if cls._instance is not None:
                cls._instance.close_all()
                cls._instance = None

    def get_tenant_lock(self, organization_id: str) -> threading.RLock:
        """Return or create a thread-safe reentrant lock for a specific tenant."""
        with self._meta_lock:
            if organization_id not in self._tenant_locks:
                self._tenant_locks[organization_id] = threading.RLock()
            return self._tenant_locks[organization_id]

    def _get_or_create_connection(self, organization_id: str) -> duckdb.DuckDBPyConnection:
        """Get or initialize the DuckDB database connection for a tenant."""
        if self._closed:
            raise DuckDBConnectionError("Connection manager is closed.")

        with self._meta_lock:
            if organization_id in self._tenant_connections:
                return self._tenant_connections[organization_id]

            # Establish tenant directory layout
            org_dir = self.data_root / "organizations" / organization_id
            temp_dir = org_dir / "temp" / "duckdb"
            temp_dir.mkdir(parents=True, exist_ok=True)

            # In-memory database with disk-spill configured to tenant scratch space
            conn = duckdb.connect(":memory:")

            # Apply strict resource governance invariants
            conn.execute(f"SET max_memory = '{self.max_memory}';")
            conn.execute(f"SET threads = {self.threads};")
            conn.execute("SET preserve_insertion_order = false;")
            conn.execute(f"SET temp_directory = '{temp_dir.as_posix()}';")

            self._tenant_connections[organization_id] = conn
            logger.info(
                "Initialized DuckDB instance for organization %s (max_memory=%s, threads=%d)",
                organization_id,
                self.max_memory,
                self.threads,
            )
            return conn

    @contextmanager
    def read_connection(
        self,
        organization_id: str,
    ) -> Generator[duckdb.DuckDBPyConnection, None, None]:
        """Provide a read connection/cursor for concurrent analytical queries."""
        conn = self._get_or_create_connection(organization_id)
        # Create a lightweight cursor to isolate transaction/execution state
        cursor = conn.cursor()
        try:
            yield cursor
        finally:
            cursor.close()

    @contextmanager
    def write_connection(
        self,
        organization_id: str,
    ) -> Generator[duckdb.DuckDBPyConnection, None, None]:
        """Provide an exclusive single-writer connection with tenant lock acquired."""
        lock = self.get_tenant_lock(organization_id)
        with lock:
            conn = self._get_or_create_connection(organization_id)
            cursor = conn.cursor()
            try:
                yield cursor
            finally:
                cursor.close()

    def execute_query(
        self,
        organization_id: str,
        sql: str,
        parameters: list[Any] | None = None,
    ) -> list[tuple[Any, ...]]:
        """Execute query safely under read connection."""
        with self.read_connection(organization_id) as cur:
            if parameters:
                cur.execute(sql, parameters)
            else:
                cur.execute(sql)
            return cur.fetchall()

    def close_tenant(self, organization_id: str) -> None:
        """Close connection for a single tenant."""
        with self._meta_lock:
            conn = self._tenant_connections.pop(organization_id, None)
            if conn:
                try:
                    conn.close()
                except Exception as exc:
                    logger.warning(
                        "Error closing DuckDB connection for %s: %s",
                        organization_id,
                        exc,
                    )

    def close_all(self) -> None:
        """Safely close all tenant connections upon daemon shutdown."""
        with self._meta_lock:
            self._closed = True
            for org_id, conn in list(self._tenant_connections.items()):
                try:
                    conn.close()
                except Exception as exc:
                    logger.warning("Error closing DuckDB connection for %s: %s", org_id, exc)
            self._tenant_connections.clear()
            self._tenant_locks.clear()
            logger.info("Closed all DuckDB connections.")
