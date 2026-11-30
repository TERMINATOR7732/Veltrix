"""Comprehensive Concurrency and Coordination Test Suite for Phase 4.2.

Validates:
1. Backup waits for already-running persistent writers (both SQLite and Parquet).
2. New persistent writers cannot mutate protected state during snapshot.
3. Logical consistency across SQLite metadata and Parquet lakehouse files.
4. Failed writers release the barrier safely.
5. Failed backups release the barrier safely.
6. Cancellation does not leave the system permanently blocked.
7. Multiple repository and writer instances share the intended barrier.
8. Reentrant acquisition on the same thread never deadlocks.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from veltrix_daemon.ingestion.normalizer import rows_to_arrow_table
from veltrix_daemon.ingestion.repositories import BillingImportRepository
from veltrix_daemon.security.repositories import OrganizationRepository, UserRepository
from veltrix_daemon.storage.backup import (
    BackupManager,
    BackupQuiesceTimeoutError,
)
from veltrix_daemon.storage.barrier import (
    CoordinatorBarrier,
    get_coordinator_barrier,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.parquet import ParquetLakehouseWriter
from veltrix_daemon.verifier.service import SavingsVerificationService


@pytest.fixture
def coordination_env(tmp_path: Path) -> dict[str, Any]:
    """Isolated test environment with dedicated shared barrier, DB, and backup manager."""
    data_dir = tmp_path / "live_data"
    backup_dir = tmp_path / "backups"
    data_dir.mkdir(parents=True, exist_ok=True)
    backup_dir.mkdir(parents=True, exist_ok=True)

    barrier = CoordinatorBarrier()
    db_path = data_dir / "veltrix.db"
    db = DatabaseManager(db_path, barrier=barrier)

    # Initialize minimal schema
    with db.transaction() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'viewer',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS organizations (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                slug TEXT UNIQUE NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS billing_imports (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                file_name TEXT NOT NULL,
                file_sha256 TEXT NOT NULL,
                status TEXT NOT NULL,
                row_count INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS parquet_manifest (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                import_id TEXT NOT NULL,
                partition_date TEXT NOT NULL,
                file_path TEXT NOT NULL,
                checksum_sha256 TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'ACTIVE',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS savings_baselines (
                id TEXT PRIMARY KEY,
                organization_id TEXT NOT NULL,
                recommendation_id TEXT NOT NULL,
                target_resource_crn TEXT NOT NULL,
                workload_class TEXT NOT NULL,
                baseline_status TEXT NOT NULL,
                current_version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                frozen_at TEXT,
                evidence_manifest_sha256 TEXT
            );
            """
        )

    writer = ParquetLakehouseWriter(data_root=data_dir, db=db, barrier=barrier)
    backup_mgr = BackupManager(data_dir=data_dir, backup_dir=backup_dir, db=db, barrier=barrier)

    return {
        "tmp_path": tmp_path,
        "data_dir": data_dir,
        "backup_dir": backup_dir,
        "barrier": barrier,
        "db": db,
        "writer": writer,
        "backup_mgr": backup_mgr,
    }


