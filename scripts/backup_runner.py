#!/usr/bin/env python3
"""Veltrix Operational Backup, Verification, and Disaster Recovery CLI.

Exposes operations for:
1. create: Coordinated point-in-time backup of SQLite and Parquet lakehouse.
2. verify: Independent verification of backup integrity and schema.
3. restore: Safe, isolated restoration into a specified recovery directory.

Usage examples:
    python scripts/backup_runner.py create --data-dir ./data --backup-dir ./backups
    python scripts/backup_runner.py verify --backup-path ./backups/backup_20261111_120000_abcd
    python scripts/backup_runner.py restore --backup-path ./backups/... --target-dir ./vault
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import asdict
from pathlib import Path

# Add daemon package to sys.path if running directly from repository root
REPO_ROOT = Path(__file__).resolve().parent.parent
DAEMON_SRC = REPO_ROOT / "packages" / "daemon" / "src"
if str(DAEMON_SRC) not in sys.path:
    sys.path.insert(0, str(DAEMON_SRC))

from veltrix_daemon.storage.backup import (  # noqa: E402
    BackupError,
    BackupManager,
    BackupRestoreError,
    BackupRestoreReport,
    BackupSnapshot,
    BackupVerificationReport,
)
from veltrix_daemon.storage.db import DatabaseManager  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("veltrix.backup_runner")


def handle_create(args: argparse.Namespace) -> int:
    """Execute consistent coordinated backup."""
    data_dir = Path(args.data_dir or os.getenv("VELTRIX_DATA_DIR", "data")).resolve()
    backup_dir = Path(args.backup_dir or os.getenv("VELTRIX_BACKUP_DIR", "backups")).resolve()
    sqlite_path = Path(
        args.sqlite_path or os.getenv("VELTRIX_SQLITE_PATH", str(data_dir / "veltrix.db"))
    ).resolve()

    if not sqlite_path.is_file():
        err_msg = f"SQLite database not found at {sqlite_path}. Initialize database first."
        if args.json:
            print(json.dumps({"success": False, "error": err_msg}))
        else:
            logger.error(err_msg)
        return 1

    db = DatabaseManager(sqlite_path)
    mgr = BackupManager(db=db, backup_dir=backup_dir, data_dir=data_dir)

    try:
        snapshot: BackupSnapshot = mgr.create_backup(quiesce_timeout=args.quiesce_timeout)
        result = {
            "success": True,
            "backup_id": snapshot.id,
            "timestamp": snapshot.timestamp,
            "backup_dir": str(snapshot.backup_dir_path),
            "manifest_path": str(snapshot.manifest_path),
            "db_snapshot_path": str(snapshot.db_snapshot_path),
            "db_sha256": snapshot.db_sha256,
            "total_files": snapshot.total_files,
            "total_bytes": snapshot.total_bytes,
            "quiesce_duration_ms": snapshot.quiesce_duration_ms,
        }
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            logger.info(
                "Backup created successfully: ID=%s, Files=%d, Bytes=%d, Dir=%s",
                snapshot.id,
                snapshot.total_files,
                snapshot.total_bytes,
                snapshot.backup_dir_path,
            )
        return 0
    except BackupError as exc:
        if args.json:
            print(json.dumps({"success": False, "error": str(exc)}))
        else:
            logger.error("Backup creation failed: %s", exc)
        return 1


def handle_verify(args: argparse.Namespace) -> int:
    """Execute independent backup verification."""
    backup_path = Path(args.backup_path).resolve()
    report: BackupVerificationReport = BackupManager.verify_backup(backup_path)

    if args.json:
        out = asdict(report)
        out["backup_path"] = str(report.backup_path)
        print(json.dumps(out, indent=2))
    else:
        if report.is_valid:
            logger.info(
                "Backup verification PASSED: ID=%s, Files=%d, Bytes=%d, SQLite=%s, ParquetValid=%d",
                report.backup_id,
                report.total_files_checked,
                report.total_bytes_checked,
                report.sqlite_integrity,
                report.parquet_files_valid,
            )
        else:
            logger.error(
                "Backup verification FAILED: ID=%s, Errors=%s",
                report.backup_id,
                report.errors,
            )

    return 0 if report.is_valid else 1


def handle_restore(args: argparse.Namespace) -> int:
    """Execute safe isolated backup restoration."""
    backup_path = Path(args.backup_path).resolve()
    target_dir = Path(args.target_dir).resolve()
    live_data_dir = (
        Path(args.live_data_dir or os.getenv("VELTRIX_DATA_DIR", "data")).resolve()
        if args.live_data_dir or os.getenv("VELTRIX_DATA_DIR")
        else None
    )

    try:
        report: BackupRestoreReport = BackupManager.restore_backup(
            backup_path=backup_path,
            target_data_dir=target_dir,
            live_data_dir=live_data_dir,
        )
        if args.json:
            out = asdict(report)
            out["source_backup_path"] = str(report.source_backup_path)
            out["target_data_dir"] = str(report.target_data_dir)
            print(json.dumps(out, indent=2))
        else:
            if report.success:
                logger.info(
                    "Restore PASSED: ID=%s, Target=%s, Files=%d, SQLite=%s, Parquet=%d",
                    report.backup_id,
                    report.target_data_dir,
                    report.restored_files_count,
                    report.sqlite_integrity,
                    report.parquet_files_verified,
                )
            else:
                logger.error("Restore completed with errors: %s", report.errors)
        return 0 if report.success else 1
    except BackupRestoreError as exc:
        if args.json:
            print(json.dumps({"success": False, "error": str(exc)}))
        else:
            logger.error("Restore failed: %s", exc)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Veltrix Operational Backup, Verification, and Disaster Recovery Runner"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. create command
    create_parser = subparsers.add_parser(
        "create", help="Create a coordinated Veltrix backup package"
    )
    create_parser.add_argument("--data-dir", type=str, help="Persistent data root directory")
    create_parser.add_argument(
        "--backup-dir", type=str, help="Destination directory for backup packages"
    )
    create_parser.add_argument(
        "--sqlite-path", type=str, help="Optional explicit path to SQLite veltrix.db"
    )
    create_parser.add_argument(
        "--quiesce-timeout",
        type=float,
        default=2.0,
        help="Coordinator barrier quiesce timeout in seconds (default: 2.0)",
    )
    create_parser.add_argument("--json", action="store_true", help="Output results in JSON format")

    # 2. verify command
    verify_parser = subparsers.add_parser(
        "verify", help="Independently verify an existing backup package"
    )
    verify_parser.add_argument(
        "--backup-path", type=str, required=True, help="Path to backup package directory"
    )
    verify_parser.add_argument("--json", action="store_true", help="Output results in JSON format")

    # 3. restore command
    restore_parser = subparsers.add_parser(
        "restore", help="Restore backup into an isolated target directory"
    )
    restore_parser.add_argument(
        "--backup-path", type=str, required=True, help="Path to backup package directory"
    )
    restore_parser.add_argument(
        "--target-dir", type=str, required=True, help="Isolated target directory for restored data"
    )
    restore_parser.add_argument(
        "--live-data-dir",
        type=str,
        help="Active live data directory to guard against accidental overwrites",
    )
    restore_parser.add_argument("--json", action="store_true", help="Output results in JSON format")

    args = parser.parse_args(argv)

    if args.command == "create":
        return handle_create(args)
    if args.command == "verify":
        return handle_verify(args)
    if args.command == "restore":
        return handle_restore(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
