"""PostgreSQL Schema Migration, Checksum Verification & Rollback Engine.

Implements deterministic, versioned PostgreSQL schema management (Stage A / PR A2):
- Uses Flyway-style paired SQL files under ``storage/migrations/postgres/``:
  ``V{version}__{name}.sql`` (forward) and ``U{version}__{name}.sql`` (rollback).
- Enforces strict version continuity, missing/duplicate detection, and SHA-256
  checksum verification against the ``schema_migrations`` registry.
- Serializes concurrent migration and rollback runners via transaction-scoped
  advisory locks (``pg_advisory_xact_lock(MIGRATION_ADVISORY_LOCK_KEY)``) inside
  every transaction (compatible with Neon PgBouncer transaction pooling) and
  re-validates committed state under the lock before DDL execution.
- Strictly separates privileged migration execution (``VELTRIX_MIGRATION_DATABASE_URL``)
  from runtime application access (``VELTRIX_DATABASE_URL`` / ``veltrix_app``).
- Never runs automatically during FastAPI / daemon application startup.
- Enforces rollback safety gates against unsafe dependent state and automatic
  dropping of user/tenant data.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from veltrix_daemon.config import (
    ALLOWED_PG_SSLMODES,
    Settings,
    mask_database_url,
    validate_and_normalize_postgres_url,
)
from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseError,
    PostgresConnectionManager,
    sanitize_db_error,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger("veltrix_daemon.storage.postgres_migration")

POSTGRES_MIGRATIONS_DIR = Path(__file__).parent / "migrations" / "postgres"
_FORWARD_FILE_RE = re.compile(r"^V(\d{3,})__([a-z0-9_]+)\.sql$")
_ROLLBACK_FILE_RE = re.compile(r"^U(\d{3,})__([a-z0-9_]+)\.sql$")
_DESTRUCTIVE_DDL_RE = re.compile(r"\b(DROP\s+TABLE|TRUNCATE|DROP\s+COLUMN)\b", re.IGNORECASE)
_HARDCODED_PASSWORD_RE = re.compile(
    r"\b(?:IDENTIFIED\s+BY|WITH\s+PASSWORD|PASSWORD)\s+'[^']*'",
    re.IGNORECASE,
)
_TX_CONTROL_STMT_RE = re.compile(
    r"^(?:BEGIN|START\s+TRANSACTION|COMMIT|END|ROLLBACK)(?:\s+(?:TRANSACTION|WORK))?$",
    re.IGNORECASE,
)
_PG_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_SCRAM_VERIFIER_RE = re.compile(
    r"^SCRAM-SHA-256\$\d+:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+:[A-Za-z0-9+/=]+$"
)
DEFAULT_SCRAM_ITERATIONS = 4096

# Fixed 64-bit advisory lock key scoped to Veltrix PostgreSQL schema migrations.
MIGRATION_ADVISORY_LOCK_KEY = 847291034615928371
APP_RUNTIME_ROLE = "veltrix_app"

CORE_DATA_TABLES: tuple[str, ...] = (
    "organizations",
    "users",
    "organization_memberships",
    "sources",
    "ingestion_jobs",
    "dataset_manifests",
    "financial_records",
    "audit_ledger",
)

TENANT_SCOPED_TABLES: tuple[str, ...] = (
    "organization_memberships",
    "sources",
    "ingestion_jobs",
    "dataset_manifests",
    "financial_records",
    "audit_ledger",
)


class PostgresMigrationError(DatabaseError):
    """Base error raised by PostgreSQL migration discovery, validation, or execution."""


class MigrationValidationError(PostgresMigrationError):
    """Raised on invalid migration numbering, missing files, or malformed SQL."""


class MigrationChecksumMismatchError(PostgresMigrationError):
    """Raised when an already-applied migration differs from its stored SHA-256 checksum."""


class MigrationPartialStateError(PostgresMigrationError):
    """Raised when ``schema_migrations`` reports an incomplete or failed migration state."""


class MigrationPrivilegeError(PostgresMigrationError):
    """Raised when migration credentials are missing, runtime-scoped, or unprivileged."""


class UnsafeRollbackError(PostgresMigrationError):
    """Raised when rollback violates safety guards against data loss or invalid targets."""


@dataclass(frozen=True, slots=True)
class PostgresMigrationFile:
    """Paired forward and rollback migration artifacts discovered on disk."""

    version: int
    name: str
    forward_path: Path
    rollback_path: Path
    checksum_sha256: str
    rollback_checksum_sha256: str


@dataclass(frozen=True, slots=True)
class PostgresMigrationRecord:
    """Recorded state for a migration version in ``schema_migrations`` or a dry-run plan."""

    version: int
    name: str
    checksum: str
    status: str
    applied_by: str
    applied_at: datetime | None
    execution_duration_ms: int


@dataclass(frozen=True, slots=True)
class PostgresMigrationReport:
    """Dry-run / inspection report describing disk migrations vs database state."""

    applied: tuple[PostgresMigrationRecord, ...] = field(default_factory=tuple)
    pending: tuple[PostgresMigrationFile, ...] = field(default_factory=tuple)
    rolled_back: tuple[PostgresMigrationRecord, ...] = field(default_factory=tuple)
    anomalies: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_clean(self) -> bool:
        """Return True when no checksum, sequence, or partial-state anomalies exist."""
        return len(self.anomalies) == 0


def normalize_sql_newlines(content: str) -> str:
    """Normalize CRLF/CR line endings so checksums match deterministically across OSes."""
    return content.replace("\r\n", "\n").replace("\r", "\n")


def compute_sha256(content: str) -> str:
    """Compute canonical SHA-256 hex digest of SQL content."""
    normalized = normalize_sql_newlines(content)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def split_postgres_sql_statements(raw_sql: str) -> list[str]:
    """Split a PostgreSQL script into executable statements without breaking ``$$`` blocks.

    Correctly preserves semicolons inside single-quoted literals, double-quoted
    identifiers, nested ``/* ... */`` comments, ``-- ...`` line comments, and
    PostgreSQL dollar-quoted blocks (``$$...$$`` or ``$tag$...$tag$``).
    """
    statements: list[str] = []
    buf: list[str] = []
    n = len(raw_sql)
    i = 0

    in_single_quote = False
    in_double_quote = False
    in_line_comment = False
    block_comment_depth = 0
    dollar_tag: str | None = None

    def _match_dollar_tag(pos: int) -> str | None:
        if raw_sql[pos] != "$":
            return None
        end = raw_sql.find("$", pos + 1)
        if end == -1:
            return None
        tag_body = raw_sql[pos + 1 : end]
        if tag_body == "" or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tag_body):
            return raw_sql[pos : end + 1]
        return None

    while i < n:
        ch = raw_sql[i]
        nxt = raw_sql[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                buf.append(ch)
            i += 1
            continue

        if block_comment_depth > 0:
            if ch == "/" and nxt == "*":
                block_comment_depth += 1
                i += 2
                continue
            if ch == "*" and nxt == "/":
                block_comment_depth -= 1
                if block_comment_depth == 0 and buf and not buf[-1].isspace():
                    buf.append(" ")
                i += 2
                continue
            i += 1
            continue

        if dollar_tag is not None:
            if raw_sql.startswith(dollar_tag, i):
                buf.append(dollar_tag)
                i += len(dollar_tag)
                dollar_tag = None
                continue
            buf.append(ch)
            i += 1
            continue

        if in_single_quote:
            buf.append(ch)
            if ch == "'":
                if nxt == "'":
                    buf.append(nxt)
                    i += 2
                    continue
                in_single_quote = False
            i += 1
            continue

        if in_double_quote:
            buf.append(ch)
            if ch == '"':
                if nxt == '"':
                    buf.append(nxt)
                    i += 2
                    continue
                in_double_quote = False
            i += 1
            continue

        # Outside all comments and quotes
        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue

        if ch == "/" and nxt == "*":
            block_comment_depth = 1
            i += 2
            continue

        if ch == "'":
            in_single_quote = True
            buf.append(ch)
            i += 1
            continue

        if ch == '"':
            in_double_quote = True
            buf.append(ch)
            i += 1
            continue

        if ch == "$":
            tag = _match_dollar_tag(i)
            if tag is not None:
                dollar_tag = tag
                buf.append(tag)
                i += len(tag)
                continue

        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf.clear()
            i += 1
            continue

        buf.append(ch)
        i += 1

    if dollar_tag is not None:
        raise MigrationValidationError(
            f"Unterminated PostgreSQL dollar-quoted block ({dollar_tag}) in migration script."
        )
    if block_comment_depth > 0:
        raise MigrationValidationError("Unterminated /* ... */ block comment in migration script.")
    if in_single_quote:
        raise MigrationValidationError(
            "Unterminated single-quoted string literal in migration SQL."
        )
    if in_double_quote:
        raise MigrationValidationError("Unterminated double-quoted identifier in migration SQL.")

    trailing = "".join(buf).strip()
    if trailing:
        statements.append(trailing)

    return statements


def discover_postgres_migrations(
    migrations_dir: Path | None = None,
) -> list[PostgresMigrationFile]:
    """Discover, validate, and pair PostgreSQL forward and rollback migrations on disk."""
    target_dir = migrations_dir or POSTGRES_MIGRATIONS_DIR
    if not target_dir.exists() or not target_dir.is_dir():
        raise MigrationValidationError(
            f"PostgreSQL migrations directory does not exist: {target_dir}"
        )

    forward_map: dict[int, tuple[str, Path]] = {}
    rollback_map: dict[int, tuple[str, Path]] = {}

    for path in sorted(target_dir.iterdir()):
        if not path.is_file() or path.suffix != ".sql":
            continue

        fwd_match = _FORWARD_FILE_RE.match(path.name)
        if fwd_match:
            version = int(fwd_match.group(1))
            name = fwd_match.group(2)
            if version <= 0:
                raise MigrationValidationError(
                    f"Migration version must be >= 1, found {path.name}."
                )
            if version in forward_map:
                raise MigrationValidationError(
                    f"Duplicate forward migration version {version:03d}: "
                    f"{forward_map[version][1].name} and {path.name}."
                )
            forward_map[version] = (name, path)
            continue

        rb_match = _ROLLBACK_FILE_RE.match(path.name)
        if rb_match:
            version = int(rb_match.group(1))
            name = rb_match.group(2)
            if version <= 0:
                raise MigrationValidationError(f"Rollback version must be >= 1, found {path.name}.")
            if version in rollback_map:
                raise MigrationValidationError(
                    f"Duplicate rollback migration version {version:03d}: "
                    f"{rollback_map[version][1].name} and {path.name}."
                )
            rollback_map[version] = (name, path)
            continue

        raise MigrationValidationError(
            f"Unrecognized SQL filename '{path.name}' in PostgreSQL migrations directory. "
            "Expected 'V001__name.sql' or 'U001__name.sql'."
        )

    if not forward_map:
        raise MigrationValidationError(
            f"No forward PostgreSQL migration files found in {target_dir}."
        )

    sorted_versions = sorted(forward_map.keys())
    expected_versions = list(range(1, len(sorted_versions) + 1))
    if sorted_versions != expected_versions:
        raise MigrationValidationError(
            "PostgreSQL migration versions must be strictly contiguous starting at 1 "
            f"(expected {expected_versions}, found {sorted_versions})."
        )

    orphaned_rollbacks = sorted(set(rollback_map.keys()) - set(forward_map.keys()))
    if orphaned_rollbacks:
        raise MigrationValidationError(
            f"Orphaned rollback migration file(s) without forward pair: {orphaned_rollbacks}."
        )

    paired: list[PostgresMigrationFile] = []
    for version in sorted_versions:
        if version not in rollback_map:
            raise MigrationValidationError(
                f"Forward migration V{version:03d} ({forward_map[version][1].name}) "
                f"is missing its paired rollback U{version:03d}__*.sql script."
            )
        fwd_name, fwd_path = forward_map[version]
        _, rb_path = rollback_map[version]
        fwd_content = fwd_path.read_text(encoding="utf-8")
        rb_content = rb_path.read_text(encoding="utf-8")

        if _HARDCODED_PASSWORD_RE.search(fwd_content) or _HARDCODED_PASSWORD_RE.search(rb_content):
            raise MigrationValidationError(
                f"Security policy violation: hardcoded password literal detected in "
                f"migration version {version:03d}."
            )

        # Validate SQL syntax tokenization and reject bare transaction-control statements up front
        for stmt in (
            *split_postgres_sql_statements(fwd_content),
            *split_postgres_sql_statements(rb_content),
        ):
            stripped = stmt.strip()
            if _TX_CONTROL_STMT_RE.fullmatch(stripped):
                raise MigrationValidationError(
                    f"Transaction-control statement not permitted inside migration SQL script "
                    f"for version {version:03d}: {stripped!r}. "
                    "The migration runner manages explicit transaction boundaries."
                )

        paired.append(
            PostgresMigrationFile(
                version=version,
                name=fwd_name,
                forward_path=fwd_path,
                rollback_path=rb_path,
                checksum_sha256=compute_sha256(fwd_content),
                rollback_checksum_sha256=compute_sha256(rb_content),
            )
        )

    return paired


def _extract_url_username(database_url: str) -> str:
    parsed = urlsplit(database_url)
    return (parsed.username or "").strip().lower()


def resolve_migration_database_url(
    migration_database_url: str | None = None,
    *,
    settings: Settings | None = None,
    app_database_url: str | None = None,
    sslmode: str = "require",
) -> str:
    """Resolve and validate the privileged migration PostgreSQL URL.

    Never falls back to ``VELTRIX_DATABASE_URL`` / ``DATABASE_URL`` and refuses
    runtime least-privilege credentials (e.g., ``veltrix_app``).
    """
    if sslmode not in ALLOWED_PG_SSLMODES:
        raise MigrationPrivilegeError(
            f"Unsupported PostgreSQL sslmode '{sslmode}' for migration connection."
        )

    candidate = (
        migration_database_url
        or (settings.migration_database_url if settings is not None else None)
        or os.environ.get("VELTRIX_MIGRATION_DATABASE_URL", "").strip()
        or os.environ.get("MIGRATION_DATABASE_URL", "").strip()
    )

    if not candidate:
        raise MigrationPrivilegeError(
            "Privileged migration URL not configured. Set VELTRIX_MIGRATION_DATABASE_URL "
            "(separate from runtime VELTRIX_DATABASE_URL)."
        )

    try:
        normalized = validate_and_normalize_postgres_url(candidate, sslmode=sslmode)
    except ValueError as exc:
        raise MigrationPrivilegeError(
            f"Invalid migration PostgreSQL URL ({mask_database_url(candidate)}): {exc}"
        ) from exc

    username = _extract_url_username(normalized)
    if username == APP_RUNTIME_ROLE:
        raise MigrationPrivilegeError(
            f"Migration execution refused for runtime role '{APP_RUNTIME_ROLE}'. "
            "Use the privileged database owner connection URL."
        )

    runtime_candidate = (
        app_database_url
        or (settings.database_url if settings is not None else None)
        or os.environ.get("VELTRIX_DATABASE_URL", "").strip()
        or os.environ.get("DATABASE_URL", "").strip()
    )
    if runtime_candidate:
        try:
            normalized_runtime = validate_and_normalize_postgres_url(
                runtime_candidate, sslmode=sslmode
            )
        except ValueError:
            normalized_runtime = runtime_candidate
        if normalized == normalized_runtime:
            raise MigrationPrivilegeError(
                "VELTRIX_MIGRATION_DATABASE_URL must be distinct from runtime "
                "VELTRIX_DATABASE_URL to enforce role separation."
            )
        runtime_username = _extract_url_username(normalized_runtime)
        if username and runtime_username == username:
            raise MigrationPrivilegeError(
                "Runtime VELTRIX_DATABASE_URL must use the least-privilege runtime role, "
                "not the privileged migration role (even across pooled/unpooled hosts)."
            )

    return normalized


def create_migration_connection_manager(
    migration_database_url: str | None = None,
    *,
    settings: Settings | None = None,
    sslmode: str = "require",
) -> PostgresConnectionManager:
    """Construct a dedicated ``PostgresConnectionManager`` for explicit migration CLI use."""
    resolved_url = resolve_migration_database_url(
        migration_database_url,
        settings=settings,
        sslmode=sslmode,
    )
    return PostgresConnectionManager(
        database_url=resolved_url,
        min_size=1,
        max_size=2,
        sslmode=sslmode,
        expected_role=None,
    )


def _schema_migrations_exists(tx: Any) -> bool:
    row = tx.fetchone("SELECT to_regclass('public.schema_migrations');")
    return bool(row is not None and row[0] is not None)


def _ensure_schema_migrations_table(tx: Any) -> None:
    tx.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            checksum TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'APPLIED'
                CHECK (status IN ('IN_PROGRESS', 'APPLIED', 'FAILED', 'ROLLED_BACK')),
            applied_by TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            execution_duration_ms INTEGER NOT NULL CHECK (execution_duration_ms >= 0)
        );
        """
    )


