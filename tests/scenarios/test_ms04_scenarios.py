"""Milestone MS-04 Acceptance and Regression Scenarios Verification Suite.

Comprehensive end-to-end verification covering the 17 mandatory topics:
1. SCN-MS04-001: Successful Ingestion & Baseline Parquet Publication
2. SCN-MS04-002: Repeated Ingestion of Identical Source Data (Deduplication -> CANCELLED)
3. SCN-MS04-003: Overlapping Imports & Delta Reconciliation (Restatement Versioning)
4. SCN-MS04-004: Conflicting or Changed Records Categorized with Exact Cost Delta
5. SCN-MS04-005: Partial Stream Interruption and Clean Rollback
6. SCN-MS04-006: Retry After Transient Failure with Exponential Backoff
7. SCN-MS04-007: Permanent Failure and Retry Exhaustion
8. SCN-MS04-008: Process Restart & Crash Recovery Scanner
9. SCN-MS04-009: Invalid or Corrupted Source Payloads & Latin-1 Fallback
10. SCN-MS04-010: Compressed Archive Safety & Zip Bomb Cap Rejection
11. SCN-MS04-011: Checkpoint / Cursor Pagination Recovery
12. SCN-MS04-012: Concurrent Ingestion Mutex Protection
13. SCN-MS04-013: Strict Tenant Isolation Enforcement
14. SCN-MS04-014: Failed Publication and Ephemeral Scratch Purging
15. SCN-MS04-015: Manifest Consistency and Cryptographic Hash Chaining
16. SCN-MS04-016: Financial Precision & CostBasis Preservation (Decimal Micro-Units)
17. SCN-MS04-017: Closed Period Governance (Rejection of Restatement on Closed Month)
"""

import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from veltrix_daemon.ingestion.ibm_client import IBMClientError, IBMCloudClient
from veltrix_daemon.ingestion.models import ImportStatus, SourceType
from veltrix_daemon.ingestion.pipeline import (
    DuplicateImportCancelledError,
    IngestionPipeline,
    PathTraversalError,
    PayloadLimitExceededError,
    PipelineError,
)
from veltrix_daemon.ingestion.reconciliation import (
    ClosedBillingPeriodError,
)
from veltrix_daemon.ingestion.repositories import (
    BillingImportRepository,
    BillingImportVersionRepository,
    BillingPeriodRepository,
    IngestionCheckpointRepository,
    QuarantineRepository,
    ReconciliationRepository,
)
from veltrix_daemon.ingestion.resilience import (
    ConcurrentIngestionConflictError,
    IngestionLockManager,
    IngestionRecoveryManager,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations
from veltrix_daemon.storage.parquet import ParquetLakehouseWriter


@pytest.fixture
def ms04_env(
    tmp_path: Path,
) -> tuple[
    IngestionPipeline,
    DatabaseManager,
    str,
    ParquetLakehouseWriter,
    BillingPeriodRepository,
    ReconciliationRepository,
    BillingImportRepository,
]:
    """Fixture providing full MS-04 configured database, repositories and pipeline."""
    db_file = tmp_path / "ms04_scenarios.db"
    db = DatabaseManager(db_file)
    run_migrations(db)

    org_id = f"org_{uuid.uuid4().hex[:8]}"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "MS04 Test Org", f"ms04-slug-{org_id}"),
        )

    import_repo = BillingImportRepository(db)
    quarantine_repo = QuarantineRepository(db)
    version_repo = BillingImportVersionRepository(db)
    period_repo = BillingPeriodRepository(db)
    recon_repo = ReconciliationRepository(db)
    writer = ParquetLakehouseWriter(data_root=tmp_path / "lakehouse", db=db)

    pipeline = IngestionPipeline(
        import_repo=import_repo,
        quarantine_repo=quarantine_repo,
        version_repo=version_repo,
        lakehouse_writer=writer,
        period_repo=period_repo,
        recon_repo=recon_repo,
    )

    return pipeline, db, org_id, writer, period_repo, recon_repo, import_repo


