"""Unit Tests for Stream Resiliency, Retry Classification, Concurrency & Recovery.

Verifies:
- Error classification (retryable transient vs permanent unrecoverable errors).
- Retry policy with exponential backoff and retry exhaustion bounds.
- Pagination cursor and checkpoint management.
- Partition-level concurrency lock against racing ingestion runs.
- Daemon crash recovery scanner for orphaned in-flight jobs.
"""

from pathlib import Path
from typing import Any

import httpx
import pytest

from veltrix_daemon.ingestion.ibm_client import IBMCloudClient
from veltrix_daemon.ingestion.models import ImportStatus, SourceType
from veltrix_daemon.ingestion.pipeline import (
    DuplicateImportCancelledError,
    PathTraversalError,
    PayloadLimitExceededError,
    ZipBombDetectedError,
)
from veltrix_daemon.ingestion.reconciliation import ClosedBillingPeriodError
from veltrix_daemon.ingestion.repositories import (
    BillingImportRepository,
    IngestionCheckpointRepository,
)
from veltrix_daemon.ingestion.resilience import (
    ConcurrentIngestionConflictError,
    ErrorClassifier,
    IngestionLockManager,
    IngestionRecoveryManager,
    RetryExhaustedError,
    RetryPolicy,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


def test_error_classifier_retryable_vs_permanent() -> None:
    """Verify accurate classification of transient vs permanent errors."""
    # Retryable errors
    dummy_req = httpx.Request("GET", "https://billing.cloud.ibm.com/v4/accounts/test")
    status_429 = httpx.HTTPStatusError(
        "Rate Limit", request=dummy_req, response=httpx.Response(429, request=dummy_req)
    )
    status_503 = httpx.HTTPStatusError(
        "Unavailable", request=dummy_req, response=httpx.Response(503, request=dummy_req)
    )
    net_err = httpx.RequestError("Socket timeout", request=dummy_req)

    assert ErrorClassifier.is_retryable(status_429) is True
    assert ErrorClassifier.is_retryable(status_503) is True
    assert ErrorClassifier.is_retryable(net_err) is True
    assert ErrorClassifier.is_retryable(TimeoutError("Timeout")) is True
    assert ErrorClassifier.is_retryable(ConnectionResetError("Reset")) is True

    # Permanent non-retryable errors
    status_400 = httpx.HTTPStatusError(
        "Bad Request", request=dummy_req, response=httpx.Response(400, request=dummy_req)
    )
    status_401 = httpx.HTTPStatusError(
        "Unauthorized", request=dummy_req, response=httpx.Response(401, request=dummy_req)
    )
    status_404 = httpx.HTTPStatusError(
        "Not Found", request=dummy_req, response=httpx.Response(404, request=dummy_req)
    )

    assert ErrorClassifier.is_retryable(status_400) is False
    assert ErrorClassifier.is_retryable(status_401) is False
    assert ErrorClassifier.is_retryable(status_404) is False
    assert ErrorClassifier.is_retryable(DuplicateImportCancelledError("Duplicate")) is False
    assert ErrorClassifier.is_retryable(PathTraversalError("Traversal")) is False
    assert ErrorClassifier.is_retryable(PayloadLimitExceededError("Too large")) is False
    assert ErrorClassifier.is_retryable(ZipBombDetectedError("Zip bomb")) is False
    assert ErrorClassifier.is_retryable(ClosedBillingPeriodError("Period closed")) is False


@pytest.mark.asyncio
async def test_retry_policy_success_after_transient_failure() -> None:
    """Retry policy succeeds when a transient error resolves within max_retries."""
    policy = RetryPolicy(max_retries=3, base_delay=0.01)
    call_count = 0

    async def flaky_operation() -> str:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise ConnectionResetError("Transient network drop")
        return "success"

    result = await policy.execute(flaky_operation)
    assert result == "success"
    assert call_count == 3


@pytest.mark.asyncio
async def test_retry_policy_exhaustion() -> None:
    """Retry policy raises RetryExhaustedError when max retries are exceeded."""
    policy = RetryPolicy(max_retries=2, base_delay=0.01)

    async def persistently_failing() -> None:
        raise TimeoutError("Persistent connection failure")

    with pytest.raises(RetryExhaustedError, match="Retries exhausted"):
        await policy.execute(persistently_failing)


@pytest.mark.asyncio
async def test_retry_policy_fails_immediately_on_permanent_error() -> None:
    """Retry policy fails fast without retry on permanent errors."""
    policy = RetryPolicy(max_retries=3, base_delay=0.01)
    call_count = 0

    async def permanent_failure() -> None:
        nonlocal call_count
        call_count += 1
        raise PathTraversalError("Invalid filename")

    with pytest.raises(PathTraversalError):
        await policy.execute(permanent_failure)

    assert call_count == 1


def test_ingestion_lock_manager_concurrency_mutex() -> None:
    """Lock manager blocks concurrent operations on the same partition."""
    lock_mgr = IngestionLockManager()
    org_id = "org_alpha"
    partition = "2026-11"

    # Job 1 acquires lock
    lock_mgr.acquire_lock(org_id, partition, "job_01")

    # Job 2 attempts to acquire lock for the same partition -> raises error
    with pytest.raises(ConcurrentIngestionConflictError, match="Concurrent ingestion conflict"):
        lock_mgr.acquire_lock(org_id, partition, "job_02")

    # Job 1 on another partition succeeds
    lock_mgr.acquire_lock(org_id, "2026-12", "job_01")
    lock_mgr.release_lock(org_id, "2026-12", "job_01")

    # Job 1 releases lock
    lock_mgr.release_lock(org_id, partition, "job_01")

    # Now Job 2 can acquire
    lock_mgr.acquire_lock(org_id, partition, "job_02")
    lock_mgr.release_lock(org_id, partition, "job_02")


def test_checkpoint_repository_lifecycle(tmp_path: Path) -> None:
    """Verify persisting, retrieving, updating, and deleting pagination checkpoints."""
    db = DatabaseManager(tmp_path / "ckpt.db")
    run_migrations(db)

    org_id = "org_ckpt_test"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Org", "org-ckpt"),
        )
        conn.execute(
            """
            INSERT INTO billing_imports (
                id, organization_id, source_type, file_name, file_sha256
            ) VALUES ('imp_ckpt', ?, 'FOCUS_1_2', 'test.csv', 'sha_ckpt');
            """,
            (org_id,),
        )

    repo = IngestionCheckpointRepository(db)

    # Save checkpoint
    ckpt = repo.save_checkpoint(
        organization_id=org_id,
        import_id="imp_ckpt",
        cursor="/v4/accounts/test/resource_instances/usage/2026-11?page=2",
        page_index=1,
        records_processed=200,
        state_data='{"token": "xyz"}',
    )
    assert ckpt.page_index == 1
    assert ckpt.records_processed == 200

    # Retrieve checkpoint
    retrieved = repo.get_checkpoint(org_id, "imp_ckpt")
    assert retrieved is not None
    assert retrieved.page_index == 1

    # Update checkpoint
    updated = repo.save_checkpoint(
        organization_id=org_id,
        import_id="imp_ckpt",
        cursor="/v4/accounts/test/resource_instances/usage/2026-11?page=3",
        page_index=2,
        records_processed=400,
    )
    assert updated.page_index == 2
    assert updated.records_processed == 400

    # Delete checkpoint
    deleted = repo.delete_checkpoint(org_id, "imp_ckpt")
    assert deleted is True
    assert repo.get_checkpoint(org_id, "imp_ckpt") is None