def _fetch_recorded_migrations(tx: Any) -> list[PostgresMigrationRecord]:
    rows = tx.fetchall(
        """
        SELECT version, name, checksum, status, applied_by, applied_at, execution_duration_ms
        FROM schema_migrations
        ORDER BY version ASC;
        """
    )
    records: list[PostgresMigrationRecord] = []
    for row in rows:
        records.append(
            PostgresMigrationRecord(
                version=int(row[0]),
                name=str(row[1]),
                checksum=str(row[2]),
                status=str(row[3]),
                applied_by=str(row[4]),
                applied_at=row[5],
                execution_duration_ms=int(row[6]),
            )
        )
    return records


def _assert_not_runtime_role(tx: Any) -> str:
    row = tx.fetchone("SELECT current_user;")
    current_user = str(row[0]) if row and row[0] is not None else "unknown"
    if current_user.lower() == APP_RUNTIME_ROLE:
        raise MigrationPrivilegeError(
            f"Database session is running as runtime role '{APP_RUNTIME_ROLE}'; "
            "migrations require the privileged owner role."
        )
    return current_user


def _analyze_migration_state(
    disk_migrations: Sequence[PostgresMigrationFile],
    recorded_rows: Sequence[PostgresMigrationRecord],
) -> PostgresMigrationReport:
    disk_by_version = {m.version: m for m in disk_migrations}
    anomalies: list[str] = []
    applied: list[PostgresMigrationRecord] = []
    rolled_back: list[PostgresMigrationRecord] = []

    applied_versions: set[int] = set()
    highest_applied = 0

    for rec in recorded_rows:
        if rec.status in {"IN_PROGRESS", "FAILED"}:
            anomalies.append(
                f"Migration V{rec.version:03d} ({rec.name}) is in partial/failed state "
                f"'{rec.status}'. Operator inspection is required before continuing."
            )
            continue
        if rec.status == "ROLLED_BACK":
            rolled_back.append(rec)
            continue
        if rec.status != "APPLIED":
            anomalies.append(
                f"Migration V{rec.version:03d} ({rec.name}) has unrecognized status '{rec.status}'."
            )
            continue

        applied.append(rec)
        applied_versions.add(rec.version)
        if rec.version > highest_applied:
            highest_applied = rec.version

        disk_file = disk_by_version.get(rec.version)
        if disk_file is None:
            anomalies.append(
                f"Applied migration V{rec.version:03d} ({rec.name}) is missing from disk."
            )
            continue

        if rec.name != disk_file.name:
            anomalies.append(
                f"Applied migration V{rec.version:03d} name mismatch: "
                f"database has '{rec.name}', disk has '{disk_file.name}'."
            )
        if rec.checksum != disk_file.checksum_sha256:
            anomalies.append(
                f"Checksum mismatch for applied migration V{rec.version:03d} ({rec.name}): "
                f"database={rec.checksum[:12]}..., disk={disk_file.checksum_sha256[:12]}..."
            )

    pending: list[PostgresMigrationFile] = []
    for migration in disk_migrations:
        if migration.version not in applied_versions:
            if migration.version < highest_applied:
                anomalies.append(
                    f"Out-of-order pending migration V{migration.version:03d} "
                    f"({migration.name}) precedes applied version V{highest_applied:03d}."
                )
            pending.append(migration)

    return PostgresMigrationReport(
        applied=tuple(applied),
        pending=tuple(pending),
        rolled_back=tuple(rolled_back),
        anomalies=tuple(anomalies),
    )


