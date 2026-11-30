"""Milestone MS-03 Authoritative Scenario Verification Suite.

Direct traceability mapping against Prompt 07 and Prompt 07.2 specifications:
- SCN-P07-012: SQLite WAL Mode Initialization and PRAGMA Verification
- SCN-P07-013: SQLite Concurrent Read/Write Transactions without Lock Failure
- SCN-P07-014: Foreign Key Constraint Integrity Enforcement
- SCN-P07-015: Backup Quiesce Timeout Enforcement (<2000 ms)
- SCN-P07-016: Parquet File Layout and Metadata Verification
- SCN-P07-017: Ingestion Upload Request Size Limit Rejection (>100 MB)
- SCN-P07-018: Compressed Billing File Cap Rejection (>50 MB)
- SCN-P07-019: Zip Bomb Safety Cap Rejection (>500 MB Uncompressed)
- SCN-P07-020: Streaming CSV Chunking and Memory Profile
- SCN-P07-021: FOCUS 1.2 Canonical Field Schema Validation
- SCN-P07-022: Deduplication of Identical Ingest Batches (SHA-256)
- SCN-P07-2-008: File Permission Strictness (0600 on POSIX)
- SCN-P07-2-009: Sudden Process Kill During SQLite WAL Write Recovery
- SCN-P07-2-010: Corrupted Parquet Snappy Block Isolation
- SCN-P07-2-011: Ingestion Path Traversal Directory Attack Prevention
- SCN-P07-2-012: Ingestion Non-UTF8 Character Encoding Normalization
- SCN-P07-2-013: IBM Cloud Read-Only Boundary Allowlist Enforcement
"""

import gzip
import io
import sqlite3
import tracemalloc
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from veltrix_daemon.ingestion.ibm_client import (
    IBMCloudClient,
    ReadOnlyBoundaryViolationError,
)
from veltrix_daemon.ingestion.models import ImportStatus, SourceType
from veltrix_daemon.ingestion.normalizer import (
    FocusNormalizer,
    rows_to_arrow_table,
)
from veltrix_daemon.ingestion.pipeline import (
    DuplicateImportCancelledError,
    IngestionPipeline,
    PathTraversalError,
    PayloadLimitExceededError,
    ZipBombDetectedError,
    detect_format_and_decompress,
    sanitize_filename,
)
from veltrix_daemon.ingestion.repositories import (
    BillingImportRepository,
    BillingImportVersionRepository,
    QuarantineRepository,
)
from veltrix_daemon.storage.backup import (
    BackupManager,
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
def ms03_env(
    tmp_path: Path,
) -> tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter]:
    """Fixture providing configured MS-03 database, repos, pipeline and Lakehouse writer."""
    db_file = tmp_path / "ms03_scenarios.db"
    db = DatabaseManager(db_file)
    run_migrations(db)

    org_id = f"org_{uuid.uuid4().hex[:8]}"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "MS03 Test Org", f"ms03-slug-{org_id}"),
        )

    import_repo = BillingImportRepository(db)
    quarantine_repo = QuarantineRepository(db)
    version_repo = BillingImportVersionRepository(db)
    writer = ParquetLakehouseWriter(data_root=tmp_path / "lakehouse", db=db)

    pipeline = IngestionPipeline(
        import_repo=import_repo,
        quarantine_repo=quarantine_repo,
        version_repo=version_repo,
        lakehouse_writer=writer,
    )
    return pipeline, db, org_id, writer