def test_crash_recovery_scanner_recovers_interrupted_jobs(tmp_path: Path) -> None:
    """Verify crash recovery scanner detects abandoned jobs and transitions to FAILED."""
    db = DatabaseManager(tmp_path / "recovery.db")
    run_migrations(db)

    org_id = "org_recov"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Org", "org-recov"),
        )

    import_repo = BillingImportRepository(db)
    checkpoint_repo = IngestionCheckpointRepository(db)

    # Create mock jobs in various states
    # Job 1: In RECEIVED (interrupted)
    job1 = import_repo.create(org_id, SourceType.FOCUS_1_2, "file1.csv", "sha1")
    # Job 2: In STAGING (interrupted)
    job2 = import_repo.create(org_id, SourceType.FOCUS_1_2, "file2.csv", "sha2")
    import_repo.update_status(job2.id, ImportStatus.STAGING)
    # Job 3: Already COMPLETED (not interrupted)
    job3 = import_repo.create(org_id, SourceType.FOCUS_1_2, "file3.csv", "sha3")
    import_repo.update_status(job3.id, ImportStatus.COMPLETED)

    # Create scratch folder for job 2 to test scratch cleanup
    scratch_root = tmp_path / "organizations"
    staging_dir = scratch_root / org_id / "staging" / f"tmp_{job2.id}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    (staging_dir / "temp_part.parquet").write_bytes(b"temp")
    assert staging_dir.exists()

    recovery_mgr = IngestionRecoveryManager(
        import_repo=import_repo,
        checkpoint_repo=checkpoint_repo,
        staging_root=scratch_root,
    )

    recovered = recovery_mgr.recover_interrupted_imports(org_id)
    recovered_ids = {r.id for r in recovered}

    assert job1.id in recovered_ids
    assert job2.id in recovered_ids
    assert job3.id not in recovered_ids

    # Check updated statuses
    updated1 = import_repo.get_by_id(org_id, job1.id)
    assert updated1 is not None and updated1.status == ImportStatus.FAILED

    updated2 = import_repo.get_by_id(org_id, job2.id)
    assert updated2 is not None and updated2.status == ImportStatus.FAILED

    # Staging scratch folder must be purged
    assert not staging_dir.exists()


@pytest.mark.asyncio
async def test_ibm_client_paginated_checkpoint_callback() -> None:
    """Verify IBMCloudClient invokes checkpoint callback during paginated stream."""
    checkpoints: list[tuple[str, int, int]] = []

    def on_checkpoint(cursor: str, page: int, count: int) -> None:
        checkpoints.append((cursor, page, count))

    # Mock paginated response
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        body: dict[str, Any]
        if "page=2" in url:
            body = {
                "resources": [{"id": "inst_02"}],
                "next": None,
            }
        else:
            body = {
                "resources": [{"id": "inst_01"}],
                "next": {"href": "/v4/accounts/acc1/resource_instances/usage/2026-11?page=2"},
            }
        return httpx.Response(200, json=body)

    client = IBMCloudClient(
        api_key="mock_key",
        transport=httpx.MockTransport(handler),
    )

    resources = await client.get_resource_instance_usage(
        account_id="acc1",
        month="2026-11",
        on_page_checkpoint=on_checkpoint,
    )

    assert len(resources) == 2
    assert len(checkpoints) == 2
    assert checkpoints[0][1] == 1  # page 1
    assert checkpoints[1][1] == 2  # page 2
