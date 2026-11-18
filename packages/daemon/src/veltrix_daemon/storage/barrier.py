"""Platform-wide Coordinator Barrier for Veltrix.

Coordinates all persistent writers (SQLite write transactions and Parquet lakehouse
file commits) with BackupManager snapshots.

Guarantees:
- Reentrant on the same thread to prevent deadlocks when a writer nests transactions.
- Zero-race worker registration: commit slot acquisition is strictly checked under mutex.
- Non-blocking read operations (WAL read queries bypass the commit barrier).
- Safe timeout handling: timed-out backup acquisitions fail closed and unblock committers.
- Failure resilience: exceptions in writers or backup snapshots always release barriers.
"""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager

logger = logging.getLogger("veltrix_daemon.storage.barrier")

# Context-local reentrancy depth ensuring strict isolation across threads and async tasks
_reentrancy_depth: contextvars.ContextVar[int] = contextvars.ContextVar(
    "coordinator_barrier_reentrancy_depth", default=0
)


class BackupError(Exception):
    """Base exception for backup and storage synchronization failures."""


class BackupQuiesceTimeoutError(BackupError):
    """Raised when coordinator barrier acquisition exceeds the safety ceiling."""


CoordinatorBarrierTimeoutError = BackupQuiesceTimeoutError


class CoordinatorBarrier:
    """Thread-safe synchronization barrier coordinating persistent writers and backups.

    Workers (SQLite write transactions and Parquet lakehouse commits) acquire a shared
    commit slot before mutating persistent state.

    The backup engine acquires an exclusive barrier to pause persistent writes during
    the SQLite VACUUM INTO and physical lakehouse file replication window.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._quiesced_event = threading.Event()
        self._quiesced_event.set()  # Set means NOT quiesced (mutations allowed)
        self._active_committers = 0
        self._committers_zero_cond = threading.Condition(self._lock)
        self._is_quiesced = False

    @property
    def is_quiesced(self) -> bool:
        """Return True if the backup barrier is currently held."""
        return self._is_quiesced

    @property
    def active_committers(self) -> int:
        """Return the number of currently active committers."""
        with self._lock:
            return self._active_committers

    @contextmanager
    def commit_barrier(self) -> Generator[None, None, None]:
        """Worker context manager to register an active persistent mutation.

        Blocks while a backup quiesce barrier is active. Supports context-local
        reentrancy to prevent deadlocks when a caller nests transactions or writers,
        with strict task/thread boundary isolation via ContextVar.
        """
        # Check context-local reentrancy depth (isolated per task and thread)
        depth = _reentrancy_depth.get()
        if depth > 0:
            token = _reentrancy_depth.set(depth + 1)
            try:
                yield
            finally:
                _reentrancy_depth.reset(token)
            return

        # First acquisition for this context/thread: wait until quiesce is cleared
        while True:
            self._quiesced_event.wait()
            with self._lock:
                if self._quiesced_event.is_set():
                    self._active_committers += 1
                    token = _reentrancy_depth.set(1)
                    break

        try:
            yield
        finally:
            with self._lock:
                self._active_committers -= 1
                _reentrancy_depth.reset(token)
                if self._active_committers == 0:
                    self._committers_zero_cond.notify_all()

    def acquire_barrier(self, timeout: float = 2.0) -> None:
        """Acquire the exclusive backup barrier.

        Pauses new persistent mutations and waits for in-flight committers to drain.
        Fails closed with BackupQuiesceTimeoutError if timeout is exceeded.
        """
        start_time = time.monotonic()
        with self._lock:
            # Disallow new committers under lock
            self._quiesced_event.clear()

            remaining = timeout - (time.monotonic() - start_time)
            if remaining <= 0:
                self._quiesced_event.set()
                raise BackupQuiesceTimeoutError(
                    f"Coordinator failed to acquire backup barrier within {timeout:.3f}s"
                )

            # Wait for active committers to drain
            while self._active_committers > 0:
                drained = self._committers_zero_cond.wait(timeout=max(0.01, remaining))
                if not drained and self._active_committers > 0:
                    remaining = timeout - (time.monotonic() - start_time)
                    if remaining <= 0:
                        self._quiesced_event.set()
                        raise BackupQuiesceTimeoutError(
                            f"Coordinator backup quiesce timed out after {timeout:.3f}s "
                            f"waiting for {self._active_committers} active committers."
                        )

            self._is_quiesced = True

    def release_barrier(self) -> None:
        """Release the exclusive backup barrier, resuming persistent mutations."""
        with self._lock:
            self._is_quiesced = False
            self._quiesced_event.set()

    @contextmanager
    def backup_barrier(self, timeout: float = 2.0) -> Generator[None, None, None]:
        """Context manager for acquiring and safely releasing the backup barrier."""
        self.acquire_barrier(timeout=timeout)
        try:
            yield
        finally:
            self.release_barrier()


# Platform-wide singleton instance
_global_barrier = CoordinatorBarrier()


def get_coordinator_barrier() -> CoordinatorBarrier:
    """Retrieve the platform coordinator barrier singleton."""
    return _global_barrier


def reset_coordinator_barrier() -> CoordinatorBarrier:
    """Reset the global barrier instance (primarily for test isolation)."""
    global _global_barrier
    _global_barrier = CoordinatorBarrier()
    return _global_barrier