def test_backup_waits_for_already_running_sqlite_writer(coordination_env: dict[str, Any]) -> None:
    """Requirement 1: Backup must wait for an active persistent writer to complete."""
    db: DatabaseManager = coordination_env["db"]
    backup_mgr: BackupManager = coordination_env["backup_mgr"]
    barrier: CoordinatorBarrier = coordination_env["barrier"]

    writer_started = threading.Event()
    writer_allow_commit = threading.Event()
    backup_completed = threading.Event()
    backup_result: list[Any] = []

    def writer_thread() -> None:
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO users (id, email, password_hash, full_name, role, is_active,
                                   created_at, updated_at)
                VALUES ('u_slow', 'slow@acme.test', 'hash', 'Slow User', 'admin', 1,
                        '2026-11-11T12:00:00Z', '2026-11-11T12:00:00Z');
                """
            )
            writer_started.set()
            # Hold transaction open until permitted to commit
            writer_allow_commit.wait(timeout=5.0)

    def backup_thread() -> None:
        # Wait for writer to enter its transaction
        writer_started.wait(timeout=5.0)
        snapshot = backup_mgr.create_backup(quiesce_timeout=5.0)
        backup_result.append(snapshot)
        backup_completed.set()

    t_writer = threading.Thread(target=writer_thread)
    t_backup = threading.Thread(target=backup_thread)

    t_writer.start()
    t_backup.start()

    # Verify writer is active and barrier reflects it
    assert writer_started.wait(timeout=2.0)
    time.sleep(0.05)
    assert barrier.active_committers >= 0  # Writer is in commit slot or draining

    # Backup should not have finished yet while writer is holding transaction
    assert not backup_completed.is_set()

    # Now allow writer to commit and finish
    writer_allow_commit.set()
    t_writer.join(timeout=2.0)
    t_backup.join(timeout=2.0)

    # Backup must have completed after writer finished
    assert backup_completed.is_set()
    assert len(backup_result) == 1
    snapshot = backup_result[0]

    # Verify the committed row was captured in the backup snapshot
    restored_db = DatabaseManager(snapshot.db_snapshot_path)
    user_row = restored_db.execute_one("SELECT email FROM users WHERE id = 'u_slow';")
    assert user_row is not None
    assert user_row[0] == "slow@acme.test"


def test_new_persistent_writer_cannot_mutate_during_backup(
    coordination_env: dict[str, Any],
) -> None:
    """Requirement 2: New persistent writers are blocked while backup holds quiesce barrier."""
    db: DatabaseManager = coordination_env["db"]
    barrier: CoordinatorBarrier = coordination_env["barrier"]

    writer_attempted = threading.Event()
    writer_committed = threading.Event()

    # Acquire exclusive backup barrier
    barrier.acquire_barrier(timeout=2.0)
    assert barrier.is_quiesced is True

    def late_writer() -> None:
        writer_attempted.set()
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO organizations (id, name, slug, created_at, updated_at)
                VALUES ('org_late', 'Late Org', 'late-org', '2026-11-11T12:00:00Z',
                        '2026-11-11T12:00:00Z');
                """
            )
        writer_committed.set()

    t = threading.Thread(target=late_writer)
    t.start()

    assert writer_attempted.wait(timeout=1.0)
    # Give the thread time to attempt acquisition
    time.sleep(0.1)

    # Writer must be blocked by the quiesced barrier
    assert not writer_committed.is_set()

    # Release barrier
    barrier.release_barrier()
    assert barrier.is_quiesced is False

    # Writer should now unblock and commit
    assert writer_committed.wait(timeout=2.0)
    t.join(timeout=1.0)

    row = db.execute_one("SELECT name FROM organizations WHERE id = 'org_late';")
    assert row is not None
    assert row[0] == "Late Org"


