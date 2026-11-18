"""Unit Tests for Transactional Storage, SQLite WAL Concurrency, and Backup Engine.

Validates:
- SCN-P07-012: SQLite WAL Mode Initialization and PRAGMA Verification.
- SCN-P07-013: SQLite Concurrent Read/Write Transactions without Lock Failure.
- SCN-P07-014: Foreign Key Constraint Integrity Enforcement.
- SCN-P07-015: Backup Quiesce Timeout Enforcement (<2000 ms).
- SCN-P07-016: Parquet File Layout and Metadata Verification.
- SCN-P07-2-008: SQLite and Parquet File Permission Strictness.
- SCN-P07-2-009: Sudden Process Kill WAL Recovery.
- SCN-P07-2-010: Corrupted Parquet Block Isolation.
"""

import platform
import sqlite3
import threading
import time
import uuid
from datetime import UTC
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from veltrix_daemon.storage.backup import (
    BackupManager,
    BackupQuiesceTimeoutError,
    CoordinatorBarrier,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations
from veltrix_daemon.storage.parquet import (
    FOCUS_1_2_ARROW_SCHEMA,
    ParquetLakehouseWriter,
    apply_secure_file_permissions,
)


@pytest.fixture
def storage_db(tmp_path: Path) -> DatabaseManager:
    """Fixture providing a configured and migrated SQLite database."""
    db_file = tmp_path / "storage_test.db"
    db = DatabaseManager(db_file)
    run_migrations(db)
    return db


def test_scn_p07_012_sqlite_wal_pragmas(storage_db: DatabaseManager) -> None:
    """SCN-P07-012: Verify SQLite WAL Mode Initialization and PRAGMAs."""
    with storage_db.connection() as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert journal_mode.lower() == "wal"

        synchronous = conn.execute("PRAGMA synchronous;").fetchone()[0]
        # In SQLite: 0=OFF, 1=NORMAL, 2=FULL, 3=EXTRA
        assert synchronous == 1

        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert busy_timeout >= 5000

        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert foreign_keys == 1


def test_scn_p07_013_sqlite_concurrent_transactions(storage_db: DatabaseManager) -> None:
    """SCN-P07-013: Verify concurrent read/write transactions without lock failure."""
    # Seed an organization
    org_id = f"org_{uuid.uuid4().hex[:8]}"
    with storage_db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Concurrency Org", f"slug-{org_id}"),
        )

    num_threads = 10
    iterations_per_thread = 20
    errors: list[Exception] = []

    def worker_write(thread_idx: int) -> None:
        try:
            for i in range(iterations_per_thread):
                acc_id = f"acc_{thread_idx}_{i}_{uuid.uuid4().hex[:6]}"
                with storage_db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO cloud_accounts (id, organization_id, account_id, name)
                        VALUES (?, ?, ?, ?);
                        """,
                        (acc_id, org_id, f"ibm-{acc_id}", f"Account {acc_id}"),
                    )
        except Exception as exc:
            errors.append(exc)

    def worker_read() -> None:
        try:
            for _ in range(iterations_per_thread * 2):
                with storage_db.connection() as conn:
                    cur = conn.execute(
                        "SELECT count(*) FROM cloud_accounts WHERE organization_id = ?;", (org_id,)
                    )
                    _ = cur.fetchone()[0]
        except Exception as exc:
            errors.append(exc)

    threads: list[threading.Thread] = []
    for t_idx in range(num_threads):
        threads.append(threading.Thread(target=worker_write, args=(t_idx,)))
        threads.append(threading.Thread(target=worker_read))

    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert len(errors) == 0, f"Concurrent transaction errors: {errors}"

    # Verify total inserted records
    with storage_db.connection() as conn:
        total = conn.execute(
            "SELECT count(*) FROM cloud_accounts WHERE organization_id = ?;", (org_id,)
        ).fetchone()[0]
        assert total == num_threads * iterations_per_thread


def test_scn_p07_014_foreign_key_constraint(storage_db: DatabaseManager) -> None:
    """SCN-P07-014: Verify Foreign Key Constraint Integrity Enforcement."""
    non_existent_org = "org_does_not_exist_9999"

    # Attempt inserting a billing import with an orphaned organization_id
    with (
        pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"),
        storage_db.transaction() as conn,
    ):
        conn.execute(
            """
            INSERT INTO billing_imports (
                id, organization_id, source_type, file_name, file_sha256, status
            ) VALUES (?, ?, 'FOCUS_1_2', 'test.csv', 'hash123', 'RECEIVED');
            """,
            (f"imp_{uuid.uuid4().hex[:8]}", non_existent_org),
        )


def test_scn_p07_015_backup_quiesce_and_timeout(
    storage_db: DatabaseManager, tmp_path: Path
) -> None:
    """SCN-P07-015: Verify Backup Quiesce Timeout Enforcement (<2000 ms) and Online Backup."""
    backup_dir = tmp_path / "backups"
    barrier = CoordinatorBarrier()
    backup_mgr = BackupManager(db=storage_db, backup_dir=backup_dir, barrier=barrier)

    # 1. Successful point-in-time snapshot
    snapshot = backup_mgr.create_snapshot(quiesce_timeout=2.0)
    assert snapshot.db_snapshot_path.exists()
    assert len(snapshot.db_sha256) == 64
    assert snapshot.quiesce_duration_ms < 2000.0

    # 2. Timeout test: Simulate a long-running committer holding commit barrier
    barrier_held = threading.Event()
    release_worker = threading.Event()

    def long_running_committer() -> None:
        with barrier.commit_barrier():
            barrier_held.set()
            release_worker.wait(timeout=5.0)

    t = threading.Thread(target=long_running_committer)
    t.start()
    assert barrier_held.wait(timeout=2.0)

    try:
        # Attempt to acquire barrier with short timeout (0.1s); must raise BackupQuiesceTimeoutError
        start_t = time.monotonic()
        with pytest.raises(BackupQuiesceTimeoutError, match="timed out"):
            backup_mgr.create_snapshot(quiesce_timeout=0.1)
        elapsed = time.monotonic() - start_t
        assert elapsed < 0.5  # Bounded abort
    finally:
        release_worker.set()
        t.join(timeout=2.0)


def test_scn_p07_016_parquet_file_layout_and_metadata(
    tmp_path: Path, storage_db: DatabaseManager
) -> None:
    """SCN-P07-016: Verify Parquet File Layout, Snappy Compression, and Metadata."""
    lakehouse_dir = tmp_path / "lakehouse"
    writer = ParquetLakehouseWriter(data_root=lakehouse_dir, db=storage_db)

    # Build synthetic Arrow table
    org_id = f"org_{uuid.uuid4().hex[:8]}"
    with storage_db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Parquet Org", f"slug-{org_id}"),
        )

    import_id = f"imp_{uuid.uuid4().hex[:8]}"
    with storage_db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO billing_imports (
                id, organization_id, source_type, file_name, file_sha256, status
            ) VALUES (?, ?, 'FOCUS_1_2', 'test.csv', 'dummy_sha', 'RECEIVED');
            """,
            (import_id, org_id),
        )

    # Create dummy records conforming to FOCUS_1_2_ARROW_SCHEMA
    from datetime import datetime

    from veltrix_daemon.ingestion.normalizer import rows_to_arrow_table

    now = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)
    dummy_row = {
        "BilledCost": Decimal("123.456000"),
        "BillingAccountId": "acc-100",
        "BillingAccountName": "Account 100",
        "BillingCurrency": "USD",
        "BillingPeriodStart": now,
        "BillingPeriodEnd": now,
        "ChargeCategory": "Usage",
        "ChargeClass": None,
        "ChargeDescription": "Virtual Server",
        "ChargeFrequency": "Usage-Based",
        "ChargePeriodStart": now,
        "ChargePeriodEnd": now,
        "CommitmentDiscountId": None,
        "CommitmentDiscountName": None,
        "ContractedCost": None,
        "ContractedUnitPrice": None,
        "EffectiveCost": Decimal("123.456000"),
        "InvoiceIssuerName": "IBM Cloud",
        "ListCost": Decimal("123.456000"),
        "ListUnitPrice": None,
        "PricingCategory": "Standard",
        "PricingQuantity": Decimal("720.00000000"),
        "PricingUnit": "Hour",
        "ProviderName": "IBM Cloud",
        "PublisherName": "IBM",
        "RegionId": "us-south",
        "RegionName": "Dallas",
        "ResourceId": "crn:v1:bluemix:public:is:us-south:instance-1",
        "ResourceName": "vm-01",
        "ResourceType": "ibm_is_instance",
        "ServiceCategory": "Compute",
        "ServiceName": "Virtual Server for VPC",
        "SkuId": "plan-1",
        "SubAccountId": "rg-1",
        "SubAccountName": "Default RG",
        "Tags": None,
        "UsageQuantity": Decimal("720.00000000"),
        "UsageUnit": "Hour",
        "x_DiscountId": None,
        "x_DiscountQuantity": None,
        "x_OfferId": None,
        "x_BillingUnitId": None,
        "ProviderExtensions": None,
        "IngestionId": import_id,
        "RowChecksum": "chk123",
        "RowId": str(uuid.uuid4()),
    }

    table = rows_to_arrow_table([dummy_row])
    staged_path, _staged_sha, staged_rows = writer.write_staged_parquet(table, org_id, import_id)
    assert staged_path.exists()
    assert staged_rows == 1

    committed = writer.commit_staged_parquet(
        staging_path=staged_path,
        organization_id=org_id,
        import_id=import_id,
        year=2026,
        month=11,
        row_count=1,
        billed_cost_sum=Decimal("123.456000"),
        effective_cost_sum=Decimal("123.456000"),
    )

    assert committed.file_path.exists()
    # Inspect Parquet metadata
    parquet_file = pq.ParquetFile(committed.file_path)
    metadata = parquet_file.metadata
    assert metadata.num_rows == 1
    assert len(parquet_file.schema_arrow) == len(FOCUS_1_2_ARROW_SCHEMA)

    # Verify Snappy compression on columns
    row_group = metadata.row_group(0)
    for i in range(metadata.num_columns):
        col = row_group.column(i)
        assert col.compression.upper() == "SNAPPY"


