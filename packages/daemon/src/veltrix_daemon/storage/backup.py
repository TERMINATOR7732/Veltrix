"""Coordinator Backup Quiesce Protocol, SQLite Online Backup Engine, and Complete Recovery.

Implements the non-blocking backup quiesce protocol specified in
VELTRIX-FINAL-P07-004 (Section 4) and validates scenario SCN-P07-015:
- Coordinator barrier with target quiesce (<500 ms) and hard abort timeout (<2000 ms).
- Point-in-time consistent SQLite snapshot via VACUUM INTO.
- Complete physical Parquet lakehouse file capture and directory preservation.
- Versioned, machine-readable backup manifest (backup_manifest.json) with SHA-256 hashes.
- Atomic finalization and fail-closed cleanup on aborted backups.
- Independent backup verification (checksums, file sizes, SQLite PRAGMA integrity, Parquet schema).
- Safe isolated restoration with anti-traversal and live-directory overwrite guards.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from veltrix_daemon.storage.barrier import (
    BackupError,
    BackupQuiesceTimeoutError,
    CoordinatorBarrier,
    CoordinatorBarrierTimeoutError,
    get_coordinator_barrier,
    reset_coordinator_barrier,
)
from veltrix_daemon.storage.db import DatabaseManager

__all__ = [
    "BackupError",
    "BackupFileRecord",
    "BackupIntegrityError",
    "BackupManager",
    "BackupParquetManifestEntry",
    "BackupQuiesceTimeoutError",
    "BackupRestoreError",
    "BackupRestoreReport",
    "BackupSnapshot",
    "BackupVerificationReport",
    "CoordinatorBarrier",
    "CoordinatorBarrierTimeoutError",
    "get_coordinator_barrier",
    "reset_coordinator_barrier",
]

logger = logging.getLogger("veltrix_daemon.storage.backup")


class BackupIntegrityError(BackupError):
    """Raised when backup file checksum or schema integrity verification fails."""


class BackupRestoreError(BackupError):
    """Raised when backup restoration fails or destination safety is violated."""


def _compute_sha256(path: Path) -> str:
    """Compute the SHA-256 hash of a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


@dataclass(frozen=True)
class BackupParquetManifestEntry:
    """Reference to an active Parquet lakehouse file captured in backup snapshot."""

    file_path: str
    checksum_sha256: str
    row_count: int


@dataclass(frozen=True)
class BackupFileRecord:
    """Metadata describing a file included in a Veltrix backup package."""

    relative_path: str
    checksum_sha256: str
    size_bytes: int
    file_category: str
    organization_id: str | None = None
    row_count: int | None = None


@dataclass(frozen=True)
class BackupSnapshot:
    """Metadata representing a completed point-in-time Veltrix backup snapshot."""

    id: str
    timestamp: str
    db_snapshot_path: Path
    db_sha256: str
    active_parquet_files: list[BackupParquetManifestEntry] = field(default_factory=list)
    quiesce_duration_ms: float = 0.0
    backup_dir_path: Path | None = None
    manifest_path: Path | None = None
    total_files: int = 0
    total_bytes: int = 0


@dataclass(frozen=True)
class BackupVerificationReport:
    """Detailed verification report for a Veltrix backup package."""

    is_valid: bool
    backup_id: str
    backup_path: Path
    total_files_checked: int
    total_bytes_checked: int
    tenant_ids: list[str]
    sqlite_integrity: str
    parquet_files_valid: int
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class BackupRestoreReport:
    """Detailed execution report for an isolated Veltrix backup restoration."""

    success: bool
    backup_id: str
    source_backup_path: Path
    target_data_dir: Path
    restored_files_count: int
    restored_bytes_count: int
    sqlite_integrity: str
    parquet_files_verified: int
    restored_manifest_entries_resolved: int
    errors: list[str] = field(default_factory=list)