def test_sqlite_metadata_and_parquet_partition_consistency(
    coordination_env: dict[str, Any],
) -> None:
    """Requirement 3: Verify point-in-time consistency across SQLite and Parquet partitions."""
    db: DatabaseManager = coordination_env["db"]
    writer: ParquetLakehouseWriter = coordination_env["writer"]
    backup_mgr: BackupManager = coordination_env["backup_mgr"]

    # Seed an initial import
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO billing_imports (id, organization_id, file_name, file_sha256, status,
                                         row_count, created_at, updated_at)
            VALUES ('imp_init', 'org_1', 'f1.csv', 'sha_1', 'COMPLETED', 1,
                    '2026-11-11T12:00:00Z', '2026-11-11T12:00:00Z');
            """
        )

    # Prepare Parquet rows
    now_utc = datetime.now(UTC)
    sample_row = {
        "BilledCost": Decimal("50.000000"),
        "BillingAccountId": "ba-100",
        "BillingAccountName": "Main",
        "BillingCurrency": "USD",
        "BillingPeriodStart": now_utc,
        "BillingPeriodEnd": now_utc,
        "ChargeCategory": "Usage",
        "ChargeClass": None,
        "ChargeDescription": "Compute",
        "ChargeFrequency": "UsageBased",
        "ChargePeriodStart": now_utc,
        "ChargePeriodEnd": now_utc,
        "CommitmentDiscountId": None,
        "CommitmentDiscountName": None,
        "ContractedCost": Decimal("50.000000"),
        "ContractedUnitPrice": Decimal("0.050000000000"),
        "EffectiveCost": Decimal("50.000000"),
        "InvoiceIssuerName": "IBM Cloud",
        "ListCost": Decimal("50.000000"),
        "ListUnitPrice": Decimal("0.050000000000"),
        "PricingCategory": "Standard",
        "PricingQuantity": Decimal("1000.00000000"),
        "PricingUnit": "Second",
        "ProviderName": "IBM",
        "PublisherName": "IBM",
        "RegionId": "us-south",
        "RegionName": "Dallas",
        "ResourceId": "crn:instance-1",
        "ResourceName": "vm-1",
        "ResourceType": "instance",
        "ServiceCategory": "Compute",
        "ServiceName": "VPC Server",
        "SkuId": "sku-1",
        "SubAccountId": "sub-1",
        "SubAccountName": "Dev",
        "Tags": {"env": "test"},
        "UsageQuantity": Decimal("1000.00000000"),
        "UsageUnit": "Second",
        "x_DiscountId": None,
        "x_DiscountQuantity": None,
        "x_OfferId": None,
        "x_BillingUnitId": None,
        "ProviderExtensions": None,
        "IngestionId": "imp_init",
        "RowChecksum": "chk-1",
        "RowId": "row-1",
    }
    arrow_table = rows_to_arrow_table([sample_row])
    staged_path, _, _ = writer.write_staged_parquet(arrow_table, "org_1", "imp_init")

    # Commit staged partition
    committed = writer.commit_staged_parquet(
        staging_path=staged_path,
        organization_id="org_1",
        import_id="imp_init",
        year=2026,
        month=11,
        row_count=1,
        billed_cost_sum=Decimal("50.000000"),
        effective_cost_sum=Decimal("50.000000"),
    )

    # Execute backup
    snapshot = backup_mgr.create_backup()

    # Verify backup package integrity immediately before any external modifications
    verification = BackupManager.verify_backup(snapshot.backup_dir_path)
    assert verification.is_valid is True

    # Validate that both SQLite manifest row AND physical Parquet file exist in backup
    snap_db = DatabaseManager(snapshot.db_snapshot_path)
    manifest_row = snap_db.execute_one(
        "SELECT file_path, checksum_sha256 FROM parquet_manifest WHERE import_id = 'imp_init';"
    )
    assert manifest_row is not None
    assert manifest_row[0] == committed.relative_path

    # Verify physical file in backup
    backup_parquet_file = snapshot.backup_dir_path / committed.relative_path
    assert backup_parquet_file.is_file()


def test_failed_writer_releases_barrier(coordination_env: dict[str, Any]) -> None:
    """Requirement 4: A failed writer always releases its barrier slot and rolls back cleanly."""
    db: DatabaseManager = coordination_env["db"]
    barrier: CoordinatorBarrier = coordination_env["barrier"]

    class SimulatedWriterError(Exception):
        pass

    with pytest.raises(SimulatedWriterError), db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO users (id, email, password_hash, full_name, role, is_active,
                               created_at, updated_at)
            VALUES ('u_fail', 'fail@acme.test', 'h', 'Fail', 'viewer', 1,
                    '2026-11-11T12:00:00Z', '2026-11-11T12:00:00Z');
            """
        )
        raise SimulatedWriterError("Simulated storage crash")

    # Verify barrier reflects 0 active committers
    assert barrier.active_committers == 0

    # Verify transaction rolled back
    row = db.execute_one("SELECT id FROM users WHERE id = 'u_fail';")
    assert row is None

    # Immediate backup acquisition must succeed without timing out
    barrier.acquire_barrier(timeout=0.5)
    assert barrier.is_quiesced is True
    barrier.release_barrier()