def _raise_if_anomalies(report: PostgresMigrationReport) -> None:
    if report.is_clean:
        return
    combined = "; ".join(report.anomalies)
    for msg in report.anomalies:
        if "partial/failed state" in msg:
            raise MigrationPartialStateError(combined)
    for msg in report.anomalies:
        if "Checksum mismatch" in msg:
            raise MigrationChecksumMismatchError(combined)
    raise MigrationValidationError(combined)


def inspect_migration_status(
    provider: PostgresConnectionManager | None = None,
    migrations_dir: Path | None = None,
    *,
    check_db: bool = True,
) -> PostgresMigrationReport:
    """Inspect migration state cleanly without modifying schema or applying DDL."""
    disk_migrations = discover_postgres_migrations(migrations_dir)
    if not check_db:
        return PostgresMigrationReport(pending=tuple(disk_migrations))

    if provider is None:
        raise MigrationValidationError(
            "A PostgresConnectionManager provider is required when check_db=True."
        )
    if provider.backend != DatabaseBackend.POSTGRESQL:
        raise MigrationValidationError("PostgreSQL migration status requires POSTGRESQL backend.")

    try:
        with provider.transaction() as tx:
            if not _schema_migrations_exists(tx):
                return PostgresMigrationReport(pending=tuple(disk_migrations))
            recorded = _fetch_recorded_migrations(tx)
            return _analyze_migration_state(disk_migrations, recorded)
    except PostgresMigrationError:
        raise
    except Exception as exc:
        raise PostgresMigrationError(
            f"Failed to inspect PostgreSQL migration status: {sanitize_db_error(exc)}"
        ) from exc


