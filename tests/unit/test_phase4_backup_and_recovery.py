"""Unit and Demonstrable Recovery Drill Tests for Phase 4: Backup & Recovery.

Validates:
- WORKSTREAM A: Complete persistent state inventory and DuckDB in-memory engine.
- WORKSTREAM B: Coordinated atomic backup creation with SQLite snapshot and Parquet copy.
- WORKSTREAM C: Independent backup verification (checksums, file sizes, SQLite PRAGMA).
- WORKSTREAM D: Safe isolated restoration with live directory overwrite guard.
- WORKSTREAM E: Demonstrable end-to-end recovery drill with synthetic data loss.
- WORKSTREAM F: CLI runner operational interface (create, verify, restore, exit codes).
- NEGATIVE DRILLS: Corrupted backup file rejection, tampered manifest detection,
  interrupted backup cleanup, and quiesce timeout abort.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from veltrix_daemon.analytics.connection import DuckDBConnectionManager
from veltrix_daemon.analytics.views import register_analytical_views
from veltrix_daemon.ingestion.normalizer import rows_to_arrow_table
from veltrix_daemon.storage.backup import (
    BackupError,
    BackupManager,
    BackupQuiesceTimeoutError,
    BackupRestoreError,
    CoordinatorBarrier,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations
from veltrix_daemon.storage.parquet import (
    ParquetLakehouseWriter,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CLI_SCRIPT = REPO_ROOT / "scripts" / "backup_runner.py"


@pytest.fixture
def test_env(tmp_path: Path) -> dict[str, Any]:
    """Create a fully configured, isolated Veltrix environment with migrations applied."""
    data_dir = tmp_path / "live_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    sqlite_path = data_dir / "veltrix.db"
    db = DatabaseManager(sqlite_path)
    run_migrations(db)

    barrier = CoordinatorBarrier()
    backup_mgr = BackupManager(db=db, backup_dir=backup_dir, barrier=barrier, data_dir=data_dir)
    writer = ParquetLakehouseWriter(data_root=data_dir, db=db)

    return {
        "tmp_path": tmp_path,
        "data_dir": data_dir,
        "backup_dir": backup_dir,
        "sqlite_path": sqlite_path,
        "db": db,
        "barrier": barrier,
        "backup_mgr": backup_mgr,
        "writer": writer,
    }


def _seed_sample_tenant_data(env: dict[str, Any]) -> dict[str, Any]:
    """Seed representative multi-tenant control plane metadata and physical Parquet partitions."""
    db: DatabaseManager = env["db"]
    writer: ParquetLakehouseWriter = env["writer"]

    org_id = f"org_{uuid.uuid4().hex[:8]}"
    user_id = f"usr_{uuid.uuid4().hex[:8]}"
    import_id = f"imp_{uuid.uuid4().hex[:8]}"
    account_id = f"acc_{uuid.uuid4().hex[:8]}"

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Acme Cloud Corp", f"acme-{org_id}"),
        )
        conn.execute(
            "INSERT INTO users (id, email, password_hash, full_name) VALUES (?, ?, ?, ?);",
            (user_id, "admin@acme.test", "hashed_password_val", "Acme Admin"),
        )
        conn.execute(
            """
            INSERT INTO cloud_accounts (id, organization_id, account_id, name)
            VALUES (?, ?, ?, ?);
            """,
            (account_id, org_id, "ibm-acct-123", "Primary VPC Account"),
        )
        conn.execute(
            """
            INSERT INTO billing_imports (
                id, organization_id, source_type, file_name, file_sha256, status
            ) VALUES (?, ?, 'FOCUS_1_2', 'billing_2026_11.csv', 'dummy_hash', 'COMPLETED');
            """,
            (import_id, org_id),
        )

    # Create canonical FOCUS 1.2 Parquet partition
    now = datetime(2026, 11, 15, 10, 0, 0, tzinfo=UTC)
    raw_rows = [
        {
            "BilledCost": Decimal("250.750000"),
            "BillingAccountId": "ibm-acct-123",
            "BillingAccountName": "Primary VPC Account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": now,
            "BillingPeriodEnd": now,
            "ChargeCategory": "Usage",
            "ChargeClass": None,
            "ChargeDescription": "Virtual Server for VPC",
            "ChargeFrequency": "Usage-Based",
            "ChargePeriodStart": now,
            "ChargePeriodEnd": now,
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "ContractedCost": Decimal("250.750000"),
            "ContractedUnitPrice": Decimal("0.348000000000"),
            "EffectiveCost": Decimal("250.750000"),
            "InvoiceIssuerName": "IBM Cloud",
            "ListCost": Decimal("250.750000"),
            "ListUnitPrice": Decimal("0.348000000000"),
            "PricingCategory": "Standard",
            "PricingQuantity": Decimal("720.00000000"),
            "PricingUnit": "Hour",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "RegionId": "us-south",
            "RegionName": "Dallas",
            "ResourceId": "crn:v1:bluemix:public:is:us-south:instance-101",
            "ResourceName": "app-backend-01",
            "ResourceType": "ibm_is_instance",
            "ServiceCategory": "Compute",
            "ServiceName": "Virtual Server for VPC",
            "SkuId": "sku-vpc-vs",
            "SubAccountId": "sub-101",
            "SubAccountName": "FinOps-Prod",
            "Tags": {"env": "production", "team": "finops"},
            "UsageQuantity": Decimal("720.00000000"),
            "UsageUnit": "Hour",
            "x_DiscountId": None,
            "x_DiscountQuantity": None,
            "x_OfferId": None,
            "x_BillingUnitId": None,
            "ProviderExtensions": None,
            "IngestionId": import_id,
            "RowChecksum": "chk-row-01",
            "RowId": "row-01",
        },
        {
            "BilledCost": Decimal("49.250000"),
            "BillingAccountId": "ibm-acct-123",
            "BillingAccountName": "Primary VPC Account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": now,
            "BillingPeriodEnd": now,
            "ChargeCategory": "Usage",
            "ChargeClass": None,
            "ChargeDescription": "Block Storage for VPC",
            "ChargeFrequency": "Usage-Based",
            "ChargePeriodStart": now,
            "ChargePeriodEnd": now,
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "ContractedCost": Decimal("49.250000"),
            "ContractedUnitPrice": Decimal("0.100000000000"),
            "EffectiveCost": Decimal("49.250000"),
            "InvoiceIssuerName": "IBM Cloud",
            "ListCost": Decimal("49.250000"),
            "ListUnitPrice": Decimal("0.100000000000"),
            "PricingCategory": "Standard",
            "PricingQuantity": Decimal("500.00000000"),
            "PricingUnit": "Gigabyte-Month",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "RegionId": "us-south",
            "RegionName": "Dallas",
            "ResourceId": "crn:v1:bluemix:public:is:us-south:volume-202",
            "ResourceName": "app-data-vol",
            "ResourceType": "ibm_is_volume",
            "ServiceCategory": "Storage",
            "ServiceName": "Block Storage for VPC",
            "SkuId": "sku-vpc-vol",
            "SubAccountId": "sub-101",
            "SubAccountName": "FinOps-Prod",
            "Tags": {"env": "production", "team": "storage"},
            "UsageQuantity": Decimal("500.00000000"),
            "UsageUnit": "Gigabyte-Month",
            "x_DiscountId": None,
            "x_DiscountQuantity": None,
            "x_OfferId": None,
            "x_BillingUnitId": None,
            "ProviderExtensions": None,
            "IngestionId": import_id,
            "RowChecksum": "chk-row-02",
            "RowId": "row-02",
        },
    ]

    arrow_table = rows_to_arrow_table(raw_rows)
    staging_file, _, _ = writer.write_staged_parquet(arrow_table, org_id, import_id)
    committed_chunk = writer.commit_staged_parquet(
        staging_path=staging_file,
        organization_id=org_id,
        import_id=import_id,
        year=2026,
        month=11,
        row_count=2,
        billed_cost_sum=Decimal("300.000000"),
        effective_cost_sum=Decimal("300.000000"),
    )

    return {
        "org_id": org_id,
        "user_id": user_id,
        "import_id": import_id,
        "account_id": account_id,
        "committed_chunk": committed_chunk,
        "total_billed_cost": Decimal("300.000000"),
        "total_rows": 2,
    }


def test_workstream_a_duckdb_ephemeral_nature(test_env: dict[str, Any]) -> None:
    """WORKSTREAM A: Prove DuckDB analytical engine is in-memory and transient."""
    data_dir = test_env["data_dir"]
    mgr = DuckDBConnectionManager.get_instance(data_root=data_dir)

    with mgr.read_connection("test_org") as conn:
        # Verify in-memory database configuration
        db_file = conn.execute("PRAGMA database_list;").fetchall()
        assert len(db_file) >= 1
        # Memory database reports empty or :memory: path in DuckDB
        file_path = str(db_file[0][2])
        assert file_path in {"", ":memory:", "None"}

    # Confirm no persistent .duckdb files were created on disk
    duckdb_files = list(data_dir.rglob("*.duckdb"))
    assert len(duckdb_files) == 0, "DuckDB must not create persistent database files on disk"


def test_workstream_b_c_coordinated_backup_and_verification(test_env: dict[str, Any]) -> None:
    """WORKSTREAM B & C: Verify coordinated atomic backup creation and independent verification."""
    seed = _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]

    # 1. Create coordinated backup
    snapshot = backup_mgr.create_backup(quiesce_timeout=2.0)

    assert snapshot.backup_dir_path is not None
    assert snapshot.backup_dir_path.is_dir()
    assert snapshot.db_snapshot_path.is_file()
    assert len(snapshot.db_sha256) == 64
    assert snapshot.total_files >= 2  # veltrix.db + at least 1 parquet file
    assert snapshot.total_bytes > 0
    assert snapshot.quiesce_duration_ms < 2000.0

    # 2. Verify physical Parquet file was copied into backup package
    parquet_rel = seed["committed_chunk"].relative_path
    backup_parquet = snapshot.backup_dir_path / parquet_rel
    assert backup_parquet.is_file(), f"Parquet file must be physically copied to {backup_parquet}"
    assert backup_parquet.stat().st_size == seed["committed_chunk"].file_path.stat().st_size

    # 3. Verify backup manifest JSON structure
    manifest_file = snapshot.backup_dir_path / "backup_manifest.json"
    assert manifest_file.is_file()
    with manifest_file.open(encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["format_version"] == "1.0.0"
    assert manifest["status"] == "COMPLETED"
    assert manifest["backup_id"] == snapshot.id
    assert seed["org_id"] in manifest["tenant_ids"]

    # 4. Independent verification pass
    v_report = BackupManager.verify_backup(snapshot.backup_dir_path)
    assert v_report.is_valid is True
    assert v_report.sqlite_integrity == "ok"
    assert v_report.parquet_files_valid >= 1
    assert len(v_report.errors) == 0


def test_workstream_d_e_end_to_end_demonstrable_recovery_drill(test_env: dict[str, Any]) -> None:
    """WORKSTREAM D & E: Execute complete disaster recovery drill with simulated data loss."""
    seed = _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]
    data_dir: Path = test_env["data_dir"]
    tmp_path: Path = test_env["tmp_path"]

    # Step 1: Create verified backup
    snapshot = backup_mgr.create_backup()
    assert snapshot.backup_dir_path is not None

    v_report = BackupManager.verify_backup(snapshot.backup_dir_path)
    assert v_report.is_valid is True

    # Step 2: SIMULATE CATASTROPHIC DATA LOSS (Purge original live data directory)
    shutil.rmtree(data_dir)
    assert not data_dir.exists(), "Original data directory must be destroyed to simulate data loss"

    # Step 3: Restore into isolated recovery target directory
    recovery_dir = tmp_path / "recovered_vault"
    r_report = BackupManager.restore_backup(
        backup_path=snapshot.backup_dir_path,
        target_data_dir=recovery_dir,
        live_data_dir=data_dir,
    )

    assert r_report.success is True
    assert r_report.sqlite_integrity == "ok"
    assert r_report.parquet_files_verified >= 1
    assert r_report.restored_manifest_entries_resolved >= 1
    assert len(r_report.errors) == 0

    # Step 4: Verify Restored SQLite Control Plane
    restored_db_path = recovery_dir / "veltrix.db"
    assert restored_db_path.is_file()
    restored_db = DatabaseManager(restored_db_path)

    with restored_db.connection() as conn:
        # Verify Organization metadata
        org = conn.execute(
            "SELECT name, slug FROM organizations WHERE id = ?;", (seed["org_id"],)
        ).fetchone()
        assert org is not None
        assert org[0] == "Acme Cloud Corp"

        # Verify User metadata
        usr = conn.execute("SELECT email FROM users WHERE id = ?;", (seed["user_id"],)).fetchone()
        assert usr is not None
        assert usr[0] == "admin@acme.test"

        # Verify Cloud Account
        acct = conn.execute(
            "SELECT name FROM cloud_accounts WHERE id = ?;", (seed["account_id"],)
        ).fetchone()
        assert acct is not None
        assert acct[0] == "Primary VPC Account"

        # Verify Billing Import
        imp = conn.execute(
            "SELECT file_name, status FROM billing_imports WHERE id = ?;", (seed["import_id"],)
        ).fetchone()
        assert imp is not None
        assert imp[0] == "billing_2026_11.csv"
        assert imp[1] == "COMPLETED"

        # Verify Parquet Manifest reference
        p_man = conn.execute(
            """
            SELECT file_path, row_count, checksum_sha256
            FROM parquet_manifest WHERE organization_id = ?;
            """,
            (seed["org_id"],),
        ).fetchone()
        assert p_man is not None
        assert p_man[1] == 2

    # Step 5: Verify Restored Physical Parquet Lakehouse Partitions
    restored_parquet = recovery_dir / seed["committed_chunk"].relative_path
    assert restored_parquet.is_file(), f"Restored Parquet file must exist at {restored_parquet}"

    pf = pq.ParquetFile(str(restored_parquet))
    assert pf.metadata.num_rows == 2
    table = pq.read_table(str(restored_parquet))
    assert table.num_rows == 2
    assert "BilledCost" in table.column_names
    assert "EffectiveCost" in table.column_names

    # Step 6: Verify DuckDB Analytical Engine over Restored Parquet
    import duckdb

    duck_conn = duckdb.connect(":memory:")
    try:
        register_analytical_views(duck_conn, [restored_parquet.as_posix()])
        res = duck_conn.execute(
            "SELECT total_billed_cost, record_count FROM DailySpendView;"
        ).fetchone()
        assert res is not None
        assert Decimal(str(res[0])) == Decimal("300.000000")
        assert res[1] == 2

        # Verify ResourceSpendView over restored partitions
        res_resource = duck_conn.execute(
            "SELECT ResourceId, ServiceName, total_billed_cost FROM ResourceSpendView "
            "ORDER BY total_billed_cost DESC;"
        ).fetchall()
        assert len(res_resource) == 2
        assert "instance-101" in str(res_resource[0][0])
        assert "Virtual Server for VPC" in str(res_resource[0][1])

        # Verify ServiceCostBreakdownView over restored partitions
        res_service = duck_conn.execute(
            "SELECT ServiceCategory, total_effective_cost FROM ServiceCostBreakdownView "
            "ORDER BY total_effective_cost DESC;"
        ).fetchall()
        assert len(res_service) == 2
        assert res_service[0][0] in {"Compute", "Storage"}
    finally:
        duck_conn.close()


def test_negative_drill_corrupted_file_rejection(test_env: dict[str, Any]) -> None:
    """NEGATIVE DRILL: Prove corrupting a backup file causes verification to fail."""
    seed = _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]
    tmp_path: Path = test_env["tmp_path"]

    snapshot = backup_mgr.create_backup()
    assert snapshot.backup_dir_path is not None

    # Corrupt physical Parquet file by overwriting bytes
    parquet_path = snapshot.backup_dir_path / seed["committed_chunk"].relative_path
    with parquet_path.open("r+b") as f:
        f.seek(10)
        f.write(b"CORRUPTED_BIT_FLIP_PAYLOAD")

    # Verification must fail closed
    v_report = BackupManager.verify_backup(snapshot.backup_dir_path)
    assert v_report.is_valid is False
    assert any("Checksum mismatch" in err or "unreadable" in err for err in v_report.errors)

    # Restoration must be rejected
    target_dir = tmp_path / "corrupted_target"
    with pytest.raises(BackupRestoreError, match="Cannot restore invalid backup"):
        BackupManager.restore_backup(
            backup_path=snapshot.backup_dir_path,
            target_data_dir=target_dir,
        )


def test_negative_drill_tampered_manifest_rejection(test_env: dict[str, Any]) -> None:
    """NEGATIVE DRILL: Prove that altering manifest checksums causes verification to fail."""
    _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]

    snapshot = backup_mgr.create_backup()
    assert snapshot.backup_dir_path is not None

    manifest_path = snapshot.backup_dir_path / "backup_manifest.json"
    with manifest_path.open("r", encoding="utf-8") as f:
        manifest = json.load(f)

    # Tamper with SQLite DB checksum
    manifest["files"][0]["checksum_sha256"] = "f" * 64
    with manifest_path.open("w", encoding="utf-8") as f:
        json.dump(manifest, f)

    v_report = BackupManager.verify_backup(snapshot.backup_dir_path)
    assert v_report.is_valid is False
    assert any("Checksum mismatch" in err for err in v_report.errors)


def test_negative_drill_interrupted_backup_cleanup(test_env: dict[str, Any]) -> None:
    """NEGATIVE DRILL: Verify atomic staging and cleanup when backup fails midway."""
    seed = _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]
    backup_dir: Path = test_env["backup_dir"]

    # Introduce synthetic missing source file in parquet_manifest with valid foreign keys
    with test_env["db"].transaction() as conn:
        conn.execute(
            """
            INSERT INTO parquet_manifest (
                id, organization_id, import_id, partition_date, file_path,
                checksum_sha256, row_count, status
            ) VALUES ('ghost_man', ?, ?, '2026-11', 'organizations/ghost/file.parquet',
                      'fake_sha', 10, 'ACTIVE');
            """,
            (seed["org_id"], seed["import_id"]),
        )

    with pytest.raises(BackupError, match=r"(?i)active lakehouse parquet file missing"):
        backup_mgr.create_backup()

    # Verify no partial or temporary backup directory exists in backup_dir
    tmp_dirs = list(backup_dir.glob(".tmp_*"))
    assert len(tmp_dirs) == 0, "Ephemeral staging directories must be purged on failure"
    completed_backups = list(backup_dir.glob("backup_*"))
    assert len(completed_backups) == 0, "Failed backup must not leave a completed backup directory"


def test_negative_drill_live_directory_overwrite_guard(test_env: dict[str, Any]) -> None:
    """NEGATIVE DRILL: Verify restore fails closed if destination matches live data root."""
    _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]
    data_dir: Path = test_env["data_dir"]

    snapshot = backup_mgr.create_backup()
    assert snapshot.backup_dir_path is not None

    # Attempt restore directly onto active live data root
    with pytest.raises(BackupRestoreError, match="cannot be the active live data directory"):
        BackupManager.restore_backup(
            backup_path=snapshot.backup_dir_path,
            target_data_dir=data_dir,
            live_data_dir=data_dir,
        )


def test_negative_drill_path_traversal_rejection(test_env: dict[str, Any]) -> None:
    """NEGATIVE DRILL: Verify manifest path traversal attacks are rejected."""
    _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]

    snapshot = backup_mgr.create_backup()
    assert snapshot.backup_dir_path is not None

    manifest_path = snapshot.backup_dir_path / "backup_manifest.json"
    with manifest_path.open("r", encoding="utf-8") as f:
        manifest = json.load(f)

    # Inject path traversal file entry
    manifest["files"].append(
        {
            "relative_path": "../../etc/shadow",
            "checksum_sha256": "fake_sha",
            "size_bytes": 100,
            "file_category": "malicious",
        }
    )
    with manifest_path.open("w", encoding="utf-8") as f:
        json.dump(manifest, f)

    v_report = BackupManager.verify_backup(snapshot.backup_dir_path)
    assert v_report.is_valid is False
    assert any("traversal" in err.lower() for err in v_report.errors)


def test_negative_drill_quiesce_timeout(test_env: dict[str, Any]) -> None:
    """NEGATIVE DRILL: Verify coordinator barrier timeout fails closed without data damage."""
    backup_mgr: BackupManager = test_env["backup_mgr"]
    barrier: CoordinatorBarrier = test_env["barrier"]

    held_event = threading.Event()
    release_event = threading.Event()

    def blocking_committer() -> None:
        with barrier.commit_barrier():
            held_event.set()
            release_event.wait(timeout=2.0)

    t = threading.Thread(target=blocking_committer)
    t.start()
    assert held_event.wait(timeout=1.0)

    try:
        with pytest.raises(BackupQuiesceTimeoutError, match="timed out"):
            backup_mgr.create_backup(quiesce_timeout=0.1)
    finally:
        release_event.set()
        t.join(timeout=1.0)


def test_workstream_f_backup_runner_cli(test_env: dict[str, Any]) -> None:
    """WORKSTREAM F: Test CLI backup runner (create, verify, restore, exit codes)."""
    seed = _seed_sample_tenant_data(test_env)
    data_dir: Path = test_env["data_dir"]
    backup_dir: Path = test_env["backup_dir"]
    tmp_path: Path = test_env["tmp_path"]

    # 1. CLI create
    proc_create = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "create",
            "--data-dir",
            str(data_dir),
            "--backup-dir",
            str(backup_dir),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_create.returncode == 0
    create_out = json.loads(proc_create.stdout)
    assert create_out["success"] is True

    backups = list(backup_dir.glob("backup_*"))
    assert len(backups) == 1
    backup_package = backups[0]

    # 2. CLI verify
    proc_verify = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "verify",
            "--backup-path",
            str(backup_package),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_verify.returncode == 0
    verify_out = json.loads(proc_verify.stdout)
    assert verify_out["is_valid"] is True

    # 3. CLI restore
    restore_target = tmp_path / "cli_restored_vault"
    proc_restore = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "restore",
            "--backup-path",
            str(backup_package),
            "--target-dir",
            str(restore_target),
            "--live-data-dir",
            str(data_dir),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_restore.returncode == 0
    restore_out = json.loads(proc_restore.stdout)
    assert restore_out["success"] is True
    assert (restore_target / "veltrix.db").is_file()
    assert (restore_target / seed["committed_chunk"].relative_path).is_file()

    # 4. CLI negative test: verify non-existent backup
    proc_bad = subprocess.run(
        [
            sys.executable,
            str(CLI_SCRIPT),
            "verify",
            "--backup-path",
            str(tmp_path / "non_existent"),
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_bad.returncode == 1


def test_parquet_completeness_policy_historical_and_orphaned_files(
    test_env: dict[str, Any],
) -> None:
    """SECTION 3: Test policy for historical and orphaned unmanifested Parquet files."""
    seed = _seed_sample_tenant_data(test_env)
    db: DatabaseManager = test_env["db"]
    writer: ParquetLakehouseWriter = test_env["writer"]
    backup_mgr: BackupManager = test_env["backup_mgr"]
    data_dir: Path = test_env["data_dir"]
    tmp_path: Path = test_env["tmp_path"]
    org_id = seed["org_id"]

    # 1. Add a HISTORICAL partition registered in parquet_manifest
    now = datetime(2026, 10, 15, 10, 0, 0, tzinfo=UTC)
    hist_row = {
        "BilledCost": Decimal("100.000000"),
        "BillingAccountId": "ibm-acct-123",
        "BillingAccountName": "Historical Account",
        "BillingCurrency": "USD",
        "BillingPeriodStart": now,
        "BillingPeriodEnd": now,
        "ChargeCategory": "Usage",
        "ChargeClass": None,
        "ChargeDescription": "Historical Server",
        "ChargeFrequency": "Usage-Based",
        "ChargePeriodStart": now,
        "ChargePeriodEnd": now,
        "CommitmentDiscountId": None,
        "CommitmentDiscountName": None,
        "ContractedCost": Decimal("100.000000"),
        "ContractedUnitPrice": Decimal("0.348000000000"),
        "EffectiveCost": Decimal("100.000000"),
        "InvoiceIssuerName": "IBM Cloud",
        "ListCost": Decimal("100.000000"),
        "ListUnitPrice": Decimal("0.348000000000"),
        "PricingCategory": "Standard",
        "PricingQuantity": Decimal("300.00000000"),
        "PricingUnit": "Hour",
        "ProviderName": "IBM Cloud",
        "PublisherName": "IBM",
        "RegionId": "us-south",
        "RegionName": "Dallas",
        "ResourceId": "crn:v1:bluemix:public:is:us-south:instance-hist",
        "ResourceName": "hist-server",
        "ResourceType": "ibm_is_instance",
        "ServiceCategory": "Compute",
        "ServiceName": "Virtual Server",
        "SkuId": "sku-hist",
        "SubAccountId": "sub-101",
        "SubAccountName": "FinOps-Prod",
        "Tags": {"env": "archived"},
        "UsageQuantity": Decimal("300.00000000"),
        "UsageUnit": "Hour",
        "x_DiscountId": None,
        "x_DiscountQuantity": None,
        "x_OfferId": None,
        "x_BillingUnitId": None,
        "ProviderExtensions": None,
        "IngestionId": "imp_hist",
        "RowChecksum": "chk-hist-01",
        "RowId": "row-hist-01",
    }
    arrow_hist = rows_to_arrow_table([hist_row])
    staging_file, _, _ = writer.write_staged_parquet(arrow_hist, org_id, seed["import_id"])
    hist_chunk = writer.commit_staged_parquet(
        staging_path=staging_file,
        organization_id=org_id,
        import_id=seed["import_id"],
        year=2026,
        month=10,
        row_count=1,
        billed_cost_sum=Decimal("100.000000"),
        effective_cost_sum=Decimal("100.000000"),
    )
    # Mark entry as HISTORICAL in parquet_manifest
    with db.transaction() as conn:
        conn.execute(
            "UPDATE parquet_manifest SET status = 'HISTORICAL' WHERE file_path = ?;",
            (hist_chunk.relative_path,),
        )

    # 2. Add an ORPHANED unmanifested Parquet file directly on disk
    orphan_dir = (
        data_dir / "organizations" / org_id / "parquet" / "billing" / "year=2026" / "month=09"
    )
    orphan_dir.mkdir(parents=True, exist_ok=True)
    orphan_file = orphan_dir / "part-orphan-unmanifested.parquet"
    pq.write_table(arrow_hist, orphan_file, compression="SNAPPY")
    assert orphan_file.is_file()

    # 3. Create backup and verify completeness
    snapshot = backup_mgr.create_backup()
    assert snapshot.backup_dir_path is not None

    manifest_path = snapshot.backup_dir_path / "backup_manifest.json"
    with manifest_path.open("r", encoding="utf-8") as f:
        manifest = json.load(f)

    categories = {f["relative_path"]: f["file_category"] for f in manifest["files"]}
    # Active partition
    assert categories[seed["committed_chunk"].relative_path] == "parquet_partition"
    # Historical partition
    assert categories[hist_chunk.relative_path] == "historical_parquet"
    # Orphaned partition
    orphan_rel = str(orphan_file.relative_to(data_dir)).replace("\\", "/")
    assert categories[orphan_rel] == "orphaned_parquet"

    # 4. Verify and restore
    v_report = BackupManager.verify_backup(snapshot.backup_dir_path)
    assert v_report.is_valid is True

    recovery_dir = tmp_path / "completeness_recovery_target"
    r_report = BackupManager.restore_backup(
        backup_path=snapshot.backup_dir_path,
        target_data_dir=recovery_dir,
        live_data_dir=data_dir,
    )
    assert r_report.success is True
    # All 3 Parquet files physically restored
    assert (recovery_dir / seed["committed_chunk"].relative_path).is_file()
    assert (recovery_dir / hist_chunk.relative_path).is_file()
    assert (recovery_dir / orphan_rel).is_file()


def test_destination_guard_default_live_directory_rejection(test_env: dict[str, Any]) -> None:
    """SECTION 1: Test destination guard rejects default live data directory even if omitted."""
    _seed_sample_tenant_data(test_env)
    backup_mgr: BackupManager = test_env["backup_mgr"]

    snapshot = backup_mgr.create_backup()
    assert snapshot.backup_dir_path is not None

    # Call restore_backup targeting the process default "data" without passing live_data_dir
    default_data_path = Path("data").resolve()
    with pytest.raises(BackupRestoreError, match="cannot be the active live data directory"):
        BackupManager.restore_backup(
            backup_path=snapshot.backup_dir_path,
            target_data_dir=default_data_path,
            live_data_dir=None,  # Omitted: must still protect default_live
        )