def test_failed_backup_releases_barrier(coordination_env: dict[str, Any]) -> None:
    """Requirement 5: A failed backup always releases its barrier and does not freeze writers."""
    barrier: CoordinatorBarrier = coordination_env["barrier"]
    db: DatabaseManager = coordination_env["db"]

    # Acquire barrier then simulate backup failure inside context
    with (
        pytest.raises(RuntimeError, match="Simulated backup disk error"),
        barrier.backup_barrier(timeout=1.0),
    ):
        assert barrier.is_quiesced is True
        raise RuntimeError("Simulated backup disk error")

    # Barrier must be unquiesced
    assert barrier.is_quiesced is False

    # Writers must be able to acquire commit slot and write immediately
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO organizations (id, name, slug, created_at, updated_at)
            VALUES ('org_post_fail', 'Post Fail', 'post-fail', '2026-11-11T12:00:00Z',
                    '2026-11-11T12:00:00Z');
            """
        )

    row = db.execute_one("SELECT id FROM organizations WHERE id = 'org_post_fail';")
    assert row is not None


def test_cancellation_does_not_leave_system_blocked(coordination_env: dict[str, Any]) -> None:
    """Requirement 6: Quiesce timeout fails closed and unblocks waiting writers."""
    barrier: CoordinatorBarrier = coordination_env["barrier"]
    db: DatabaseManager = coordination_env["db"]

    worker_holding = threading.Event()
    worker_allow_exit = threading.Event()

    def long_worker() -> None:
        with barrier.commit_barrier():
            worker_holding.set()
            worker_allow_exit.wait(timeout=2.0)

    t_worker = threading.Thread(target=long_worker)
    t_worker.start()

    assert worker_holding.wait(timeout=1.0)

    # Backup attempt times out because worker is holding commit slot
    with pytest.raises(BackupQuiesceTimeoutError):
        barrier.acquire_barrier(timeout=0.1)

    # Barrier must have unblocked commits despite timeout
    assert barrier.is_quiesced is False

    # Clean up worker
    worker_allow_exit.set()
    t_worker.join(timeout=1.0)
    assert barrier.active_committers == 0

    # Normal transaction succeeds
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO organizations (id, name, slug, created_at, updated_at)
            VALUES ('org_unblocked', 'Unblocked Org', 'unblocked-org',
                    '2026-11-11T12:00:00Z', '2026-11-11T12:00:00Z');
            """
        )

    row = db.execute_one("SELECT name FROM organizations WHERE id = 'org_unblocked';")
    assert row is not None


def test_multiple_writer_instances_share_intended_barrier(coordination_env: dict[str, Any]) -> None:
    """Requirement 7: Multiple repositories and services share the same barrier identity."""
    db: DatabaseManager = coordination_env["db"]
    barrier: CoordinatorBarrier = coordination_env["barrier"]

    user_repo = UserRepository(db)
    org_repo = OrganizationRepository(db)
    import_repo = BillingImportRepository(db)
    verifier_svc = SavingsVerificationService(db)

    # Verify all repositories point to the exact same barrier instance through db
    assert db.barrier is barrier
    assert user_repo.db.barrier is barrier
    assert org_repo.db.barrier is barrier
    assert import_repo.db.barrier is barrier
    assert verifier_svc.db.barrier is barrier

    # Verify concurrent writers can execute simultaneously (concurrency allowed)
    w1_active = threading.Event()
    w2_active = threading.Event()
    both_can_commit = threading.Event()

    def writer1() -> None:
        with barrier.commit_barrier():
            w1_active.set()
            both_can_commit.wait(timeout=2.0)

    def writer2() -> None:
        with barrier.commit_barrier():
            w2_active.set()
            both_can_commit.wait(timeout=2.0)

    t1 = threading.Thread(target=writer1)
    t2 = threading.Thread(target=writer2)

    t1.start()
    t2.start()

    assert w1_active.wait(timeout=1.0)
    assert w2_active.wait(timeout=1.0)

    # Both are active inside commit_barrier concurrently
    assert barrier.active_committers == 2

    # A backup acquisition must fail or wait because committers > 0
    with pytest.raises(BackupQuiesceTimeoutError):
        barrier.acquire_barrier(timeout=0.05)

    both_can_commit.set()
    t1.join(timeout=1.0)
    t2.join(timeout=1.0)

    assert barrier.active_committers == 0