def run_postgres_migrations(
    provider: PostgresConnectionManager,
    migrations_dir: Path | None = None,
    *,
    dry_run: bool = False,
    target_version: int | None = None,
) -> list[PostgresMigrationRecord]:
    """Validate and apply pending PostgreSQL migrations within explicit transactions.

    Concurrency & Locking Model:
    - Uses transaction-scoped ``pg_advisory_xact_lock(MIGRATION_ADVISORY_LOCK_KEY)``
      inside every explicit transaction (compatible with Neon PgBouncer transaction
      pooling, unlike session-level ``pg_advisory_lock``).
    - Re-reads ``schema_migrations`` and re-validates checksums/anomalies under
      the advisory lock at the start of each per-migration transaction so
      competing runners never execute duplicate DDL or overwrite existing
      ``APPLIED`` records.
    """
    if provider.backend != DatabaseBackend.POSTGRESQL:
        raise MigrationValidationError("PostgreSQL migrations require DatabaseBackend.POSTGRESQL.")

    disk_migrations = discover_postgres_migrations(migrations_dir)
    max_disk_version = disk_migrations[-1].version
    if target_version is not None and (target_version < 1 or target_version > max_disk_version):
        raise MigrationValidationError(
            f"Invalid target_version={target_version}; valid range is 1..{max_disk_version}."
        )

    try:
        with provider.transaction() as tx:
            tx.execute("SELECT pg_advisory_xact_lock(%s);", (MIGRATION_ADVISORY_LOCK_KEY,))
            applied_by = _assert_not_runtime_role(tx)
            recorded = _fetch_recorded_migrations(tx) if _schema_migrations_exists(tx) else []

            report = _analyze_migration_state(disk_migrations, recorded)
            _raise_if_anomalies(report)

            highest_applied = max((r.version for r in report.applied), default=0)
            if target_version is not None and target_version < highest_applied:
                raise MigrationValidationError(
                    f"Cannot migrate forward to target_version={target_version}; "
                    f"database is already at V{highest_applied:03d}. Use explicit rollback instead."
                )

            planned = [
                m for m in report.pending if target_version is None or m.version <= target_version
            ]

            if dry_run:
                return [
                    PostgresMigrationRecord(
                        version=m.version,
                        name=m.name,
                        checksum=m.checksum_sha256,
                        status="DRY_RUN_PENDING",
                        applied_by=applied_by,
                        applied_at=None,
                        execution_duration_ms=0,
                    )
                    for m in planned
                ]
    except PostgresMigrationError:
        raise
    except Exception as exc:
        raise PostgresMigrationError(
            f"Pre-flight migration validation failed: {sanitize_db_error(exc)}"
        ) from exc

    applied_records: list[PostgresMigrationRecord] = []
    for migration in planned:
        raw_sql = migration.forward_path.read_text(encoding="utf-8")
        statements = split_postgres_sql_statements(raw_sql)
        start = time.monotonic()

        try:
            with provider.transaction() as tx:
                tx.execute("SELECT pg_advisory_xact_lock(%s);", (MIGRATION_ADVISORY_LOCK_KEY,))
                applied_by = _assert_not_runtime_role(tx)

                # Re-verify state under advisory lock before DDL to prevent TOCTOU races
                # if a competing runner committed after pre-flight completed.
                if _schema_migrations_exists(tx):
                    live_recorded = _fetch_recorded_migrations(tx)
                    live_report = _analyze_migration_state(disk_migrations, live_recorded)
                    _raise_if_anomalies(live_report)
                    if any(rec.version == migration.version for rec in live_report.applied):
                        logger.info(
                            "Skipping PostgreSQL migration V%03d (%s): "
                            "already committed concurrently.",
                            migration.version,
                            migration.name,
                        )
                        continue

                _ensure_schema_migrations_table(tx)

                for stmt in statements:
                    tx.execute(stmt)

                duration_ms = max(0, int((time.monotonic() - start) * 1000))
                recorded_row = tx.fetchone(
                    """
                    INSERT INTO schema_migrations (
                        version,
                        name,
                        checksum,
                        status,
                        applied_by,
                        applied_at,
                        execution_duration_ms
                    )
                    VALUES (%s, %s, %s, 'APPLIED', %s, NOW(), %s)
                    ON CONFLICT (version) DO UPDATE SET
                        name = EXCLUDED.name,
                        checksum = EXCLUDED.checksum,
                        status = 'APPLIED',
                        applied_by = EXCLUDED.applied_by,
                        applied_at = NOW(),
                        execution_duration_ms = EXCLUDED.execution_duration_ms
                    WHERE schema_migrations.status = 'ROLLED_BACK'
                    RETURNING applied_at;
                    """,
                    (
                        migration.version,
                        migration.name,
                        migration.checksum_sha256,
                        applied_by,
                        duration_ms,
                    ),
                )
                if recorded_row is None:
                    raise MigrationPartialStateError(
                        f"Refusing to overwrite existing schema_migrations record for "
                        f"V{migration.version:03d} ({migration.name}): "
                        "row was not in pending or ROLLED_BACK state."
                    )
                applied_at = recorded_row[0]

            applied_records.append(
                PostgresMigrationRecord(
                    version=migration.version,
                    name=migration.name,
                    checksum=migration.checksum_sha256,
                    status="APPLIED",
                    applied_by=applied_by,
                    applied_at=applied_at,
                    execution_duration_ms=duration_ms,
                )
            )
            logger.info(
                "Applied PostgreSQL migration V%03d (%s) in %d ms by %s",
                migration.version,
                migration.name,
                duration_ms,
                applied_by,
            )
        except PostgresMigrationError:
            raise
        except Exception as exc:
            raise PostgresMigrationError(
                f"PostgreSQL migration V{migration.version:03d} ({migration.name}) failed and "
                f"rolled back atomically: {sanitize_db_error(exc)}"
            ) from exc

    return applied_records


