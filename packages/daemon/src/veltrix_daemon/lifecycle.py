"""Lifecycle and Process Management for Veltrix Daemon.

Provides startup initialization gates, stale PID file recovery (SCN-P07-2-003),
signal traps, and graceful shutdown orchestration (SCN-P07-003).
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI

from veltrix_daemon.config import Settings

if TYPE_CHECKING:
    from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.lifecycle")


def ensure_sqlite_bootstrap(db_provider: DatabaseManager, settings: Settings) -> str:
    """Idempotently bootstrap the default admin user and organization in SQLite."""
    from veltrix_daemon.security.repositories import (
        AuditRepository,
        MembershipRepository,
        OrganizationRepository,
        SessionRepository,
        UserRepository,
    )
    from veltrix_daemon.security.services import AuthService

    auth_service = AuthService(
        db=db_provider,
        user_repo=UserRepository(db_provider),
        org_repo=OrganizationRepository(db_provider),
        membership_repo=MembershipRepository(db_provider),
        session_repo=SessionRepository(db_provider),
        audit_repo=AuditRepository(db_provider),
        data_dir=settings.data_dir,
        idle_timeout_hours=settings.session_idle_hours,
        max_lifetime_hours=settings.session_max_hours,
    )
    _, org = auth_service.bootstrap_admin(
        email=settings.bootstrap_admin_email,
        password=settings.bootstrap_admin_password,
        full_name="Platform Administrator",
        org_name=settings.bootstrap_admin_org,
        org_slug=settings.bootstrap_admin_org_slug,
    )
    return org.id


def is_pid_running(pid: int) -> bool:
    """Check if a process with the given PID is currently active on the host."""
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            # On Windows, OpenProcess and GetExitCodeProcess check active status
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            process = kernel32.OpenProcess(0x0400, False, pid)  # PROCESS_QUERY_INFORMATION
            if process:
                exit_code = wintypes.DWORD()
                success = kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code))
                kernel32.CloseHandle(process)
                # STILL_ACTIVE = 259 (0x0103)
                return bool(success and exit_code.value == 259)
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

    from veltrix_daemon.storage.db import (
        DatabaseBackend,
        DatabaseManager,
        DatabaseProvider,
        create_auth_database_provider,
        create_database_provider,
        select_database_backend,
    )

    db_provider: DatabaseProvider | None = None
    auth_db_provider: Any | None = None
    try:
        backend = select_database_backend(settings)
        if backend == DatabaseBackend.SQLITE:
            settings.sqlite_path.parent.mkdir(parents=True, exist_ok=True)

        # Startup Gate 3: Initialize Database Provider (SQLite or PostgreSQL pool)
        existing_provider: Any = getattr(app.state, "db_provider", None)
        if existing_provider is not None:
            db_provider = existing_provider
            assert db_provider is not None
            if not db_provider.is_initialized:
                db_provider.initialize()
        else:
            db_provider = create_database_provider(settings)
            db_provider.initialize()
            app.state.db_provider = db_provider

        app.state.db_backend = db_provider.backend

        if isinstance(db_provider, DatabaseManager):
            app.state.db = db_provider
            from veltrix_daemon.storage.migration import run_migrations

            applied = run_migrations(db_provider)
            if applied:
                logger.info("Database migrations applied successfully: %s", applied)

            # Startup Gate 4: Bootstrap Default Admin User & Organization (SQLite)
            try:
                ensure_sqlite_bootstrap(db_provider, settings)
            except Exception as exc:
                logger.warning("Admin bootstrap skipped or failed: %s", exc)

            # Startup Gate 5: Ingestion Crash Recovery Scanner (SQLite)
            try:
                from veltrix_daemon.ingestion.repositories import (
                    BillingImportRepository,
                    IngestionCheckpointRepository,
                )
                from veltrix_daemon.ingestion.resilience import IngestionRecoveryManager

                recovery_mgr = IngestionRecoveryManager(
                    import_repo=BillingImportRepository(db_provider),
                    checkpoint_repo=IngestionCheckpointRepository(db_provider),
                    staging_root=settings.data_dir / "organizations",
                )
                recovered = recovery_mgr.recover_interrupted_imports()
                if recovered:
                    logger.info(
                        "Startup crash recovery: cleanly recovered %d interrupted imports",
                        len(recovered),
                    )
            except Exception as exc:
                logger.warning("Startup crash recovery scan encountered warning: %s", exc)
        else:
            app.state.db = None
            # Startup Gate 3b: PostgreSQL Runtime Role Verification (PR A3.1)
            # Asserts that the connected session runs strictly as the least-privileged
            # runtime role 'veltrix_app' and has neither superuser nor BYPASSRLS privileges.
            if hasattr(db_provider, "verify_runtime_role"):
                db_provider.verify_runtime_role()

            # Startup Gate 3c: PostgreSQL Authentication Connection Pool (PR A3.2 / PR A3.2.2)
            # Dedicated pool for identity & session minting under role 'veltrix_auth'.
            # F-02: Mandatory fail-closed across all modes (development, test, production).
            if not settings.auth_database_url:
                from veltrix_daemon.storage.db import DatabaseConfigurationError

                raise DatabaseConfigurationError(
                    "PostgreSQL startup violation: Dedicated authentication provider "
                    "(VELTRIX_AUTH_DATABASE_URL) is mandatory whenever PostgreSQL database "
                    "backend is active across all environment modes."
                )

            existing_auth_provider: Any = getattr(app.state, "auth_db_provider", None)
            if existing_auth_provider is not None:
                auth_db_provider = existing_auth_provider
                if not auth_db_provider.is_initialized:
                    auth_db_provider.initialize()
            else:
                auth_db_provider = create_auth_database_provider(settings)
                if auth_db_provider is None:
                    from veltrix_daemon.storage.db import DatabaseConfigurationError

                    raise DatabaseConfigurationError(
                        "PostgreSQL authentication provider could not be created; fail closed."
                    )
                auth_db_provider.initialize()
                app.state.auth_db_provider = auth_db_provider

            if auth_db_provider is not None and hasattr(auth_db_provider, "verify_runtime_role"):
                auth_db_provider.verify_runtime_role()

            logger.info(
                "PostgreSQL connection pools active and runtime roles verified "
                "(app='veltrix_app', auth='veltrix_auth'); schema migrations "
                "and repository binding are deferred to Stage A PR A2/A3."
            )

        # Startup Gate 6: Initialize readiness state
        app.state.is_alive = True
        app.state.is_ready = True
        logger.info("Veltrix Daemon startup complete. Application is READY.")

        yield
    finally:
        # Graceful Shutdown Phase
        logger.info("Initiating graceful shutdown sequence...")
        app.state.is_ready = False

        # Close DuckDB analytical connections
        try:
            from veltrix_daemon.analytics.connection import DuckDBConnectionManager

            DuckDBConnectionManager.get_instance().close_all()
        except Exception as d_exc:
            logger.debug("DuckDB cleanup completed: %s", d_exc)

        # Close authentication pool safely first
        if auth_db_provider is not None:
            try:
                auth_db_provider.close()
                logger.info("Authentication connection pool closed cleanly.")
            except Exception as auth_exc:
                logger.warning(
                    "Authentication database provider cleanup encountered warning: %s",
                    auth_exc,
                )
        app.state.auth_db_provider = None

        # Close Database Provider / PostgreSQL connection pool cleanly second
        if db_provider is not None:
            try:
                db_provider.close()
            except Exception as db_exc:
                logger.warning("Database provider cleanup encountered warning: %s", db_exc)
        app.state.db_provider = None
        app.state.db = None

        # Release PID lockfile
        release_pid_lock(settings.pid_file)
        app.state.is_alive = False
        logger.info("GRACEFUL_SHUTDOWN_COMPLETE")
