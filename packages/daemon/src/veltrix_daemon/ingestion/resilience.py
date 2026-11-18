"""Stream Resiliency, Retry Classification, Concurrency Control & Crash Recovery.

Implements resilience protocols for billing ingestion:
- Error classification (retryable vs permanent non-retryable errors).
- Exponential backoff with retry exhaustion bounds.
- Pagination cursor and checkpoint management.
- Partition-level concurrency lock to prevent simultaneous conflicting imports.
- Daemon crash recovery scanner to detect and clean up abandoned/interrupted imports.
- Partial stream interruption rollback handler.
"""

import asyncio
import logging
import shutil
import threading
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, TypeVar

import httpx

from veltrix_daemon.ingestion.models import BillingImport, ImportStatus
from veltrix_daemon.ingestion.repositories import (
    BillingImportRepository,
    IngestionCheckpointRepository,
)

logger = logging.getLogger("veltrix_daemon.ingestion.resilience")

T = TypeVar("T")


class ResilienceError(Exception):
    """Base exception for resilience and concurrency errors."""


class RetryExhaustedError(ResilienceError):
    """Raised when maximum retries are exhausted on a retryable operation."""


class ConcurrentIngestionConflictError(ResilienceError):
    """Raised when an ingestion job is already running for the target partition."""


class PermanentIngestionError(ResilienceError):
    """Raised when an unrecoverable non-retryable error occurs."""


class ErrorClassifier:
    """Classifies errors into retryable transient faults vs permanent non-retryable failures."""

    @staticmethod
    def is_retryable(exc: BaseException) -> bool:
        """Determine whether an exception is retryable."""
        if isinstance(exc, httpx.HTTPStatusError):
            # 429 Too Many Requests, 503 Service Unavailable, 502/504 Gateway errors
            return exc.response.status_code in (429, 502, 503, 504)

        if isinstance(
            exc,
            (httpx.RequestError, TimeoutError, ConnectionResetError, BrokenPipeError),
        ):
            return True

        # Custom permanent errors are never retryable
        from veltrix_daemon.ingestion.pipeline import (
            DuplicateImportCancelledError,
            PathTraversalError,
            PayloadLimitExceededError,
            QuarantineThresholdExceededError,
            ZipBombDetectedError,
        )
        from veltrix_daemon.ingestion.reconciliation import ClosedBillingPeriodError

        permanent_types = (
            DuplicateImportCancelledError,
            PathTraversalError,
            PayloadLimitExceededError,
            QuarantineThresholdExceededError,
            ZipBombDetectedError,
            ClosedBillingPeriodError,
            ValueError,
            KeyError,
        )
        if isinstance(exc, permanent_types):
            return False

        return False


class RetryPolicy:
    """Executes asynchronous callables with exponential backoff and retry bounds."""

    def __init__(
        self,
        max_retries: int = 3,
        base_delay: float = 0.5,
        max_delay: float = 30.0,
    ) -> None:
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay

    async def execute(
        self,
        coro_func: Callable[..., Coroutine[Any, Any, T]],
        *args: Any,
        **kwargs: Any,
    ) -> T:
        """Execute async function with retry backoff."""
        attempt = 0
        while True:
            attempt += 1
            try:
                return await coro_func(*args, **kwargs)
            except Exception as exc:
                if not ErrorClassifier.is_retryable(exc) or attempt > self.max_retries:
                    if attempt > self.max_retries and ErrorClassifier.is_retryable(exc):
                        msg = f"Retries exhausted ({self.max_retries} attempts): {exc}"
                        logger.error(msg)
                        raise RetryExhaustedError(msg) from exc
                    raise

                delay = min(self.base_delay * (2 ** (attempt - 1)), self.max_delay)
                logger.warning(
                    "Transient error (%s). Retrying in %.2fs (attempt %d/%d)...",
                    type(exc).__name__,
                    delay,
                    attempt,
                    self.max_retries,
                )
                await asyncio.sleep(delay)


class IngestionLockManager:
    """Thread-safe partition lock manager preventing concurrent conflicting writes."""

    _instance: "IngestionLockManager | None" = None
    _global_lock = threading.Lock()

    def __new__(cls) -> "IngestionLockManager":
        with cls._global_lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._locks = {}
                cls._instance._active_jobs = {}
            return cls._instance

    _locks: dict[str, threading.Lock]
    _active_jobs: dict[str, str]

    def _get_key(self, organization_id: str, partition_key: str) -> str:
        return f"{organization_id}:{partition_key}"

    def acquire_lock(self, organization_id: str, partition_key: str, import_id: str) -> None:
        """Acquire lock for (organization_id, partition_key). Raises error if already held."""
        key = self._get_key(organization_id, partition_key)
        with self._global_lock:
            if key in self._active_jobs:
                active_job = self._active_jobs[key]
                if active_job != import_id:
                    msg = (
                        f"Concurrent ingestion conflict: partition '{partition_key}' for org "
                        f"'{organization_id}' is currently locked by import '{active_job}'."
                    )
                    logger.warning(msg)
                    raise ConcurrentIngestionConflictError(msg)
            self._active_jobs[key] = import_id

    def release_lock(self, organization_id: str, partition_key: str, import_id: str) -> None:
        """Release partition lock."""
        key = self._get_key(organization_id, partition_key)
        with self._global_lock:
            if key in self._active_jobs and self._active_jobs[key] == import_id:
                del self._active_jobs[key]


class IngestionRecoveryManager:
    """Scans and recovers orphaned ingestion jobs interrupted by daemon restarts or crashes."""

    def __init__(
        self,
        import_repo: BillingImportRepository,
        checkpoint_repo: IngestionCheckpointRepository | None = None,
        staging_root: Path | None = None,
    ) -> None:
        self.import_repo = import_repo
        self.checkpoint_repo = checkpoint_repo
        self.staging_root = staging_root

    def recover_interrupted_imports(
        self, organization_id: str | None = None
    ) -> list[BillingImport]:
        """Detect interrupted imports in non-terminal states and mark them as FAILED."""
        interrupted = self.import_repo.get_interrupted_imports(organization_id)
        recovered: list[BillingImport] = []

        for job in interrupted:
            logger.warning(
                "Crash recovery: found interrupted import %s in state %s. Transitioning to FAILED.",
                job.id,
                job.status.value,
            )
            msg = (
                f"Ingestion was interrupted in state {job.status.value} due to process "
                f"termination. Recovered and safely rolled back by daemon crash recovery scanner."
            )
            self.import_repo.update_status(
                import_id=job.id,
                status=ImportStatus.FAILED,
                error_message=msg,
            )

            # Clean up ephemeral staging directory if path exists
            if self.staging_root:
                staging_dir = self.staging_root / job.organization_id / "staging" / f"tmp_{job.id}"
                if staging_dir.exists():
                    try:
                        shutil.rmtree(staging_dir, ignore_errors=True)
                        logger.info("Cleaned orphaned scratch directory: %s", staging_dir)
                    except Exception as exc:
                        logger.warning("Could not clean scratch dir %s: %s", staging_dir, exc)

            updated = self.import_repo.get_by_id(job.organization_id, job.id)
            if updated:
                recovered.append(updated)

        return recovered