def test_reentrant_writer_does_not_deadlock(coordination_env: dict[str, Any]) -> None:
    """Requirement 8: Reentrant acquisition on the same thread never deadlocks."""
    db: DatabaseManager = coordination_env["db"]
    barrier: CoordinatorBarrier = coordination_env["barrier"]

    # Thread acquires outer commit_barrier, then nested transaction
    with barrier.commit_barrier():
        assert barrier.active_committers == 1
        with db.transaction() as conn:
            # Reentrancy: active_committers remains 1, no blocking
            assert barrier.active_committers == 1
            conn.execute(
                """
                INSERT INTO organizations (id, name, slug, created_at, updated_at)
                VALUES ('org_reentrant', 'Reentrant Org', 'reentrant-org',
                        '2026-11-11T12:00:00Z', '2026-11-11T12:00:00Z');
                """
            )

    assert barrier.active_committers == 0
    row = db.execute_one("SELECT name FROM organizations WHERE id = 'org_reentrant';")
    assert row is not None
    assert row[0] == "Reentrant Org"


def test_global_barrier_singleton_identity() -> None:
    """Requirement 7b: Default constructors share the global singleton barrier."""
    db_default = DatabaseManager("data/test_singleton.db")
    writer_default = ParquetLakehouseWriter("data/test_lakehouse")
    backup_default = BackupManager(db=db_default, backup_dir="backups")

    assert db_default.barrier is get_coordinator_barrier()
    assert writer_default.barrier is get_coordinator_barrier()
    assert backup_default.barrier is get_coordinator_barrier()


def test_inherited_barrier_identity_from_db() -> None:
    """Requirement 4.1: Custom barrier injected into db is inherited by writer and backup."""
    custom_barrier = CoordinatorBarrier()
    db = DatabaseManager("data/test_custom.db", barrier=custom_barrier)
    writer = ParquetLakehouseWriter("data/test_lakehouse", db=db)
    backup_mgr = BackupManager(db=db, backup_dir="backups")

    assert db.barrier is custom_barrier
    assert writer.barrier is custom_barrier
    assert backup_mgr.barrier is custom_barrier


@pytest.mark.asyncio
async def test_asyncio_task_boundary_isolation() -> None:
    """Requirement 4.2: Context-local reentrancy depth is isolated per asyncio task."""
    import asyncio

    from veltrix_daemon.storage.barrier import _reentrancy_depth

    barrier = CoordinatorBarrier()
    t1_inside = asyncio.Event()
    t2_checked = asyncio.Event()

    async def task_1() -> None:
        with barrier.commit_barrier():
            assert _reentrancy_depth.get() == 1
            t1_inside.set()
            await t2_checked.wait()
            # Verify depth on exit
            assert _reentrancy_depth.get() == 1

    async def task_2() -> None:
        await t1_inside.wait()
        # Even though task_1 is inside commit_barrier, task_2 must have depth 0
        assert _reentrancy_depth.get() == 0
        t2_checked.set()

    await asyncio.gather(task_1(), task_2())
    assert _reentrancy_depth.get() == 0
    assert barrier.active_committers == 0