def _quote_safe_identifier(identifier: str) -> str:
    """Validate and quote a simple PostgreSQL identifier safely without raw string risk."""
    if not _PG_IDENTIFIER_RE.fullmatch(identifier):
        raise MigrationValidationError(f"Unsafe PostgreSQL identifier detected: {identifier!r}.")
    return f'"{identifier}"'


def _count_existing_user_rows(tx: Any) -> dict[str, int]:
    """Count rows across all non-migration user tables in schema ``public``."""
    rows = tx.fetchall(
        """
        SELECT tablename
        FROM pg_tables
        WHERE schemaname = 'public'
          AND tablename <> 'schema_migrations'
        ORDER BY tablename ASC;
        """
    )
    counts: dict[str, int] = {}
    for row in rows:
        table_name = str(row[0])
        quoted = _quote_safe_identifier(table_name)
        cnt_row = tx.fetchone(f"SELECT COUNT(*) FROM {quoted};")
        counts[table_name] = int(cnt_row[0]) if cnt_row else 0
    return counts


def rollback_postgres_migration(
    provider: PostgresConnectionManager,
    target_version: int,
    *,
    migrations_dir: Path | None = None,
    reason: str,
    allow_destructive: bool = False,
    force_drop_user_data: bool = False,
    dry_run: bool = False,
) -> list[int]:
    """Explicitly roll back applied PostgreSQL migrations down to ``target_version``.

    For example, ``target_version=2`` rolls back ``V003`` leaving ``V001..V002`` active;
    ``target_version=0`` rolls back all migrations in strict reverse order.
    Serializes execution with ``pg_advisory_xact_lock`` and re-validates state and row
    counts inside each locked rollback transaction before executing destructive DDL.
    """
    if provider.backend != DatabaseBackend.POSTGRESQL:
        raise MigrationValidationError("PostgreSQL rollback requires DatabaseBackend.POSTGRESQL.")
    if not reason or not reason.strip():
        raise UnsafeRollbackError(
            "Explicit non-empty audit reason is required to execute a migration rollback."
        )
    if target_version < 0:
        raise UnsafeRollbackError(f"target_version must be >= 0, got {target_version}.")

    disk_migrations = discover_postgres_migrations(migrations_dir)
    disk_by_version = {m.version: m for m in disk_migrations}
    max_disk_version = disk_migrations[-1].version

    try:
        with provider.transaction() as tx:
            tx.execute("SELECT pg_advisory_xact_lock(%s);", (MIGRATION_ADVISORY_LOCK_KEY,))
            applied_by = _assert_not_runtime_role(tx)
            recorded = _fetch_recorded_migrations(tx) if _schema_migrations_exists(tx) else []
            report = _analyze_migration_state(disk_migrations, recorded)
            _raise_if_anomalies(report)

            highest_applied = max((r.version for r in report.applied), default=0)
            if target_version > max_disk_version or target_version > highest_applied:
                raise UnsafeRollbackError(
                    f"Rollback target_version={target_version} exceeds current "
                    f"highest applied version V{highest_applied:03d}."
                )

            to_rollback = sorted(
                (r for r in report.applied if r.version > target_version),
                key=lambda r: r.version,
                reverse=True,
            )
            if not to_rollback:
                return []

            contains_destructive = False
            for rec in to_rollback:
                rb_sql = disk_by_version[rec.version].rollback_path.read_text(encoding="utf-8")
                if _DESTRUCTIVE_DDL_RE.search(rb_sql):
                    contains_destructive = True

            if contains_destructive and not allow_destructive:
                raise UnsafeRollbackError(
                    "Rollback contains destructive DDL (DROP TABLE / TRUNCATE / DROP COLUMN). "
                    "Pass allow_destructive=True explicitly after verifying backup/export state."
                )

            if contains_destructive:
                row_counts = _count_existing_user_rows(tx)
                populated = {tbl: cnt for tbl, cnt in row_counts.items() if cnt > 0}
                if populated and not force_drop_user_data:
                    raise UnsafeRollbackError(
                        "Unsafe rollback blocked: destructive DDL would drop non-empty tenant/user "
                        f"tables {populated}. Automatic dropping of user data is prohibited."
                    )

            if dry_run:
                return [rec.version for rec in to_rollback]
    except PostgresMigrationError:
        raise
    except Exception as exc:
        raise PostgresMigrationError(
            f"Pre-flight rollback validation failed: {sanitize_db_error(exc)}"
        ) from exc

    rolled_back_versions: list[int] = []
    for rec in to_rollback:
        migration = disk_by_version[rec.version]
        rb_sql = migration.rollback_path.read_text(encoding="utf-8")
        statements = split_postgres_sql_statements(rb_sql)
        is_destructive = bool(_DESTRUCTIVE_DDL_RE.search(rb_sql))
        start = time.monotonic()

        try:
            with provider.transaction() as tx:
                tx.execute("SELECT pg_advisory_xact_lock(%s);", (MIGRATION_ADVISORY_LOCK_KEY,))
                applied_by = _assert_not_runtime_role(tx)

                # Re-verify committed state & user row counts under the advisory lock
                # inside every rollback transaction to eliminate TOCTOU races.
                if not _schema_migrations_exists(tx):
                    continue
                live_recorded = _fetch_recorded_migrations(tx)
                live_report = _analyze_migration_state(disk_migrations, live_recorded)
                _raise_if_anomalies(live_report)
                if not any(r.version == rec.version for r in live_report.applied):
                    logger.info(
                        "Skipping rollback U%03d (%s): already rolled back concurrently.",
                        rec.version,
                        rec.name,
                    )
                    continue

                if is_destructive:
                    if not allow_destructive:
                        raise UnsafeRollbackError(
                            "Rollback contains destructive DDL (DROP TABLE / TRUNCATE / "
                            "DROP COLUMN). Pass allow_destructive=True explicitly."
                        )
                    live_populated = {
                        tbl: cnt for tbl, cnt in _count_existing_user_rows(tx).items() if cnt > 0
                    }
                    if live_populated and not force_drop_user_data:
                        raise UnsafeRollbackError(
                            "Unsafe rollback blocked: destructive DDL would drop non-empty "
                            f"tenant/user tables {live_populated}. "
                            "Automatic dropping of user data is prohibited."
                        )

                for stmt in statements:
                    tx.execute(stmt)

                duration_ms = max(0, int((time.monotonic() - start) * 1000))
                if _schema_migrations_exists(tx):
                    tx.execute(
                        """
                        UPDATE schema_migrations
                        SET status = 'ROLLED_BACK',
                            applied_by = %s,
                            applied_at = NOW(),
                            execution_duration_ms = %s
                        WHERE version = %s
                          AND status = 'APPLIED';
                        """,
                        (applied_by, duration_ms, rec.version),
                    )
            rolled_back_versions.append(rec.version)
            logger.warning(
                "Rolled back PostgreSQL migration V%03d (%s) reason=%r",
                rec.version,
                rec.name,
                reason.strip(),
            )
        except PostgresMigrationError:
            raise
        except Exception as exc:
            raise PostgresMigrationError(
                f"PostgreSQL rollback U{rec.version:03d} ({rec.name}) failed and "
                f"reverted atomically: {sanitize_db_error(exc)}"
            ) from exc

    return rolled_back_versions


