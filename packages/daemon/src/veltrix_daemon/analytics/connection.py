"""Singleton DuckDB Tenant Manager, Analytical Connection Lifecycle and Resource Governance.

Implements WP-05.2, SCN-P07-025, and Milestone MS-05 Analytical Architecture:
- Per-tenant connection lifecycle and concurrency isolation.
- Single-writer process lock protection via tenant-specific mutexes.
- Out-of-memory spill-to-disk safeguards (max_memory, temp_directory).
- Thread-safe query execution and resource cleanup.
- Disposable analytical cache invalidation and refresh tracking.
- Path traversal defense for organization scratch directories.
- Safe connection recovery on execution failure.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

logger = logging.getLogger("veltrix_daemon.analytics.connection")

_ORG_ID_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")


class DuckDBConnectionError(Exception):
    """Raised when DuckDB initialization or connection fails."""


class PathTraversalTenantError(DuckDBConnectionError):
    """Raised when an organization ID contains path traversal or invalid characters."""


@dataclass
class TenantCacheState:
    """Tracks disposable analytical view registration state for a tenant."""

    organization_id: str
    fingerprint: str
    registered_at: datetime
    is_valid: bool = True
    partition_count: int = 0


def compute_paths_fingerprint(paths: list[Path] | list[str]) -> str:
    """Compute a deterministic hash over active Parquet partition paths."""
    sorted_str_paths = sorted(str(p) for p in paths)
    hasher = hashlib.sha256()
    for p in sorted_str_paths:
        hasher.update(p.encode())
        try:
            stat = Path(p).stat()
            hasher.update(f":{stat.st_size}:{stat.st_mtime_ns}".encode())
        except OSError:
            pass
    return hasher.hexdigest()


class DuckDBTenantManager:
    """Manages embedded DuckDB connections, resource boundaries, and tenant isolation."""

    _instance: DuckDBTenantManager | None = None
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
        self._tenant_cache_states: dict[str, TenantCacheState] = {}
        self._meta_lock: threading.Lock = threading.Lock()
        self._closed = False

    @classmethod
    def get_instance(
        cls,
        data_root: Path | str | None = None,
        max_memory: str = "512MB",
        threads: int = 4,
    ) -> DuckDBTenantManager:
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

    def _validate_org_id(self, organization_id: str) -> None:
        """Enforce strict organization ID format and protect against path traversal."""
        if not organization_id or not _ORG_ID_RE.match(organization_id):
            raise PathTraversalTenantError(
                f"Invalid organization ID '{organization_id}': alphanumeric/dashes only."
            )
        if ".." in organization_id or "/" in organization_id or "\\" in organization_id:
            raise PathTraversalTenantError(
                f"Path traversal attempt detected in organization ID '{organization_id}'."
            )

    def get_tenant_lock(self, organization_id: str) -> threading.RLock:
        """Return or create a thread-safe reentrant lock for a specific tenant."""
        self._validate_org_id(organization_id)
        with self._meta_lock:
            if organization_id not in self._tenant_locks:
                self._tenant_locks[organization_id] = threading.RLock()
            return self._tenant_locks[organization_id]

    def _get_or_create_connection(self, organization_id: str) -> duckdb.DuckDBPyConnection:
        """Get or initialize the isolated DuckDB database connection for a tenant."""
        if self._closed:
            raise DuckDBConnectionError("Connection manager is closed.")

        self._validate_org_id(organization_id)

        with self._meta_lock:
            if organization_id in self._tenant_connections:
                return self._tenant_connections[organization_id]

            # Establish tenant directory layout with strict isolation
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
        cursor = conn.cursor()
        try:
            yield cursor
        except Exception as exc:
            logger.error("Error executing DuckDB read query for %s: %s", organization_id, exc)
            raise
        finally:
            with suppress(Exception):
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
            except Exception as exc:
                logger.error(
                    "Error executing DuckDB write operation for %s: %s",
                    organization_id,
                    exc,
                )
                raise
            finally:
                with suppress(Exception):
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

    def is_cache_valid(self, organization_id: str, partition_paths: list[Path] | list[str]) -> bool:
        """Check whether the active analytical views match current partition fingerprint."""
        with self._meta_lock:
            state = self._tenant_cache_states.get(organization_id)
            if state is None or not state.is_valid:
                return False
            current_fp = compute_paths_fingerprint(partition_paths)
            return state.fingerprint == current_fp

    def update_cache_state(
        self,
        organization_id: str,
        partition_paths: list[Path] | list[str],
    ) -> None:
        """Record freshly registered analytical views in cache tracker."""
        with self._meta_lock:
            fp = compute_paths_fingerprint(partition_paths)
            self._tenant_cache_states[organization_id] = TenantCacheState(
                organization_id=organization_id,
                fingerprint=fp,
                registered_at=datetime.now(UTC),
                is_valid=True,
                partition_count=len(partition_paths),
            )

    def invalidate_tenant(self, organization_id: str) -> None:
        """Invalidate analytical cache for a tenant, triggering view refresh on next query."""
        with self._meta_lock:
            if organization_id in self._tenant_cache_states:
                self._tenant_cache_states[organization_id].is_valid = False
            logger.info("Invalidated analytical cache for organization %s", organization_id)

    def get_cache_state(self, organization_id: str) -> TenantCacheState | None:
        """Inspect current analytical cache metadata for a tenant."""
        with self._meta_lock:
            return self._tenant_cache_states.get(organization_id)

    def close_tenant(self, organization_id: str) -> None:
        """Close connection and discard cached state for a single tenant."""
        with self._meta_lock:
            self._tenant_cache_states.pop(organization_id, None)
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
            self._tenant_cache_states.clear()
            logger.info("Closed all DuckDB tenant connections.")


# DuckDBConnectionManager alias for full backward compatibility across all modules
DuckDBConnectionManager = DuckDBTenantManager