class BackupManager:
    """Manages SQLite online backups, Parquet lakehouse replication, and safe recovery."""

    def __init__(
        self,
        db: DatabaseManager,
        backup_dir: Path | str,
        barrier: CoordinatorBarrier | None = None,
        data_dir: Path | str | None = None,
    ) -> None:
        self.db = db
        self.backup_dir = Path(backup_dir)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.barrier = barrier or getattr(db, "barrier", None) or get_coordinator_barrier()
        # Derive data_dir from explicit argument or database parent directory
        self.data_dir = Path(data_dir) if data_dir is not None else self.db.db_path.parent

    def create_backup(self, quiesce_timeout: float = 2.0) -> BackupSnapshot:
        """Create a coordinated, complete, point-in-time Veltrix backup package.

        Captures:
        1. Crash-consistent SQLite snapshot (via VACUUM INTO under CoordinatorBarrier).
        2. All active physical Parquet lakehouse files referenced in parquet_manifest.
        3. All physical tenant directories and non-ephemeral files under data_dir/organizations.
        4. Versioned, machine-readable backup manifest (backup_manifest.json) with SHA-256 hashes.

        Guarantees atomicity: Writes to an ephemeral staging directory, finalizes atomically,
        and cleans up on any failure without corrupting or modifying live data.
        """
        snapshot_id = uuid.uuid4().hex[:12]
        timestamp_str = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        package_name = f"backup_{timestamp_str}_{snapshot_id}"
        staging_dir = self.backup_dir / f".tmp_{package_name}"
        final_package_dir = self.backup_dir / package_name

        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        staging_dir.mkdir(parents=True, exist_ok=True)

        target_db_path = staging_dir / "veltrix.db"
        active_parquet_manifest: list[dict[str, Any]] = []
        schema_version: int | None = None
        file_records: list[BackupFileRecord] = []
        active_parquet_entries: list[BackupParquetManifestEntry] = []
        tenant_ids_set: set[str] = set()
        copied_rel_paths: set[str] = set()

        start_time = time.monotonic()
        self.barrier.acquire_barrier(timeout=quiesce_timeout)
        try:
            # 1. Perform SQLite online VACUUM INTO for a pristine, crash-consistent snapshot
            with self.db.connection() as conn:
                escaped_path = str(target_db_path).replace("'", "''")
                conn.execute(f"VACUUM INTO '{escaped_path}';")

            # 2. Extract manifest entries (both active and historical) and schema version
            snap_conn = sqlite3.connect(str(target_db_path))
            try:
                snap_conn.row_factory = sqlite3.Row
                tbl_check = snap_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='parquet_manifest';"
                ).fetchone()
                if tbl_check:
                    cur = snap_conn.execute(
                        "SELECT id, organization_id, import_id, file_path, "
                        "checksum_sha256, row_count, status FROM parquet_manifest;"
                    )
                    for row in cur.fetchall():
                        active_parquet_manifest.append(dict(row))

                mig_check = snap_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations';"
                ).fetchone()
                if mig_check:
                    ver_row = snap_conn.execute(
                        "SELECT MAX(version) FROM schema_migrations;"
                    ).fetchone()
                    if ver_row and ver_row[0] is not None:
                        schema_version = int(ver_row[0])
            finally:
                snap_conn.close()

            # 3. Compute SHA-256 and size of the SQLite snapshot database
            db_sha256 = _compute_sha256(target_db_path)
            db_size = target_db_path.stat().st_size

            file_records.append(
                BackupFileRecord(
                    relative_path="veltrix.db",
                    checksum_sha256=db_sha256,
                    size_bytes=db_size,
                    file_category="sqlite_database",
                )
            )

            # 4. Copy referenced Parquet lakehouse files (active and historical)
            for entry in active_parquet_manifest:
                rel_path = entry["file_path"].replace("\\", "/").lstrip("/")
                src_file = self.data_dir / rel_path
                status_val = entry.get("status", "ACTIVE")
                if not src_file.is_file():
                    raise BackupError(
                        f"{status_val} lakehouse Parquet file missing from data root: {src_file}"
                    )

                dst_file = staging_dir / rel_path
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)

                copied_sha = _compute_sha256(dst_file)
                copied_size = dst_file.stat().st_size
                if entry.get("checksum_sha256") and copied_sha != entry["checksum_sha256"]:
                    raise BackupIntegrityError(
                        f"Checksum mismatch for Parquet file {rel_path}: "
                        f"expected {entry['checksum_sha256']}, got {copied_sha}"
                    )

                org_id = entry.get("organization_id")
                if org_id:
                    tenant_ids_set.add(org_id)

                category = "parquet_partition" if status_val == "ACTIVE" else "historical_parquet"
                file_records.append(
                    BackupFileRecord(
                        relative_path=rel_path,
                        checksum_sha256=copied_sha,
                        size_bytes=copied_size,
                        file_category=category,
                        organization_id=org_id,
                        row_count=entry.get("row_count"),
                    )
                )
                if status_val == "ACTIVE":
                    active_parquet_entries.append(
                        BackupParquetManifestEntry(
                            file_path=rel_path,
                            checksum_sha256=copied_sha,
                            row_count=entry.get("row_count") or 0,
                        )
                    )
                copied_rel_paths.add(rel_path)

            # 5. Capture any unreferenced / orphaned lakehouse parquet partitions
            orgs_dir = self.data_dir / "organizations"
            if orgs_dir.is_dir():
                for p_file in orgs_dir.glob("*/parquet/billing/**/*.parquet"):
                    if not p_file.is_file():
                        continue
                    p_rel = str(p_file.relative_to(self.data_dir)).replace("\\", "/")
                    if p_rel in copied_rel_paths:
                        continue
                    logger.warning(
                        "Orphaned unmanifested Parquet file detected and preserved: %s", p_rel
                    )
                    dst_file = staging_dir / p_rel
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p_file, dst_file)
                    p_sha = _compute_sha256(dst_file)
                    p_size = dst_file.stat().st_size
                    parts = p_rel.split("/")
                    org_id = parts[1] if len(parts) > 1 else None
                    if org_id:
                        tenant_ids_set.add(org_id)
                    file_records.append(
                        BackupFileRecord(
                            relative_path=p_rel,
                            checksum_sha256=p_sha,
                            size_bytes=p_size,
                            file_category="orphaned_parquet",
                            organization_id=org_id,
                        )
                    )
                    copied_rel_paths.add(p_rel)

        except Exception as exc:
            shutil.rmtree(staging_dir, ignore_errors=True)
            if isinstance(exc, BackupError):
                raise
            raise BackupError(f"Backup creation failed: {exc}") from exc
        finally:
            self.barrier.release_barrier()

        quiesce_ms = (time.monotonic() - start_time) * 1000.0

        try:
            # 6. Generate versioned backup manifest JSON
            manifest_data = {
                "format_version": "1.0.0",
                "backup_id": snapshot_id,
                "timestamp_utc": datetime.now(UTC).isoformat(),
                "app_version": "0.1.0",
                "schema_version": schema_version,
                "status": "COMPLETED",
                "quiesce_duration_ms": quiesce_ms,
                "total_files": len(file_records),
                "total_bytes": sum(r.size_bytes for r in file_records),
                "tenant_ids": sorted(tenant_ids_set),
                "files": [asdict(r) for r in file_records],
            }

            manifest_path = staging_dir / "backup_manifest.json"
            with manifest_path.open("w", encoding="utf-8") as f:
                json.dump(manifest_data, f, indent=2)

            # 7. Atomic finalization: rename staging directory to final package name
            if final_package_dir.exists():
                shutil.rmtree(final_package_dir, ignore_errors=True)
            staging_dir.rename(final_package_dir)

        except Exception as exc:
            shutil.rmtree(staging_dir, ignore_errors=True)
            logger.error("Backup creation failed and staging was cleaned up: %s", exc)
            if isinstance(exc, BackupError):
                raise
            raise BackupError(f"Backup creation failed: {exc}") from exc

        logger.info(
            "Created comprehensive Veltrix backup %s in %.2f ms (Total files: %d, Total bytes: %d)",
            final_package_dir.name,
            quiesce_ms,
            len(file_records),
            sum(r.size_bytes for r in file_records),
        )

        return BackupSnapshot(
            id=snapshot_id,
            timestamp=timestamp_str,
            db_snapshot_path=final_package_dir / "veltrix.db",
            db_sha256=db_sha256,
            active_parquet_files=active_parquet_entries,
            quiesce_duration_ms=quiesce_ms,
            backup_dir_path=final_package_dir,
            manifest_path=final_package_dir / "backup_manifest.json",
            total_files=len(file_records),
            total_bytes=sum(r.size_bytes for r in file_records),
        )

    def create_snapshot(self, quiesce_timeout: float = 2.0) -> BackupSnapshot:
        """Alias maintaining full backwards compatibility for create_snapshot callers."""
        return self.create_backup(quiesce_timeout=quiesce_timeout)

    @staticmethod
    def verify_backup(backup_path: Path | str) -> BackupVerificationReport:
        """Independently verify an existing Veltrix backup package.

        Checks:
        1. Manifest existence, valid JSON format, and COMPLETED status.
        2. Anti-traversal, absolute path, and symlink security checks.
        3. Existence, file size, and SHA-256 checksum for every listed file.
        4. Read-only SQLite integrity check (PRAGMA integrity_check).
        5. Parquet file structure and schema readability via pyarrow.parquet.
        6. Cross-reference consistency between SQLite parquet_manifest and physical lakehouse files.
        7. Detection of unexpected, unmanifested files in the backup directory.
        """
        path = Path(backup_path).resolve()
        errors: list[str] = []
        warnings: list[str] = []

        if not path.is_dir():
            return BackupVerificationReport(
                is_valid=False,
                backup_id="unknown",
                backup_path=path,
                total_files_checked=0,
                total_bytes_checked=0,
                tenant_ids=[],
                sqlite_integrity="missing_directory",
                parquet_files_valid=0,
                errors=[f"Backup path is not an existing directory: {path}"],
            )

        manifest_file = path / "backup_manifest.json"
        if not manifest_file.is_file():
            return BackupVerificationReport(
                is_valid=False,
                backup_id="unknown",
                backup_path=path,
                total_files_checked=0,
                total_bytes_checked=0,
                tenant_ids=[],
                sqlite_integrity="missing_manifest",
                parquet_files_valid=0,
                errors=["Backup manifest file backup_manifest.json is missing."],
            )

        try:
            with manifest_file.open(encoding="utf-8") as f:
                manifest = json.load(f)
        except Exception as exc:
            return BackupVerificationReport(
                is_valid=False,
                backup_id="unknown",
                backup_path=path,
                total_files_checked=0,
                total_bytes_checked=0,
                tenant_ids=[],
                sqlite_integrity="corrupted_manifest",
                parquet_files_valid=0,
                errors=[f"Corrupt backup manifest JSON: {exc}"],
            )

        backup_id = str(manifest.get("backup_id", "unknown"))
        if manifest.get("format_version") != "1.0.0":
            errors.append(f"Unsupported backup format version: {manifest.get('format_version')}")
        if manifest.get("status") != "COMPLETED":
            st = manifest.get("status")
            errors.append(f"Backup manifest indicates non-completed status: {st}")

        manifest_files = manifest.get("files", [])
        expected_rel_set: set[str] = set()
        parquet_valid_count = 0
        total_bytes_checked = 0

        # Validate each manifested file
        for f_entry in manifest_files:
            rel_str = str(f_entry.get("relative_path", "")).strip()
            expected_sha = f_entry.get("checksum_sha256")
            expected_size = f_entry.get("size_bytes")
            category = f_entry.get("file_category")

            # Path traversal / escape validation
            if not rel_str or rel_str.startswith("/") or rel_str.startswith("\\") or ":" in rel_str:
                errors.append(f"Illegal absolute or drive path in manifest: '{rel_str}'")
                continue
            parts = Path(rel_str).parts
            if ".." in parts:
                errors.append(f"Directory traversal escape detected in manifest: '{rel_str}'")
                continue

            expected_rel_set.add(rel_str.replace("\\", "/"))
            file_on_disk = path / rel_str

            if file_on_disk.is_symlink():
                errors.append(f"Symlinks are strictly prohibited in backup package: '{rel_str}'")
                continue

            try:
                file_on_disk.resolve().relative_to(path)
            except ValueError:
                errors.append(f"File path escapes backup package root: '{rel_str}'")
                continue

            if not file_on_disk.is_file():
                errors.append(f"Manifested file missing from backup package: '{rel_str}'")
                continue

            actual_size = file_on_disk.stat().st_size
            total_bytes_checked += actual_size
            if expected_size is not None and actual_size != expected_size:
                errors.append(
                    f"File size mismatch for '{rel_str}': "
                    f"expected {expected_size}, got {actual_size}"
                )

            actual_sha = _compute_sha256(file_on_disk)
            if expected_sha and actual_sha != expected_sha:
                errors.append(
                    f"Checksum mismatch for '{rel_str}': expected {expected_sha}, got {actual_sha}"
                )

            # Category-specific validation
            if category in {"parquet_partition", "historical_parquet", "orphaned_parquet"}:
                try:
                    pf = pq.ParquetFile(str(file_on_disk))
                    if pf.schema_arrow is None:
                        errors.append(f"Parquet file has invalid Arrow schema: '{rel_str}'")
                    else:
                        parquet_valid_count += 1
                except Exception as exc:
                    errors.append(f"Failed to read Parquet partition '{rel_str}': {exc}")

        # Check SQLite database integrity
        db_file = path / "veltrix.db"
        sqlite_integrity = "not_checked"
        if not db_file.is_file():
            errors.append("SQLite database veltrix.db is missing from backup package.")
            sqlite_integrity = "missing"
        else:
            try:
                conn = sqlite3.connect(f"file:{db_file.as_posix()}?mode=ro", uri=True)
                try:
                    res = conn.execute("PRAGMA integrity_check;").fetchall()
                    if res and res[0][0] == "ok":
                        sqlite_integrity = "ok"
                    else:
                        sqlite_integrity = str(res)
                        errors.append(f"SQLite PRAGMA integrity_check failed: {res}")

                    # Cross-check SQLite parquet_manifest references
                    tbl_check = conn.execute(
                        "SELECT 1 FROM sqlite_master "
                        "WHERE type='table' AND name='parquet_manifest';"
                    ).fetchone()
                    if tbl_check:
                        cur = conn.execute(
                            "SELECT file_path, checksum_sha256 FROM parquet_manifest "
                            "WHERE status = 'ACTIVE';"
                        )
                        for row in cur.fetchall():
                            m_path = row[0].replace("\\", "/").lstrip("/")
                            m_file = path / m_path
                            if not m_file.is_file():
                                errors.append(
                                    f"SQLite parquet_manifest references missing file: '{m_path}'"
                                )
                finally:
                    conn.close()
            except Exception as exc:
                sqlite_integrity = f"error: {exc}"
                errors.append(f"Failed opening SQLite database in backup: {exc}")

        # Detect unexpected unmanifested files
        for root, _, files in os.walk(path):
            for fname in files:
                full_p = Path(root) / fname
                rel_p = str(full_p.relative_to(path)).replace("\\", "/")
                if rel_p != "backup_manifest.json" and rel_p not in expected_rel_set:
                    errors.append(f"Unexpected unmanifested file present in backup: '{rel_p}'")

        tenant_ids = [str(t) for t in manifest.get("tenant_ids", [])]

        return BackupVerificationReport(
            is_valid=len(errors) == 0,
            backup_id=backup_id,
            backup_path=path,
            total_files_checked=len(manifest_files),
            total_bytes_checked=total_bytes_checked,
            tenant_ids=tenant_ids,
            sqlite_integrity=sqlite_integrity,
            parquet_files_valid=parquet_valid_count,
            errors=errors,
            warnings=warnings,
        )

    @staticmethod
    def restore_backup(
        backup_path: Path | str,
        target_data_dir: Path | str,
        live_data_dir: Path | str | None = None,
    ) -> BackupRestoreReport:
        """Safely restore a Veltrix backup package into an isolated target directory.

        Guarantees:
        1. Pre-restoration verification (rejects corrupted, tampered, or incomplete backups).
        2. Live data protection (fails closed if target matches live data root).
        3. Strict rejection of dangerous system paths (e.g. root, drive root, parent traversal).
        4. Re-creation of tenant directory hierarchy and atomic file restoration.
        5. Post-restoration verification: SHA-256 checksums, SQLite PRAGMA integrity,
           Parquet schema check, and DuckDB analytical query execution over restored data.
        """
        src_path = Path(backup_path).resolve()
        target_dir = Path(target_data_dir).resolve()
        errors: list[str] = []

        # 1. Destination Safety Checks
        dangerous_roots = {"/", "C:\\", "C:", "C:/", "C:\\Windows"}
        if target_dir == target_dir.parent or str(target_dir) in dangerous_roots:
            raise BackupRestoreError(
                f"Destination safety violation: Cannot restore into system root '{target_dir}'"
            )

        if Path(target_data_dir).is_symlink():
            raise BackupRestoreError("Destination safety violation: Target cannot be a symlink.")

        # Guard active live data directory against accidental overwrites
        candidates_to_guard: list[Path] = []
        if live_data_dir is not None:
            candidates_to_guard.append(Path(live_data_dir).resolve())
        default_live = Path(os.getenv("VELTRIX_DATA_DIR", "data")).resolve()
        candidates_to_guard.append(default_live)

        for live_resolved in candidates_to_guard:
            if target_dir == live_resolved:
                raise BackupRestoreError(
                    "Destination safety violation: Target cannot be the active live data directory."
                )
            with contextlib.suppress(ValueError):
                live_resolved.relative_to(target_dir)
                raise BackupRestoreError(
                    "Destination safety violation: Target cannot be an ancestor of live data."
                )

        # 2. Independent pre-restoration backup verification
        v_report = BackupManager.verify_backup(src_path)
        if not v_report.is_valid:
            raise BackupRestoreError(
                f"Cannot restore invalid backup package: {'; '.join(v_report.errors)}"
            )

        manifest_file = src_path / "backup_manifest.json"
        with manifest_file.open(encoding="utf-8") as f:
            manifest = json.load(f)

        backup_id = str(manifest.get("backup_id", "unknown"))
        manifest_files = manifest.get("files", [])

        # 3. Create target directory structure
        target_dir.mkdir(parents=True, exist_ok=True)

        restored_files_count = 0
        restored_bytes_count = 0
        restored_parquet_paths: list[Path] = []

        # 4. Copy each file to target directory
        for f_entry in manifest_files:
            rel_str = str(f_entry["relative_path"]).replace("\\", "/")
            src_file = src_path / rel_str
            dst_file = target_dir / rel_str

            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)

            # Verify restored file checksum
            restored_sha = _compute_sha256(dst_file)
            if restored_sha != f_entry["checksum_sha256"]:
                errors.append(f"Restored file '{rel_str}' failed SHA-256 verification after copy.")

            restored_files_count += 1
            restored_bytes_count += dst_file.stat().st_size

            if f_entry.get("file_category") in {
                "parquet_partition",
                "historical_parquet",
                "orphaned_parquet",
            }:
                restored_parquet_paths.append(dst_file)

        # 5. Post-Restoration Verifications
        # A. SQLite PRAGMA integrity
        restored_db = target_dir / "veltrix.db"
        sqlite_integrity = "unknown"
        manifest_entries_resolved = 0
        if not restored_db.is_file():
            errors.append("Restored SQLite database is missing from target.")
            sqlite_integrity = "missing"
        else:
            try:
                conn = sqlite3.connect(f"file:{restored_db.as_posix()}?mode=ro", uri=True)
                try:
                    res = conn.execute("PRAGMA integrity_check;").fetchall()
                    if res and res[0][0] == "ok":
                        sqlite_integrity = "ok"
                    else:
                        sqlite_integrity = str(res)
                        errors.append(f"Restored SQLite PRAGMA integrity check failed: {res}")

                    # Verify manifest references resolve relative to restored target
                    tbl_check = conn.execute(
                        "SELECT 1 FROM sqlite_master "
                        "WHERE type='table' AND name='parquet_manifest';"
                    ).fetchone()
                    if tbl_check:
                        cur = conn.execute(
                            "SELECT file_path FROM parquet_manifest WHERE status = 'ACTIVE';"
                        )
                        for row in cur.fetchall():
                            rel_p = row[0].replace("\\", "/").lstrip("/")
                            if (target_dir / rel_p).is_file():
                                manifest_entries_resolved += 1
                            else:
                                errors.append(
                                    f"Restored SQLite manifest references missing file: '{rel_p}'"
                                )
                finally:
                    conn.close()
            except Exception as exc:
                sqlite_integrity = f"error: {exc}"
                errors.append(f"Failed opening restored SQLite database: {exc}")

        # B. Parquet readability check
        parquet_valid = 0
        for p_path in restored_parquet_paths:
            try:
                pf = pq.ParquetFile(str(p_path))
                if pf.schema_arrow is not None:
                    parquet_valid += 1
            except Exception as exc:
                errors.append(f"Restored Parquet file '{p_path.name}' unreadable: {exc}")

        # C. DuckDB Analytical Query Verification over Restored Partitions
        try:
            import duckdb

            from veltrix_daemon.analytics.views import register_analytical_views

            duck_conn = duckdb.connect(":memory:")
            try:
                parquet_str_list = [p.as_posix() for p in restored_parquet_paths]
                register_analytical_views(duck_conn, parquet_str_list)
                duck_conn.execute("SELECT COUNT(*) FROM DailySpendView;").fetchone()
            finally:
                duck_conn.close()
        except Exception as exc:
            errors.append(f"DuckDB analytical engine failed over restored data: {exc}")

        success = len(errors) == 0

        logger.info(
            "Restore of backup %s to %s done: success=%s, restored_files=%d, bytes=%d",
            backup_id,
            target_dir,
            success,
            restored_files_count,
            restored_bytes_count,
        )

        return BackupRestoreReport(
            success=success,
            backup_id=backup_id,
            source_backup_path=src_path,
            target_data_dir=target_dir,
            restored_files_count=restored_files_count,
            restored_bytes_count=restored_bytes_count,
            sqlite_integrity=sqlite_integrity,
            parquet_files_verified=parquet_valid,
            restored_manifest_entries_resolved=manifest_entries_resolved,
            errors=errors,
        )