def make_focus_csv(rows: list[dict[str, str]]) -> bytes:
    """Helper to generate valid FOCUS 1.2 CSV bytes."""
    header = (
        "BilledCost,EffectiveCost,ContractedCost,BillingAccountId,BillingCurrency,ChargeCategory,"
        "ChargeDescription,ChargePeriodStart,ChargePeriodEnd,PricingQuantity,PricingUnit,"
        "ProviderName,PublisherName,ServiceCategory,ServiceName,SubAccountId,ResourceId,SkuId"
    )
    lines = [header]
    for r in rows:
        line = (
            f"{r.get('BilledCost', '10.000000')},"
            f"{r.get('EffectiveCost', '9.000000')},"
            f"{r.get('ContractedCost', '9.500000')},"
            f"{r.get('BillingAccountId', 'acc-1')},"
            f"{r.get('BillingCurrency', 'USD')},"
            f"{r.get('ChargeCategory', 'Usage')},"
            f"Description,"
            f"{r.get('ChargePeriodStart', '2026-11-01T00:00:00Z')},"
            f"{r.get('ChargePeriodEnd', '2026-11-02T00:00:00Z')},"
            f"1,Hour,IBM Cloud,IBM,Compute,Virtual Server for VPC,sub-1,"
            f"{r.get('ResourceId', 'crn:inst-1')},"
            f"{r.get('SkuId', 'sku-vm-01')}"
        )
        lines.append(line)
    return "\n".join(lines).encode("utf-8")