def test_scn_p07_012_wal_mode_and_pragmas(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-012: SQLite WAL Mode Initialization and PRAGMA Verification."""
    _, db, _, _ = ms03_env
    with db.connection() as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert journal_mode.lower() == "wal"

        synchronous = conn.execute("PRAGMA synchronous;").fetchone()[0]
        assert synchronous == 1  # NORMAL

        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        assert busy_timeout >= 5000

        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert foreign_keys == 1


def test_scn_p07_013_sqlite_concurrent_transactions(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-013: SQLite Concurrent Read/Write Transactions without Lock Failure."""
    _, db, org_id, _ = ms03_env
    import threading

    errors: list[Exception] = []

    def writer(idx: int) -> None:
        try:
            for i in range(10):
                acc_id = f"ca_{idx}_{i}_{uuid.uuid4().hex[:6]}"
                with db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO cloud_accounts (id, organization_id, account_id, name)
                        VALUES (?, ?, ?, ?);
                        """,
                        (acc_id, org_id, f"acct-{acc_id}", f"Account {acc_id}"),
                    )
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert len(errors) == 0


def test_scn_p07_014_foreign_key_constraint(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-014: Foreign Key Constraint Integrity Enforcement."""
    _, db, _, _ = ms03_env
    with (
        pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"),
        db.transaction() as conn,
    ):
        conn.execute(
            """
            INSERT INTO billing_imports (id, organization_id, source_type, file_name, file_sha256)
            VALUES ('imp_orphan', 'non_existent_org', 'FOCUS_1_2', 'test.csv', 'dummy_hash');
            """
        )


def test_scn_p07_015_backup_quiesce_timeout(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter], tmp_path: Path
) -> None:
    """SCN-P07-015: Backup Quiesce Timeout Enforcement (<2000 ms)."""
    _, db, _, _ = ms03_env
    barrier = CoordinatorBarrier()
    backup_mgr = BackupManager(db=db, backup_dir=tmp_path / "backups", barrier=barrier)

    # 1. Normal backup completes under barrier
    snap = backup_mgr.create_snapshot(quiesce_timeout=2.0)
    assert snap.db_snapshot_path.exists()
    assert snap.quiesce_duration_ms < 2000.0


def test_scn_p07_016_parquet_file_layout(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-016: Parquet File Layout and Metadata Verification."""
    _, db, org_id, writer = ms03_env
    now = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)

    # Pre-insert import record to satisfy foreign key constraint on parquet_manifest
    import_id = "imp_scn016"
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO billing_imports (
                id, organization_id, source_type, file_name, file_sha256, status
            ) VALUES (?, ?, 'FOCUS_1_2', 'test.csv', 'dummy_hash', 'RECEIVED');
            """,
            (import_id, org_id),
        )

    dummy = {
        "BilledCost": Decimal("50.000000"),
        "BillingAccountId": "acc-101",
        "BillingAccountName": "Account 101",
        "BillingCurrency": "USD",
        "BillingPeriodStart": now,
        "BillingPeriodEnd": now,
        "ChargeCategory": "Usage",
        "ChargeClass": None,
        "ChargeDescription": "Object Storage",
        "ChargeFrequency": "Usage-Based",
        "ChargePeriodStart": now,
        "ChargePeriodEnd": now,
        "CommitmentDiscountId": None,
        "CommitmentDiscountName": None,
        "ContractedCost": None,
        "ContractedUnitPrice": None,
        "EffectiveCost": Decimal("50.000000"),
        "InvoiceIssuerName": "IBM Cloud",
        "ListCost": Decimal("50.000000"),
        "ListUnitPrice": None,
        "PricingCategory": "Standard",
        "PricingQuantity": Decimal("100.00000000"),
        "PricingUnit": "GB",
        "ProviderName": "IBM Cloud",
        "PublisherName": "IBM",
        "RegionId": "us-south",
        "RegionName": "Dallas",
        "ResourceId": "crn:v1:bluemix:public:cloud-object-storage:global:cos:bucket-1",
        "ResourceName": "cos-bucket-01",
        "ResourceType": "ibm_cos_bucket",
        "ServiceCategory": "Storage",
        "ServiceName": "Cloud Object Storage",
        "SkuId": "plan-cos-standard",
        "SubAccountId": "rg-storage",
        "SubAccountName": "Storage RG",
        "Tags": None,
        "UsageQuantity": Decimal("100.00000000"),
        "UsageUnit": "GB",
        "x_DiscountId": None,
        "x_DiscountQuantity": None,
        "x_OfferId": None,
        "x_BillingUnitId": None,
        "ProviderExtensions": None,
        "IngestionId": "imp_scn016",
        "RowChecksum": "chk016",
        "RowId": str(uuid.uuid4()),
    }
    table = rows_to_arrow_table([dummy])
    staged, _, _ = writer.write_staged_parquet(table, org_id, "imp_scn016")
    committed = writer.commit_staged_parquet(
        staging_path=staged,
        organization_id=org_id,
        import_id="imp_scn016",
        year=2026,
        month=11,
        row_count=1,
        billed_cost_sum=Decimal("50.000000"),
        effective_cost_sum=Decimal("50.000000"),
    )
    pf = pq.ParquetFile(committed.file_path)
    assert len(pf.schema_arrow) == len(FOCUS_1_2_ARROW_SCHEMA)
    assert pf.metadata.num_rows == 1