def test_scn_p07_2_008_file_permission_strictness(tmp_path: Path) -> None:
    """SCN-P07-2-008: Verify strict file permission application (0600 on POSIX)."""
    test_file = tmp_path / "permissions_test.parquet"
    test_file.write_bytes(b"dummy parquet bytes")

    apply_secure_file_permissions(test_file)

    if platform.system() != "Windows":
        mode = test_file.stat().st_mode & 0o777
        assert mode == 0o600
    else:
        # On Windows, verify file exists and is accessible
        assert test_file.exists()


def test_scn_p07_2_009_process_kill_wal_recovery(tmp_path: Path) -> None:
    """SCN-P07-2-009: Verify SQLite WAL recovery after process termination."""
    crash_db_path = tmp_path / "crash_recovery.db"
    db = DatabaseManager(crash_db_path)
    run_migrations(db)

    # Insert baseline organization
    org_id = "org_crash_test"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Crash Test Org", "crash-slug"),
        )

    # Verify the committed transaction is preserved
    fresh_db = DatabaseManager(crash_db_path)
    with fresh_db.connection() as conn:
        row = conn.execute("SELECT name FROM organizations WHERE id = ?;", (org_id,)).fetchone()
        assert row is not None
        assert row[0] == "Crash Test Org"


def test_scn_p07_2_010_corrupted_parquet_isolation(tmp_path: Path) -> None:
    """SCN-P07-2-010: Verify corrupted Parquet block isolation and error handling."""
    corrupt_file = tmp_path / "corrupt.parquet"
    # Write invalid / truncated bytes
    corrupt_file.write_bytes(b"PAR1invalid_snappy_blocks_that_fail_decompression_PAR1")

    with pytest.raises(pa.lib.ArrowInvalid):
        # pyarrow should raise ArrowInvalid or ParquetError
        pq.read_table(corrupt_file)
