"""Lifecycle and Process Management for Veltrix Daemon.

Provides startup initialization gates, stale PID file recovery (SCN-P07-2-003),
signal traps, and graceful shutdown orchestration (SCN-P07-003).
"""

import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from veltrix_daemon.config import Settings

logger = logging.getLogger("veltrix_daemon.lifecycle")


def is_pid_running(pid: int) -> bool:
    """Check if a process with the given PID is currently active on the host."""
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            # On Windows, OpenProcess checks process existence
            import ctypes

            kernel32 = ctypes.windll.kernel32
            process = kernel32.OpenProcess(0x0400, False, pid)  # PROCESS_QUERY_INFORMATION
            if process:
                kernel32.CloseHandle(process)
                return True
            return False
        else:
            os.kill(pid, 0)
            return True
    except (OSError, PermissionError):
        return False


def acquire_pid_lock(pid_file: Path) -> None:
    """Acquire PID lock with automatic stale lockfile recovery (SCN-P07-2-003)."""
    current_pid = os.getpid()

    if pid_file.exists():
        try:
            content = pid_file.read_text(encoding="utf-8").strip()
            old_pid = int(content) if content.isdigit() else None

            if old_pid is not None and is_pid_running(old_pid) and old_pid != current_pid:
                raise RuntimeError(
                    f"Daemon conflict: Active Veltrix process already running with PID {old_pid}"
                )

            logger.warning(
                "Stale PID file detected (%s with PID %s). Cleaning up abandoned lock.",
                pid_file,
                content,
            )
            pid_file.unlink(missing_ok=True)
        except (ValueError, OSError) as exc:
            logger.warning("Unreadable PID file %s (%s). Overwriting lock.", pid_file, exc)
            pid_file.unlink(missing_ok=True)

    # Write current PID lock
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    pid_file.write_text(str(current_pid), encoding="utf-8")
    logger.info("PID lock acquired successfully for PID %d in %s", current_pid, pid_file)


def release_pid_lock(pid_file: Path) -> None:
    """Release PID lock upon graceful daemon termination."""
    try:
        if pid_file.exists():
            content = pid_file.read_text(encoding="utf-8").strip()
            if content == str(os.getpid()):
                pid_file.unlink(missing_ok=True)
                logger.info("PID lock %s released for PID %s", pid_file, content)
    except OSError as exc:
        logger.error("Failed to release PID lock %s: %s", pid_file, exc)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """ASGI lifespan managing application startup and graceful shutdown."""
    raw_settings: Any = getattr(app.state, "settings", None)
    if isinstance(raw_settings, Settings):
        settings: Settings = raw_settings
    else:
        from veltrix_daemon.config import get_settings

        settings = get_settings()
        app.state.settings = settings

    logger.info(
        "Initiating Veltrix Daemon startup [Environment: %s, Profile: %s]",
        settings.env,
        settings.profile,
    )

    # Startup Gate 1: Ensure persistent data directory exists
    settings.data_dir.mkdir(parents=True, exist_ok=True)

    # Startup Gate 2: Acquire PID lock & clean stale lockfiles
    acquire_pid_lock(settings.pid_file)

    # Startup Gate 3: Initialize readiness state
    app.state.is_alive = True
    app.state.is_ready = True
    logger.info("Veltrix Daemon startup complete. Application is READY.")

    try:
        yield
    finally:
        # Graceful Shutdown Phase
        logger.info("Initiating graceful shutdown sequence...")
        app.state.is_ready = False

        # Release PID lockfile
        release_pid_lock(settings.pid_file)
        app.state.is_alive = False
        logger.info("GRACEFUL_SHUTDOWN_COMPLETE")