def build_scram_sha256_verifier(
    password: str,
    *,
    salt: bytes | None = None,
    iterations: int = DEFAULT_SCRAM_ITERATIONS,
) -> str:
    """Compute a PostgreSQL-compatible RFC 5802 ``SCRAM-SHA-256`` verifier locally.

    Returns ``SCRAM-SHA-256$<iterations>:<b64_salt>$<b64_stored_key>:<b64_server_key>``
    so callers never transmit plaintext role passwords inside ``ALTER ROLE ... PASSWORD`` SQL.
    """
    if iterations < 4096:
        raise MigrationPrivilegeError("SCRAM-SHA-256 iterations must be >= 4096.")

    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    if len(salt_bytes) < 8:
        raise MigrationPrivilegeError("SCRAM-SHA-256 salt must be at least 8 bytes.")

    normalized = unicodedata.normalize("NFKC", password)
    salted_password = hashlib.pbkdf2_hmac(
        "sha256",
        normalized.encode("utf-8"),
        salt_bytes,
        iterations,
        dklen=32,
    )
    client_key = hmac.new(salted_password, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted_password, b"Server Key", hashlib.sha256).digest()

    b64_salt = base64.b64encode(salt_bytes).decode("ascii")
    b64_stored = base64.b64encode(stored_key).decode("ascii")
    b64_server = base64.b64encode(server_key).decode("ascii")
    verifier = f"SCRAM-SHA-256${iterations}:{b64_salt}${b64_stored}:{b64_server}"
    if not _SCRAM_VERIFIER_RE.fullmatch(verifier):
        raise PostgresMigrationError("Generated SCRAM-SHA-256 verifier failed format validation.")
    return verifier