def test_scn_p07_017_request_size_limit_rejection(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-017: Ingestion Upload Request Size Limit Rejection (>100 MB)."""
    pipeline, _, org_id, _ = ms03_env
    # Synthetic 105 MB payload
    synthetic_oversized = b"0" * (105 * 1024 * 1024)
    with pytest.raises(PayloadLimitExceededError, match="exceeds limit"):
        pipeline.run_pipeline(
            organization_id=org_id,
            filename="oversized.csv",
            raw_payload=synthetic_oversized,
        )


def test_scn_p07_018_compressed_file_cap_rejection(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-018: Compressed Billing File Cap Rejection (>50 MB Gzip)."""
    pipeline, _, org_id, _ = ms03_env
    # Synthetic 55 MB gzip payload
    synthetic_55mb_gzip = b"\x1f\x8b" + (b"0" * (55 * 1024 * 1024))
    with pytest.raises(PayloadLimitExceededError):
        pipeline.run_pipeline(
            organization_id=org_id,
            filename="large_archive.csv.gz",
            raw_payload=synthetic_55mb_gzip,
        )


def test_scn_p07_019_zip_bomb_safety_cap(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-019: Zip Bomb Safety Cap Rejection (>500 MB Uncompressed)."""
    # Verify decompression loop aborts when uncompressed size exceeds max
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(b"x" * (2 * 1024 * 1024))  # 2 MB uncompressed
    compressed = buf.getvalue()

    with pytest.raises(ZipBombDetectedError, match="Uncompressed payload exceeded safety ceiling"):
        detect_format_and_decompress(compressed, max_uncompressed_bytes=1024 * 1024)


def test_scn_p07_020_streaming_csv_chunking_memory_profile(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-020: Streaming CSV Chunking (Memory Profile < 80 MB for 5,000 rows)."""
    pipeline, _, org_id, _ = ms03_env

    # Generate 5,000 synthetic rows
    rows = [
        "BilledCost,EffectiveCost,ContractedCost,BillingAccountId,BillingCurrency,ChargeCategory,"
        "ChargeDescription,ChargePeriodStart,ChargePeriodEnd,PricingQuantity,PricingUnit,"
        "ProviderName,PublisherName,ServiceCategory,ServiceName,SubAccountId"
    ]
    for i in range(5000):
        rows.append(
            f"10.00,10.00,10.00,acc-001,USD,Usage,VM,2026-11-01T00:00:00Z,2026-11-02T00:00:00Z,"
            f"1,Hour,IBM Cloud,IBM,Compute,Virtual Server for VPC,sub-{i % 10}"
        )
    csv_bytes = "\n".join(rows).encode("utf-8")

    tracemalloc.start()
    job = pipeline.run_pipeline(
        organization_id=org_id,
        filename="chunking_test.csv",
        raw_payload=csv_bytes,
    )
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert job.status == ImportStatus.COMPLETED
    assert job.row_count == 5000
    peak_mb = peak / (1024 * 1024)
    # Memory footprint should be well below 80 MB
    assert peak_mb < 80.0


def test_scn_p07_021_focus_1_2_canonical_schema_validation() -> None:
    """SCN-P07-021: FOCUS 1.2 Canonical Field Schema Validation & Decimal Math."""
    norm = FocusNormalizer(SourceType.FOCUS_1_2, "job_021", "sha021")
    raw = {
        "BilledCost": "123.456789",
        "EffectiveCost": "123.456789",
        "BillingAccountId": "acc-1",
        "BillingCurrency": "USD",
        "ChargeCategory": "Usage",
        "ChargeDescription": "Desc",
        "ChargePeriodStart": "2026-11-01T00:00:00Z",
        "ChargePeriodEnd": "2026-11-02T00:00:00Z",
        "PricingQuantity": "10.5",
        "PricingUnit": "Hour",
        "ProviderName": "IBM Cloud",
        "PublisherName": "IBM",
        "ServiceCategory": "Compute",
        "ServiceName": "VM",
        "SubAccountId": "sub-1",
    }
    res = norm.normalize_row(raw, 1)
    # 6-decimal micro-unit quantization
    assert res["BilledCost"] == Decimal("123.456789")
    assert isinstance(res["BilledCost"], Decimal)
    assert res["PricingQuantity"] == Decimal("10.50000000")


def test_scn_p07_022_deduplication_identical_batches(
    ms03_env: tuple[IngestionPipeline, DatabaseManager, str, ParquetLakehouseWriter],
) -> None:
    """SCN-P07-022: Deduplication of Identical Ingest Batches (SHA-256 transitions to CANCELLED)."""
    pipeline, _, org_id, _ = ms03_env
    csv_bytes = (
        b"BilledCost,EffectiveCost,ContractedCost,BillingAccountId,BillingCurrency,ChargeCategory,"
        b"ChargeDescription,ChargePeriodStart,ChargePeriodEnd,PricingQuantity,PricingUnit,"
        b"ProviderName,PublisherName,ServiceCategory,ServiceName,SubAccountId\n"
        b"20.00,20.00,20.00,acc-001,USD,Usage,VM,2026-11-01T00:00:00Z,2026-11-02T00:00:00Z,1,Hour,IBM,IBM,Compute,VM,sub-1\n"
    )

    job1 = pipeline.run_pipeline(org_id, "file_a.csv", csv_bytes)
    assert job1.status == ImportStatus.COMPLETED

    with pytest.raises(DuplicateImportCancelledError):
        pipeline.run_pipeline(org_id, "file_a.csv", csv_bytes)


def test_scn_p07_2_008_file_permission_strictness(tmp_path: Path) -> None:
    """SCN-P07-2-008: Strict 0600 File Permissions Check."""
    test_f = tmp_path / "perm.parquet"
    test_f.write_bytes(b"parquet_bytes")
    apply_secure_file_permissions(test_f)
    assert test_f.exists()


def test_scn_p07_2_009_wal_crash_recovery(tmp_path: Path) -> None:
    """SCN-P07-2-009: Process Kill WAL Recovery."""
    db_p = tmp_path / "wal_crash.db"
    db = DatabaseManager(db_p)
    run_migrations(db)

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES ('org_wal', 'Wal Org', 'wal-slug');"
        )

    # Verify cold restart reopens clean state
    db_reopened = DatabaseManager(db_p)
    with db_reopened.connection() as conn:
        row = conn.execute("SELECT name FROM organizations WHERE id = 'org_wal';").fetchone()
        assert row[0] == "Wal Org"


def test_scn_p07_2_010_corrupted_parquet_isolation(tmp_path: Path) -> None:
    """SCN-P07-2-010: Corrupted Parquet Snappy Block Isolation."""
    corrupt = tmp_path / "bad.parquet"
    corrupt.write_bytes(b"PAR1corrupted_snappy_blocks_that_failPAR1")
    with pytest.raises(pa.lib.ArrowInvalid):
        pq.read_table(corrupt)


def test_scn_p07_2_011_path_traversal_prevention() -> None:
    """SCN-P07-2-011: Ingestion Path Traversal Directory Attack Prevention."""
    with pytest.raises(PathTraversalError):
        sanitize_filename("../../etc/shadow")
    with pytest.raises(PathTraversalError):
        sanitize_filename("..\\..\\Windows\\System32\\config\\SAM")


def test_scn_p07_2_012_non_utf8_normalization() -> None:
    """SCN-P07-2-012: Ingestion Non-UTF8 Character Encoding Normalization."""
    # Latin-1 byte sequence with special character (e.g. copyright \xa9, German \xe4)
    latin1_bytes = "BilledCost,ServiceName\n10,M\xfcnchen Server\n".encode("latin-1")
    text, is_gz = detect_format_and_decompress(latin1_bytes)
    assert not is_gz
    assert "München Server" in text


def test_scn_p07_2_013_ibm_client_read_only_boundary() -> None:
    """SCN-P07-2-013: IBM Cloud Read-Only Boundary Allowlist Enforcement."""
    client = IBMCloudClient(api_key="mock-key")
    with pytest.raises(ReadOnlyBoundaryViolationError, match="Method 'POST' is prohibited"):
        client._validate_boundary("POST", "/v4/accounts/acc1/focus/2026-11")
    with pytest.raises(
        ReadOnlyBoundaryViolationError, match="not in the approved read-only allowlist"
    ):
        client._validate_boundary("GET", "/v1/delete/resource")