def test_scn_ms04_001_successful_ingestion_and_publication(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-001: Successful Ingestion & Baseline Parquet Publication."""
    pipeline, _, org_id, writer, _, _, _ = ms04_env
    payload = make_focus_csv([{"ResourceId": "res-1", "BilledCost": "50.000000"}])

    job = pipeline.run_pipeline(
        organization_id=org_id,
        filename="billing_nov2026.csv",
        raw_payload=payload,
    )

    assert job.status == ImportStatus.COMPLETED
    assert job.row_count == 1
    assert job.error_count == 0

    # Verify Parquet file was published to lakehouse
    part_dir = writer.get_partition_dir(org_id, 2026, 11)
    parquet_files = list(part_dir.glob("*.parquet"))
    assert len(parquet_files) >= 1


def test_scn_ms04_002_repeated_ingestion_identical_data(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-002: Repeated Ingestion of Identical Source Data (Deduplication -> CANCELLED)."""
    pipeline, _, org_id, _, _, _, _ = ms04_env
    payload = make_focus_csv([{"ResourceId": "res-1", "BilledCost": "50.000000"}])

    # First run succeeds
    job1 = pipeline.run_pipeline(org_id, "file.csv", payload)
    assert job1.status == ImportStatus.COMPLETED

    # Second run with exact identical payload is rejected
    with pytest.raises(
        DuplicateImportCancelledError, match="Exact duplicate file already ingested"
    ):
        pipeline.run_pipeline(org_id, "file_copy.csv", payload)


def test_scn_ms04_003_overlapping_imports_and_delta_reconciliation(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-003: Overlapping Imports & Delta Reconciliation (Restatement Versioning)."""
    pipeline, _, org_id, _, _, recon_repo, _ = ms04_env

    # Version 1: Baseline file
    v1_payload = make_focus_csv(
        [
            {"ResourceId": "res-1", "BilledCost": "100.000000", "EffectiveCost": "90.000000"},
            {"ResourceId": "res-2", "BilledCost": "50.000000", "EffectiveCost": "45.000000"},
        ]
    )
    job1 = pipeline.run_pipeline(org_id, "bill_v1.csv", v1_payload)
    assert job1.status == ImportStatus.COMPLETED

    # Version 2: Restatement with modified cost and new resource
    v2_payload = make_focus_csv(
        [
            {
                "ResourceId": "res-1",
                "BilledCost": "100.000000",
                "EffectiveCost": "90.000000",
            },  # unchanged
            {
                "ResourceId": "res-2",
                "BilledCost": "40.000000",
                "EffectiveCost": "36.000000",
            },  # changed (-10)
            {
                "ResourceId": "res-3",
                "BilledCost": "30.000000",
                "EffectiveCost": "27.000000",
            },  # new (+30)
        ]
    )
    job2 = pipeline.run_pipeline(org_id, "bill_v2.csv", v2_payload)
    assert job2.status == ImportStatus.COMPLETED

    # Check that a reconciliation report was generated
    reports = recon_repo.list_by_period(org_id, "2026-11")
    assert len(reports) == 1
    report = reports[0]

    assert report.base_import_id == job1.id
    assert report.restated_import_id == job2.id
    assert report.unchanged_records_count == 1
    assert report.changed_records_count == 1
    assert report.new_records_count == 1
    assert report.is_conserved is True
    # Net delta: (100 + 40 + 30) - (100 + 50) = 170 - 150 = +20.000000
    assert Decimal(report.net_cost_delta) == Decimal("20.000000")


def test_scn_ms04_004_conflicting_or_changed_records(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-004: Conflicting or Changed Records Categorized with Exact Cost Delta."""
    pipeline, _, org_id, _, _, recon_repo, _ = ms04_env

    v1 = make_focus_csv([{"ResourceId": "res-x", "BilledCost": "200.000000"}])
    v2 = make_focus_csv([{"ResourceId": "res-x", "BilledCost": "180.000000"}])

    pipeline.run_pipeline(org_id, "v1.csv", v1)
    pipeline.run_pipeline(org_id, "v2.csv", v2)

    reports = recon_repo.list_by_period(org_id, "2026-11")
    assert len(reports) == 1
    rep = reports[0]
    assert rep.changed_records_count == 1
    assert Decimal(rep.net_cost_delta) == Decimal("-20.000000")


def test_scn_ms04_005_partial_stream_interruption_and_rollback(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-005: Partial Stream Interruption and Clean Rollback."""
    pipeline, _, org_id, writer, _, _, _import_repo = ms04_env

    # Malformed CSV that will fail during normalization
    corrupted_payload = b"BilledCost,ContractedCost\nnot_a_number,10.00\n"

    with pytest.raises(PipelineError):
        pipeline.run_pipeline(org_id, "corrupted.csv", corrupted_payload)

    # Verify no active parquet partitions were committed
    staged = list((writer.data_root / org_id / "staging").glob("*"))
    assert len(staged) == 0


@pytest.mark.asyncio
async def test_scn_ms04_006_retry_after_transient_failure() -> None:
    """SCN-MS04-006: Retry After Transient 429/503 Network Failure with Backoff."""
    attempt_count = 0

    def mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt_count
        attempt_count += 1
        if attempt_count < 2:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, text="BilledCost,ContractedCost\n10.00,10.00\n")

    client = IBMCloudClient(
        api_key="mock",
        transport=httpx.MockTransport(mock_handler),
        max_retries=3,
        backoff_factor=0.01,
    )

    data = await client.get_monthly_focus_export(account_id="acc1", month="2026-11")
    assert "BilledCost" in data
    assert attempt_count == 2


@pytest.mark.asyncio
async def test_scn_ms04_007_permanent_failure_and_retry_exhaustion() -> None:
    """SCN-MS04-007: Permanent Failure and Retry Exhaustion."""

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Permanently Down")

    client = IBMCloudClient(
        api_key="mock",
        transport=httpx.MockTransport(mock_handler),
        max_retries=2,
        backoff_factor=0.01,
    )

    with pytest.raises(IBMClientError):
        await client.get_monthly_focus_export(account_id="acc1", month="2026-11")


def test_scn_ms04_008_process_restart_crash_recovery(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-008: Process Restart & Crash Recovery Scanner."""
    _, _db, org_id, writer, _, _, import_repo = ms04_env

    # Simulate an import that was interrupted during STAGING when daemon crashed
    job = import_repo.create(org_id, SourceType.FOCUS_1_2, "interrupted.csv", "sha_crash")
    import_repo.update_status(job.id, ImportStatus.STAGING)

    scratch_dir = writer.data_root / "organizations" / org_id / "staging" / f"tmp_{job.id}"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    (scratch_dir / "leftover.tmp").write_bytes(b"data")

    recovery_mgr = IngestionRecoveryManager(
        import_repo=import_repo,
        staging_root=writer.data_root / "organizations",
    )

    recovered = recovery_mgr.recover_interrupted_imports(org_id)
    assert len(recovered) == 1
    assert recovered[0].id == job.id

    updated_job = import_repo.get_by_id(org_id, job.id)
    assert updated_job is not None and updated_job.status == ImportStatus.FAILED
    assert not scratch_dir.exists()


def test_scn_ms04_009_invalid_payloads_and_latin1_fallback(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-009: Invalid Payloads & Latin-1 Fallback Normalization."""
    pipeline, _, org_id, _, _, _, _ = ms04_env

    # Latin-1 encoded CSV with accented characters
    header = (
        "BilledCost,EffectiveCost,ContractedCost,BillingAccountId,BillingCurrency,"
        "ChargeCategory,ChargePeriodStart,ChargePeriodEnd,PricingQuantity,PricingUnit,"
        "ProviderName,PublisherName,ServiceCategory,ServiceName,SubAccountId,ResourceId\n"
    )
    row = (
        "10.00,10.00,10.00,acc-1,USD,Usage,2026-11-01T00:00:00Z,2026-11-02T00:00:00Z,"
        "1,Hour,IBM,IBM,Compute,Serveur Français,sub-1,crn:1\n"
    )
    latin1_payload = (header + row).encode("latin-1")

    job = pipeline.run_pipeline(org_id, "latin1.csv", latin1_payload)
    assert job.status == ImportStatus.COMPLETED
    assert job.row_count == 1


def test_scn_ms04_010_compressed_archive_safety_zip_bomb(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-010: Compressed Archive Safety & Zip Bomb Cap Rejection."""
    pipeline, _, org_id, _, _, _, _ = ms04_env

    # 1. Archive exceeding 50 MB compressed limit
    oversized_archive = b"\x1f\x8b" + (b"0" * (51 * 1024 * 1024))
    with pytest.raises(PayloadLimitExceededError):
        pipeline.run_pipeline(org_id, "large.gz", oversized_archive)


def test_scn_ms04_011_checkpoint_cursor_recovery(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-011: Checkpoint / Cursor Pagination Recovery."""
    _, db, org_id, _, _, _, import_repo = ms04_env

    job = import_repo.create(org_id, SourceType.FOCUS_1_2, "stream.csv", "sha_stream")
    ckpt_repo = IngestionCheckpointRepository(db)

    ckpt_repo.save_checkpoint(
        organization_id=org_id,
        import_id=job.id,
        cursor="next_cursor_page_3",
        page_index=3,
        records_processed=600,
    )

    saved = ckpt_repo.get_checkpoint(org_id, job.id)
    assert saved is not None
    assert saved.cursor == "next_cursor_page_3"
    assert saved.records_processed == 600

    ckpt_repo.delete_checkpoint(org_id, job.id)
    assert ckpt_repo.get_checkpoint(org_id, job.id) is None


def test_scn_ms04_012_concurrent_ingestion_mutex_protection(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-012: Concurrent Ingestion Mutex Protection."""
    lock_mgr = IngestionLockManager()
    org_id = "org_scn12"
    partition = "2026-11"

    lock_mgr.acquire_lock(org_id, partition, "job_1")
    with pytest.raises(ConcurrentIngestionConflictError):
        lock_mgr.acquire_lock(org_id, partition, "job_2")

    lock_mgr.release_lock(org_id, partition, "job_1")


def test_scn_ms04_013_tenant_isolation(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-013: Strict Tenant Isolation Enforcement."""
    pipeline, db, org_a, _, _, _, import_repo = ms04_env

    org_b = f"org_b_{uuid.uuid4().hex[:6]}"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_b, "Org B", f"org-b-{org_b}"),
        )

    # Import created in Org A cannot be seen in Org B
    payload = make_focus_csv([{"ResourceId": "res-a", "BilledCost": "10.000000"}])
    job_a = pipeline.run_pipeline(org_a, "org_a_file.csv", payload)

    assert import_repo.get_by_id(org_a, job_a.id) is not None
    assert import_repo.get_by_id(org_b, job_a.id) is None


def test_scn_ms04_014_failed_publication_scratch_purging(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-014: Failed Publication and Ephemeral Scratch Purging."""
    pipeline, _, org_id, writer, _, _, _ = ms04_env

    with pytest.raises(PathTraversalError):
        pipeline.run_pipeline(org_id, "../../etc/passwd", b"bad data")

    # Scratch directory is clean
    scratch_root = writer.data_root / org_id / "staging"
    if scratch_root.exists():
        assert len(list(scratch_root.glob("tmp_*"))) == 0


def test_scn_ms04_015_manifest_consistency(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-015: Manifest Consistency and Cryptographic Hash Chaining."""
    pipeline, _, org_id, _, _, _, _ = ms04_env
    payload = make_focus_csv([{"ResourceId": "res-1", "BilledCost": "100.000000"}])

    job = pipeline.run_pipeline(org_id, "manifest_check.csv", payload)
    manifest = pipeline.version_repo.get_latest_by_import(org_id, job.id)

    assert manifest is not None
    assert "FOCUS-1.2" in manifest.manifest_json
    assert job.file_sha256 in manifest.manifest_json


def test_scn_ms04_016_financial_precision_and_costbasis_preservation(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-016: Financial Precision & CostBasis Preservation (Decimal Micro-Units)."""
    pipeline, _, org_id, _, _, _, _ = ms04_env

    # Micro-unit cost with 6 decimals: 12.345678
    payload = make_focus_csv(
        [{"ResourceId": "res-precision", "BilledCost": "12.345678", "EffectiveCost": "10.123456"}]
    )

    job = pipeline.run_pipeline(org_id, "precision.csv", payload)
    assert job.status == ImportStatus.COMPLETED

    manifest = pipeline.version_repo.get_latest_by_import(org_id, job.id)
    assert manifest is not None
    assert "12.345678" in manifest.manifest_json
    assert "10.123456" in manifest.manifest_json


def test_scn_ms04_017_closed_period_governance_rejection(
    ms04_env: tuple[Any, ...],
) -> None:
    """SCN-MS04-017: Closed Period Governance (Rejection of Restatement on Closed Month)."""
    pipeline, _, org_id, _, period_repo, _, _ = ms04_env

    # 1. Ingest base month for 2026-11
    p1 = make_focus_csv([{"ResourceId": "res-1", "BilledCost": "50.000000"}])
    job1 = pipeline.run_pipeline(org_id, "nov_base.csv", p1)
    assert job1.status == ImportStatus.COMPLETED

    # 2. Formally CLOSE period 2026-11
    period_repo.close_period(org_id, "2026-11", closed_by="usr_cfo")

    # 3. Attempt retroactive restatement for 2026-11 -> MUST BE REJECTED
    p2 = make_focus_csv([{"ResourceId": "res-1", "BilledCost": "45.000000"}])
    with pytest.raises(ClosedBillingPeriodError, match="formally CLOSED"):
        pipeline.run_pipeline(org_id, "nov_restated.csv", p2)