def provision_app_role_login(
    provider: PostgresConnectionManager,
    password: str,
    *,
    role_name: str = APP_RUNTIME_ROLE,
) -> None:
    """Explicitly grant LOGIN and a pre-hashed SCRAM-SHA-256 verifier to ``veltrix_app``.

    Pre-computes the RFC 5802 ``SCRAM-SHA-256`` verifier locally so plaintext passwords
    never cross the SQL wire or appear in PostgreSQL DDL logs (``log_statement = 'ddl'``)
    or ``pg_stat_activity``. When operating Neon in production, managing role credentials
    via the Neon control plane / console outside SQL remains an equally valid alternative.
    """
    if provider.backend != DatabaseBackend.POSTGRESQL:
        raise MigrationValidationError("Role provisioning requires DatabaseBackend.POSTGRESQL.")
    if not isinstance(password, str):
        raise MigrationPrivilegeError("Runtime role password must be a string.")
    if (
        password != password.strip()
        or len(password) < 16
        or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in password)
    ):
        raise MigrationPrivilegeError(
            "Runtime role password must be at least 16 non-whitespace printable characters "
            "without leading/trailing spaces or control characters."
        )

    quoted_role = _quote_safe_identifier(role_name)
    verifier = build_scram_sha256_verifier(password)
    stmt = (
        f"ALTER ROLE {quoted_role} WITH LOGIN NOINHERIT NOSUPERUSER NOCREATEDB "
        f"NOCREATEROLE NOBYPASSRLS PASSWORD '{verifier}';"
    )

    try:
        with provider.transaction() as tx:
            _assert_not_runtime_role(tx)
            tx.execute(stmt)
    except PostgresMigrationError:
        raise
    except Exception as exc:
        scrubbed = (
            sanitize_db_error(exc).replace(password, "[REDACTED]").replace(verifier, "[REDACTED]")
        )
        raise PostgresMigrationError(
            f"Failed to provision runtime role login: {scrubbed}"
        ) from None


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m veltrix_daemon.storage.postgres_migration",
        description="Veltrix PostgreSQL explicit migration & rollback CLI (Stage A / PR A2).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("verify", help="Validate migration files, pairs, and SQL syntax offline.")
    sub.add_parser("status", help="Inspect applied vs pending migrations without modifying DB.")

    plan_p = sub.add_parser(
        "plan", help="Dry-run pending forward migrations without executing DDL."
    )
    plan_p.add_argument("--target-version", type=int, default=None)

    apply_p = sub.add_parser("apply", help="Apply pending PostgreSQL migrations explicitly.")
    apply_p.add_argument("--target-version", type=int, default=None)

    rb_p = sub.add_parser("rollback", help="Explicitly roll back applied migrations.")
    rb_p.add_argument("--target-version", type=int, required=True)
    rb_p.add_argument("--reason", type=str, required=True)
    rb_p.add_argument("--allow-destructive", action="store_true")
    rb_p.add_argument("--force-drop-user-data", action="store_true")
    rb_p.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Explicit CLI entry point for PostgreSQL schema migrations."""
    parser = _build_cli_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "verify":
        migrations = discover_postgres_migrations()
        for item in migrations:
            print(
                f"VERIFIED V{item.version:03d}__{item.name}.sql "
                f"(sha256={item.checksum_sha256[:16]}...) <-> {item.rollback_path.name}"
            )
        return 0

    provider = create_migration_connection_manager()
    provider.initialize()
    try:
        if args.command == "status":
            report = inspect_migration_status(provider, check_db=True)
            print(f"Applied: {[f'V{r.version:03d}' for r in report.applied]}")
            print(f"Pending: {[f'V{m.version:03d}' for m in report.pending]}")
            if report.anomalies:
                print(f"Anomalies: {list(report.anomalies)}", file=sys.stderr)
                return 1
            return 0

        if args.command == "plan":
            planned = run_postgres_migrations(
                provider, dry_run=True, target_version=args.target_version
            )
            print(f"Planned migrations (dry-run): {[f'V{r.version:03d}' for r in planned]}")
            return 0

        if args.command == "apply":
            applied = run_postgres_migrations(
                provider, dry_run=False, target_version=args.target_version
            )
            print(f"Applied migrations: {[f'V{r.version:03d}' for r in applied]}")
            return 0

        if args.command == "rollback":
            rolled = rollback_postgres_migration(
                provider,
                target_version=args.target_version,
                reason=args.reason,
                allow_destructive=args.allow_destructive,
                force_drop_user_data=args.force_drop_user_data,
                dry_run=args.dry_run,
            )
            print(f"Rolled back versions: {[f'U{v:03d}' for v in rolled]}")
            return 0

        return 1
    finally:
        provider.close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
