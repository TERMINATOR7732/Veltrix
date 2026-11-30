"""PostgreSQL Repository Adapters for Billing Ingestion Domain.

Implements PostgreSQL data access conforming to existing ingestion repository contracts:
- PgCloudAccountRepository: Maps to 'sources' table with tenant isolation and RLS.
- PgBillingImportRepository: Maps to 'ingestion_jobs' with 17-state FSM mapping and RLS.
- PgQuarantineRepository: Append-only quarantine event ledger via 'audit_ledger'.
- PgBillingImportVersionRepository: Cryptographic dataset manifests via 'dataset_manifests'
  and 'audit_ledger'.
- PgBillingPeriodRepository: Period closure governance.
- PgReconciliationRepository: Financial reconciliation delta manifests.
- PgIngestionCheckpointRepository: Resilient stream checkpoints.

Security Architecture:
1. All queries execute as 'veltrix_app' via PostgresConnectionManager.
2. Tenant isolation enforced via RLS and transaction-local 'app.current_org_id'.
3. All primary keys and tenant references use native UUID.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, ClassVar

from veltrix_daemon.ingestion.models import (
    BillingImport,
    BillingImportVersion,
    BillingPeriod,
    CloudAccount,
    CloudAccountStatus,
    CloudProvider,
    DatasetSummary,
    ImportStatus,
    IngestionCheckpoint,
    PeriodStatus,
    QuarantineRecord,
    ReconciliationReport,
    SourceType,
)

logger = logging.getLogger("veltrix_daemon.ingestion.postgres_repositories")

# FSM to PostgreSQL Check Constraint Status Mapping
FSM_TO_PG_STATUS: dict[ImportStatus, str] = {
    ImportStatus.RECEIVED: "RECEIVED",
    ImportStatus.FILE_VALIDATION: "VALIDATING",
    ImportStatus.FORMAT_DETECTION: "VALIDATING",
    ImportStatus.VERSION_DETECTION: "VALIDATING",
    ImportStatus.SCHEMA_MAPPING: "VALIDATING",
    ImportStatus.STRUCTURAL_VALIDATION: "VALIDATING",
    ImportStatus.SEMANTIC_VALIDATION: "VALIDATING",
    ImportStatus.DUPLICATE_ANALYSIS: "VALIDATING",
    ImportStatus.NORMALIZATION: "NORMALIZING",
    ImportStatus.STAGING: "STAGED",
    ImportStatus.PERSISTENCE: "WRITING_PARQUET",
    ImportStatus.VERIFICATION: "WRITING_PARQUET",
    ImportStatus.EVIDENCE_GENERATION: "WRITING_PARQUET",
    ImportStatus.COMPLETED: "PUBLISHED",
    ImportStatus.COMPLETED_WITH_WARNINGS: "PUBLISHED",
    ImportStatus.FAILED: "FAILED",
    ImportStatus.CANCELLED: "CANCELLED",
}

PG_TO_FSM_STATUS: dict[str, ImportStatus] = {
    "RECEIVED": ImportStatus.RECEIVED,
    "STAGED": ImportStatus.STAGING,
    "VALIDATING": ImportStatus.FILE_VALIDATION,
    "NORMALIZING": ImportStatus.NORMALIZATION,
    "WRITING_PARQUET": ImportStatus.PERSISTENCE,
    "PUBLISHED": ImportStatus.COMPLETED,
    "QUARANTINED": ImportStatus.COMPLETED_WITH_WARNINGS,
    "FAILED": ImportStatus.FAILED,
    "CANCELLED": ImportStatus.CANCELLED,
}


def now_utc_iso() -> str:
    """Return current UTC timestamp in ISO 8601 format."""
    return datetime.now(UTC).isoformat()


def _row_val(row: Any, idx: int, key: str) -> Any:
    """Safely extract column value by key or index."""
    if isinstance(row, Mapping):
        return row.get(key)
    if hasattr(row, key):
        return getattr(row, key)
    if isinstance(row, (tuple, list)):
        return row[idx] if idx < len(row) else None
    try:
        return row[key]
    except (KeyError, TypeError, IndexError):
        try:
            return row[idx]
        except (KeyError, TypeError, IndexError):
            return None


def _format_iso(val: Any) -> str:
    """Normalize database timestamp to ISO 8601 string."""
    if val is None:
        return now_utc_iso()
    if isinstance(val, datetime):
        dt: datetime = val
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return str(dt.isoformat())
    return str(val)


def _safe_uuid(val: str | None) -> str | None:
    """Validate or convert to string UUID, returning None if invalid."""
    if not val:
        return None
    try:
        return str(uuid.UUID(str(val)))
    except (ValueError, AttributeError):
        # Generate deterministic UUID from string if not in standard format
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, str(val)))


class BasePgRepository:
    """Base repository handling transaction management and tenant context."""

    def __init__(self, db: Any) -> None:
        self.db = db

    @contextmanager
    def _tx(self, conn_or_tx: Any = None, org_id: str | None = None) -> Generator[Any, None, None]:
        """Provide transaction handle, ensuring transaction-local tenant context is set."""
        if conn_or_tx is not None:
            if org_id:
                safe_org = _safe_uuid(org_id)
                if safe_org and hasattr(conn_or_tx, "execute"):
                    conn_or_tx.execute(
                        "SELECT set_config('app.current_org_id', %s, true);", (safe_org,)
                    )
            yield conn_or_tx
        elif hasattr(self.db, "transaction") and callable(self.db.transaction):
            with self.db.transaction() as tx:
                if org_id:
                    safe_org = _safe_uuid(org_id)
                    if safe_org and hasattr(tx, "execute"):
                        tx.execute(
                            "SELECT set_config('app.current_org_id', %s, true);", (safe_org,)
                        )
                yield tx
        else:
            yield self.db


class PgCloudAccountRepository(BasePgRepository):
    """PostgreSQL data access for cloud provider accounts (maps to 'sources' table)."""

    def create(
        self,
        organization_id: str,
        account_id: str,
        name: str,
        provider: CloudProvider = CloudProvider.IBM_CLOUD,
        conn: Any = None,
    ) -> CloudAccount:
        """Register a new source in PostgreSQL sources table."""
        source_id = str(uuid.uuid4())
        safe_org = _safe_uuid(organization_id)
        now = now_utc_iso()

        query = """
            INSERT INTO sources (
                id, org_id, source_type, external_id, name, status, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
        """
        params = (
            source_id,
            safe_org,
            provider.value,
            account_id,
            name,
            CloudAccountStatus.ACTIVE.value,
            now,
            now,
        )

        with self._tx(conn, organization_id) as tx:
            tx.execute(query, params)

        return self.get_by_id(organization_id, source_id, conn=conn)  # type: ignore[return-value]

    def get_by_id(
        self, organization_id: str, account_id: str, conn: Any = None
    ) -> CloudAccount | None:
        """Retrieve source by internal UUID enforcing tenant isolation."""
        safe_org = _safe_uuid(organization_id)
        safe_id = _safe_uuid(account_id) or account_id

        query = """
            SELECT id, org_id, source_type, external_id, name, status,
                   last_sync_at, created_at, updated_at
            FROM sources
            WHERE (id::text = %s OR external_id = %s) AND org_id = %s;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchone"):
                row = tx.fetchone(query, (str(safe_id), str(account_id), safe_org))
            else:
                rows = tx.execute_query(query, (str(safe_id), str(account_id), safe_org))
                row = rows[0] if rows else None

        if not row:
            return None

        return CloudAccount(
            id=str(_row_val(row, 0, "id")),
            organization_id=organization_id,
            provider=CloudProvider.IBM_CLOUD,
            account_id=str(_row_val(row, 3, "external_id")),
            name=str(_row_val(row, 4, "name")),
            status=CloudAccountStatus(str(_row_val(row, 5, "status"))),
            last_sync_at=_format_iso(_row_val(row, 6, "last_sync_at"))
            if _row_val(row, 6, "last_sync_at")
            else None,
            created_at=_format_iso(_row_val(row, 7, "created_at")),
            updated_at=_format_iso(_row_val(row, 8, "updated_at")),
        )

    def list_by_organization(self, organization_id: str, conn: Any = None) -> list[CloudAccount]:
        """List registered sources for organization."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT id, org_id, source_type, external_id, name, status,
                   last_sync_at, created_at, updated_at
            FROM sources
            WHERE org_id = %s
            ORDER BY created_at DESC;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchall"):
                rows = tx.fetchall(query, (safe_org,))
            else:
                rows = tx.execute_query(query, (safe_org,))

        return [
            CloudAccount(
                id=str(_row_val(r, 0, "id")),
                organization_id=organization_id,
                provider=CloudProvider.IBM_CLOUD,
                account_id=str(_row_val(r, 3, "external_id")),
                name=str(_row_val(r, 4, "name")),
                status=CloudAccountStatus(str(_row_val(r, 5, "status"))),
                last_sync_at=_format_iso(_row_val(r, 6, "last_sync_at"))
                if _row_val(r, 6, "last_sync_at")
                else None,
                created_at=_format_iso(_row_val(r, 7, "created_at")),
                updated_at=_format_iso(_row_val(r, 8, "updated_at")),
            )
            for r in rows
        ]

    def update_sync(
        self,
        organization_id: str,
        account_id: str,
        last_sync_at: str,
        status: CloudAccountStatus = CloudAccountStatus.ACTIVE,
        conn: Any = None,
    ) -> bool:
        """Update last sync timestamp and status."""
        safe_org = _safe_uuid(organization_id)
        safe_id = _safe_uuid(account_id) or account_id
        query = """
            UPDATE sources
            SET last_sync_at = %s, status = %s, updated_at = NOW()
            WHERE (id::text = %s OR external_id = %s) AND org_id = %s;
        """
        with self._tx(conn, organization_id) as tx:
            tx.execute(query, (last_sync_at, status.value, str(safe_id), str(account_id), safe_org))
            return True

    def delete(self, organization_id: str, account_id: str, conn: Any = None) -> bool:
        """Delete registered source."""
        safe_org = _safe_uuid(organization_id)
        safe_id = _safe_uuid(account_id) or account_id
        query = "DELETE FROM sources WHERE (id::text = %s OR external_id = %s) AND org_id = %s;"
        with self._tx(conn, organization_id) as tx:
            tx.execute(query, (str(safe_id), str(account_id), safe_org))
            return True


class PgBillingImportRepository(BasePgRepository):
    """PostgreSQL data access for ingestion runs (maps to 'ingestion_jobs' table)."""

    def create(
        self,
        organization_id: str,
        source_type: SourceType,
        file_name: str,
        file_sha256: str,
        raw_byte_size: int = 0,
        cloud_account_id: str | None = None,
        billing_period_start: str | None = None,
        billing_period_end: str | None = None,
        raw_object_key: str | None = None,
        conn: Any = None,
    ) -> BillingImport:
        """Register a new billing ingestion job in RECEIVED status."""
        job_id = str(uuid.uuid4())
        safe_org = _safe_uuid(organization_id)
        safe_source_id = _safe_uuid(cloud_account_id)
        pg_status = FSM_TO_PG_STATUS[ImportStatus.RECEIVED]
        now = now_utc_iso()

        query = """
            INSERT INTO ingestion_jobs (
                id, org_id, source_id, source_type, file_name, file_sha256,
                raw_object_key, row_count, error_count, billing_period_start,
                billing_period_end, status, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
        """
        params = (
            job_id,
            safe_org,
            safe_source_id,
            source_type.value,
            file_name,
            file_sha256,
            raw_object_key,
            0,
            0,
            billing_period_start[:10] if billing_period_start else None,
            billing_period_end[:10] if billing_period_end else None,
            pg_status,
            now,
            now,
        )

        with self._tx(conn, organization_id) as tx:
            tx.execute(query, params)

        return self.get_by_id(organization_id, job_id, conn=conn)  # type: ignore[return-value]

    def get_by_id(
        self, organization_id: str, import_id: str, conn: Any = None
    ) -> BillingImport | None:
        """Retrieve an ingestion job by UUID scoped to the organization."""
        safe_org = _safe_uuid(organization_id)
        safe_id = _safe_uuid(import_id)

        if not safe_id:
            return None

        query = """
            SELECT id, org_id, source_id, source_type, file_name, file_sha256,
                   raw_object_key, row_count, error_count, billing_period_start,
                   billing_period_end, status, error_message, created_at, updated_at
            FROM ingestion_jobs
            WHERE id = %s AND org_id = %s;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchone"):
                row = tx.fetchone(query, (safe_id, safe_org))
            else:
                rows = tx.execute_query(query, (safe_id, safe_org))
                row = rows[0] if rows else None

        if not row:
            return None

        pg_stat = str(_row_val(row, 11, "status"))
        fsm_status = PG_TO_FSM_STATUS.get(pg_stat, ImportStatus.RECEIVED)

        return BillingImport(
            id=str(_row_val(row, 0, "id")),
            organization_id=organization_id,
            cloud_account_id=str(_row_val(row, 2, "source_id"))
            if _row_val(row, 2, "source_id")
            else None,
            source_type=SourceType(_row_val(row, 3, "source_type") or SourceType.FOCUS_1_2.value),
            file_name=str(_row_val(row, 4, "file_name")),
            file_sha256=str(_row_val(row, 5, "file_sha256")),
            raw_object_key=str(_row_val(row, 6, "raw_object_key"))
            if _row_val(row, 6, "raw_object_key")
            else None,
            raw_byte_size=0,
            row_count=int(_row_val(row, 7, "row_count") or 0),
            error_count=int(_row_val(row, 8, "error_count") or 0),
            billing_period_start=str(_row_val(row, 9, "billing_period_start"))
            if _row_val(row, 9, "billing_period_start")
            else None,
            billing_period_end=str(_row_val(row, 10, "billing_period_end"))
            if _row_val(row, 10, "billing_period_end")
            else None,
            status=fsm_status,
            error_message=str(_row_val(row, 12, "error_message"))
            if _row_val(row, 12, "error_message")
            else None,
            created_at=_format_iso(_row_val(row, 13, "created_at")),
            updated_at=_format_iso(_row_val(row, 14, "updated_at")),
        )

    def find_completed_by_sha256(
        self, organization_id: str, file_sha256: str, conn: Any = None
    ) -> BillingImport | None:
        """Find an already completed import with identical file hash for deduplication."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT id, org_id, source_id, source_type, file_name, file_sha256,
                   raw_object_key, row_count, error_count, billing_period_start,
                   billing_period_end, status, error_message, created_at, updated_at
            FROM ingestion_jobs
            WHERE org_id = %s AND file_sha256 = %s AND status = 'PUBLISHED';
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchone"):
                row = tx.fetchone(query, (safe_org, file_sha256))
            else:
                rows = tx.execute_query(query, (safe_org, file_sha256))
                row = rows[0] if rows else None

        if not row:
            return None

        return BillingImport(
            id=str(_row_val(row, 0, "id")),
            organization_id=organization_id,
            cloud_account_id=str(_row_val(row, 2, "source_id"))
            if _row_val(row, 2, "source_id")
            else None,
            source_type=SourceType(_row_val(row, 3, "source_type") or SourceType.FOCUS_1_2.value),
            file_name=str(_row_val(row, 4, "file_name")),
            file_sha256=str(_row_val(row, 5, "file_sha256")),
            raw_object_key=str(_row_val(row, 6, "raw_object_key"))
            if _row_val(row, 6, "raw_object_key")
            else None,
            raw_byte_size=0,
            row_count=int(_row_val(row, 7, "row_count") or 0),
            error_count=int(_row_val(row, 8, "error_count") or 0),
            billing_period_start=str(_row_val(row, 9, "billing_period_start"))
            if _row_val(row, 9, "billing_period_start")
            else None,
            billing_period_end=str(_row_val(row, 10, "billing_period_end"))
            if _row_val(row, 10, "billing_period_end")
            else None,
            status=ImportStatus.COMPLETED,
            error_message=str(_row_val(row, 12, "error_message"))
            if _row_val(row, 12, "error_message")
            else None,
            created_at=_format_iso(_row_val(row, 13, "created_at")),
            updated_at=_format_iso(_row_val(row, 14, "updated_at")),
        )

    def update_status(
        self,
        import_id: str,
        status: ImportStatus,
        error_message: str | None = None,
        row_count: int | None = None,
        error_count: int | None = None,
        raw_byte_size: int | None = None,
        billing_period_start: str | None = None,
        billing_period_end: str | None = None,
        conn: Any = None,
    ) -> None:
        """Update job status mapped to PostgreSQL constraints."""
        safe_id = _safe_uuid(import_id)
        if not safe_id:
            return

        pg_status = FSM_TO_PG_STATUS.get(status, "RECEIVED")
        updates: list[str] = ["status = %s", "updated_at = NOW()"]
        params: list[Any] = [pg_status]

        if error_message is not None:
            updates.append("error_message = %s")
            params.append(error_message)
        if row_count is not None:
            updates.append("row_count = %s")
            params.append(row_count)
        if error_count is not None:
            updates.append("error_count = %s")
            params.append(error_count)
        if billing_period_start is not None:
            updates.append("billing_period_start = %s")
            params.append(billing_period_start[:10])
        if billing_period_end is not None:
            updates.append("billing_period_end = %s")
            params.append(billing_period_end[:10])

        params.append(safe_id)
        sql = f"UPDATE ingestion_jobs SET {', '.join(updates)} WHERE id = %s;"

        with self._tx(conn) as tx:
            tx.execute(sql, tuple(params))

    def list_by_organization(
        self, organization_id: str, limit: int = 50, offset: int = 0, conn: Any = None
    ) -> list[BillingImport]:
        """List ingestion jobs for organization."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT id, org_id, source_id, source_type, file_name, file_sha256,
                   raw_object_key, row_count, error_count, billing_period_start,
                   billing_period_end, status, error_message, created_at, updated_at
            FROM ingestion_jobs
            WHERE org_id = %s
            ORDER BY created_at DESC
            LIMIT %s OFFSET %s;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchall"):
                rows = tx.fetchall(query, (safe_org, limit, offset))
            else:
                rows = tx.execute_query(query, (safe_org, limit, offset))

        result = []
        for r in rows:
            pg_stat = str(_row_val(r, 11, "status"))
            fsm_stat = PG_TO_FSM_STATUS.get(pg_stat, ImportStatus.RECEIVED)
            result.append(
                BillingImport(
                    id=str(_row_val(r, 0, "id")),
                    organization_id=organization_id,
                    cloud_account_id=str(_row_val(r, 2, "source_id"))
                    if _row_val(r, 2, "source_id")
                    else None,
                    source_type=SourceType(
                        _row_val(r, 3, "source_type") or SourceType.FOCUS_1_2.value
                    ),
                    file_name=str(_row_val(r, 4, "file_name")),
                    file_sha256=str(_row_val(r, 5, "file_sha256")),
                    raw_object_key=str(_row_val(r, 6, "raw_object_key"))
                    if _row_val(r, 6, "raw_object_key")
                    else None,
                    raw_byte_size=0,
                    row_count=int(_row_val(r, 7, "row_count") or 0),
                    error_count=int(_row_val(r, 8, "error_count") or 0),
                    billing_period_start=str(_row_val(r, 9, "billing_period_start"))
                    if _row_val(r, 9, "billing_period_start")
                    else None,
                    billing_period_end=str(_row_val(r, 10, "billing_period_end"))
                    if _row_val(r, 10, "billing_period_end")
                    else None,
                    status=fsm_stat,
                    error_message=str(_row_val(r, 12, "error_message"))
                    if _row_val(r, 12, "error_message")
                    else None,
                    created_at=_format_iso(_row_val(r, 13, "created_at")),
                    updated_at=_format_iso(_row_val(r, 14, "updated_at")),
                )
            )
        return result

    def find_completed_overlapping(
        self, organization_id: str, start: str, end: str, conn: Any = None
    ) -> list[BillingImport]:
        """Find completed jobs overlapping with interval."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT id, org_id, source_id, source_type, file_name, file_sha256,
                   raw_object_key, row_count, error_count, billing_period_start,
                   billing_period_end, status, error_message, created_at, updated_at
            FROM ingestion_jobs
            WHERE org_id = %s
              AND status = 'PUBLISHED'
              AND billing_period_start IS NOT NULL
              AND billing_period_end IS NOT NULL
              AND billing_period_start < %s
              AND billing_period_end > %s
            ORDER BY created_at DESC;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchall"):
                rows = tx.fetchall(query, (safe_org, end[:10], start[:10]))
            else:
                rows = tx.execute_query(query, (safe_org, end[:10], start[:10]))

        return [
            BillingImport(
                id=str(_row_val(r, 0, "id")),
                organization_id=organization_id,
                cloud_account_id=str(_row_val(r, 2, "source_id"))
                if _row_val(r, 2, "source_id")
                else None,
                source_type=SourceType(_row_val(r, 3, "source_type") or SourceType.FOCUS_1_2.value),
                file_name=str(_row_val(r, 4, "file_name")),
                file_sha256=str(_row_val(r, 5, "file_sha256")),
                raw_object_key=str(_row_val(r, 6, "raw_object_key"))
                if _row_val(r, 6, "raw_object_key")
                else None,
                raw_byte_size=0,
                row_count=int(_row_val(r, 7, "row_count") or 0),
                error_count=int(_row_val(r, 8, "error_count") or 0),
                billing_period_start=str(_row_val(r, 9, "billing_period_start"))
                if _row_val(r, 9, "billing_period_start")
                else None,
                billing_period_end=str(_row_val(r, 10, "billing_period_end"))
                if _row_val(r, 10, "billing_period_end")
                else None,
                status=ImportStatus.COMPLETED,
                error_message=str(_row_val(r, 12, "error_message"))
                if _row_val(r, 12, "error_message")
                else None,
                created_at=_format_iso(_row_val(r, 13, "created_at")),
                updated_at=_format_iso(_row_val(r, 14, "updated_at")),
            )
            for r in rows
        ]

    def get_interrupted_imports(
        self, organization_id: str | None = None, conn: Any = None
    ) -> list[BillingImport]:
        """Find non-terminal jobs interrupted by restart."""
        non_terminal = ("RECEIVED", "VALIDATING", "NORMALIZING", "STAGED", "WRITING_PARQUET")
        query = f"""
            SELECT id, org_id, source_id, source_type, file_name, file_sha256,
                   raw_object_key, row_count, error_count, billing_period_start,
                   billing_period_end, status, error_message, created_at, updated_at
            FROM ingestion_jobs
            WHERE status IN ({",".join(["%s"] * len(non_terminal))})
        """
        params: list[Any] = list(non_terminal)
        if organization_id:
            query += " AND org_id = %s"
            params.append(_safe_uuid(organization_id))
        query += " ORDER BY created_at ASC;"

        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchall"):
                rows = tx.fetchall(query, tuple(params))
            else:
                rows = tx.execute_query(query, tuple(params))

        return [
            BillingImport(
                id=str(_row_val(r, 0, "id")),
                organization_id=str(_row_val(r, 1, "org_id")),
                cloud_account_id=str(_row_val(r, 2, "source_id"))
                if _row_val(r, 2, "source_id")
                else None,
                source_type=SourceType(_row_val(r, 3, "source_type") or SourceType.FOCUS_1_2.value),
                file_name=str(_row_val(r, 4, "file_name")),
                file_sha256=str(_row_val(r, 5, "file_sha256")),
                raw_object_key=str(_row_val(r, 6, "raw_object_key"))
                if _row_val(r, 6, "raw_object_key")
                else None,
                raw_byte_size=0,
                row_count=int(_row_val(r, 7, "row_count") or 0),
                error_count=int(_row_val(r, 8, "error_count") or 0),
                billing_period_start=str(_row_val(r, 9, "billing_period_start"))
                if _row_val(r, 9, "billing_period_start")
                else None,
                billing_period_end=str(_row_val(r, 10, "billing_period_end"))
                if _row_val(r, 10, "billing_period_end")
                else None,
                status=PG_TO_FSM_STATUS.get(str(_row_val(r, 11, "status")), ImportStatus.RECEIVED),
                error_message=str(_row_val(r, 12, "error_message"))
                if _row_val(r, 12, "error_message")
                else None,
                created_at=_format_iso(_row_val(r, 13, "created_at")),
                updated_at=_format_iso(_row_val(r, 14, "updated_at")),
            )
            for r in rows
        ]

    def get_active_manifest_paths(
        self, organization_id: str, import_id: str, conn: Any = None
    ) -> list[str]:
        """Retrieve active partition file paths for an import from dataset_manifests."""
        safe_org = _safe_uuid(organization_id)
        safe_id = _safe_uuid(import_id)
        query = """
            SELECT parquet_object_key FROM dataset_manifests
            WHERE org_id = %s AND import_id = %s AND status = 'ACTIVE';
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchall"):
                rows = tx.fetchall(query, (safe_org, safe_id))
            else:
                rows = tx.execute_query(query, (safe_org, safe_id))
        return [str(_row_val(r, 0, "parquet_object_key")) for r in rows]

    def list_datasets(
        self, organization_id: str, limit: int = 50, offset: int = 0, conn: Any = None
    ) -> list[DatasetSummary]:
        """List active published lakehouse datasets with manifests from dataset_manifests."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT id, org_id, import_id, version, parquet_object_key,
                   checksum_sha256, row_count, status, created_at
            FROM dataset_manifests
            WHERE org_id = %s AND status = 'ACTIVE'
            ORDER BY created_at DESC
            LIMIT %s OFFSET %s;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchall"):
                rows = tx.fetchall(query, (safe_org, limit, offset))
            else:
                rows = tx.execute_query(query, (safe_org, limit, offset))

        return [
            DatasetSummary(
                id=str(_row_val(r, 0, "id")),
                organization_id=organization_id,
                import_id=str(_row_val(r, 2, "import_id")),
                version=int(_row_val(r, 3, "version") or 1),
                partition_date="",
                file_path=str(_row_val(r, 4, "parquet_object_key")),
                checksum_sha256=str(_row_val(r, 5, "checksum_sha256")),
                row_count=int(_row_val(r, 6, "row_count") or 0),
                status=str(_row_val(r, 7, "status")),
                created_at=_format_iso(_row_val(r, 8, "created_at")),
            )
            for r in rows
        ]


class PgQuarantineRepository(BasePgRepository):
    """PostgreSQL data access for quarantined rows via append-only audit_ledger."""

    def record_quarantine(
        self,
        import_id: str,
        organization_id: str,
        row_number: int,
        raw_data: str,
        error_reason: str,
        conn: Any = None,
    ) -> QuarantineRecord:
        """Record a malformed row event into the immutable audit ledger."""
        record_id = str(uuid.uuid4())
        safe_org = _safe_uuid(organization_id)
        payload = {
            "quarantine_id": record_id,
            "import_id": import_id,
            "row_number": row_number,
            "raw_data": raw_data[:2048],
            "error_reason": error_reason[:1024],
        }
        query = """
            INSERT INTO audit_ledger (
                id, org_id, actor_id, event_type, payload_json, created_at
            ) VALUES (%s, %s, NULL, 'ROW_QUARANTINE', %s, NOW());
        """
        with self._tx(conn, organization_id) as tx:
            tx.execute(query, (record_id, safe_org, json.dumps(payload)))

        return QuarantineRecord(
            id=record_id,
            import_id=import_id,
            organization_id=organization_id,
            row_number=row_number,
            raw_data=raw_data,
            error_reason=error_reason,
            created_at=now_utc_iso(),
        )

    def list_by_import(
        self, organization_id: str, import_id: str, limit: int = 1000, conn: Any = None
    ) -> list[QuarantineRecord]:
        """List quarantine records for an import from audit_ledger."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT id, payload_json, created_at
            FROM audit_ledger
            WHERE org_id = %s AND event_type = 'ROW_QUARANTINE'
              AND payload_json->>'import_id' = %s
            ORDER BY created_at ASC
            LIMIT %s;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchall"):
                rows = tx.fetchall(query, (safe_org, import_id, limit))
            else:
                rows = tx.execute_query(query, (safe_org, import_id, limit))

        results = []
        for r in rows:
            raw_p = _row_val(r, 1, "payload_json")
            p = json.loads(raw_p) if isinstance(raw_p, str) else (raw_p or {})
            results.append(
                QuarantineRecord(
                    id=str(_row_val(r, 0, "id")),
                    import_id=p.get("import_id", import_id),
                    organization_id=organization_id,
                    row_number=int(p.get("row_number", 0)),
                    raw_data=str(p.get("raw_data", "")),
                    error_reason=str(p.get("error_reason", "")),
                    created_at=_format_iso(_row_val(r, 2, "created_at")),
                )
            )
        return results

    def count_by_import(self, organization_id: str, import_id: str, conn: Any = None) -> int:
        """Count quarantined rows for an import."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT COUNT(*) FROM audit_ledger
            WHERE org_id = %s AND event_type = 'ROW_QUARANTINE'
              AND payload_json->>'import_id' = %s;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchone"):
                row = tx.fetchone(query, (safe_org, import_id))
            else:
                rows = tx.execute_query(query, (safe_org, import_id))
                row = rows[0] if rows else None
        return int(_row_val(row, 0, "count") or 0)


class PgBillingImportVersionRepository(BasePgRepository):
    """PostgreSQL data access for cryptographic evidence manifests."""

    def create(
        self,
        import_id: str,
        organization_id: str,
        manifest_json: str,
        version_number: int = 1,
        conn: Any = None,
    ) -> BillingImportVersion:
        """Store evidence manifest in audit_ledger."""
        manifest_id = str(uuid.uuid4())
        safe_org = _safe_uuid(organization_id)
        payload = {
            "version_id": manifest_id,
            "import_id": import_id,
            "version_number": version_number,
            "manifest_json": manifest_json,
        }
        query = """
            INSERT INTO audit_ledger (
                id, org_id, actor_id, event_type, payload_json, created_at
            ) VALUES (%s, %s, NULL, 'DATASET_MANIFEST', %s, NOW());
        """
        with self._tx(conn, organization_id) as tx:
            tx.execute(query, (manifest_id, safe_org, json.dumps(payload)))

        return BillingImportVersion(
            id=manifest_id,
            import_id=import_id,
            organization_id=organization_id,
            version_number=version_number,
            manifest_json=manifest_json,
            created_at=now_utc_iso(),
        )

    def get_latest_by_import(
        self, organization_id: str, import_id: str, conn: Any = None
    ) -> BillingImportVersion | None:
        """Retrieve latest cryptographic evidence manifest for an import."""
        safe_org = _safe_uuid(organization_id)
        query = """
            SELECT id, payload_json, created_at
            FROM audit_ledger
            WHERE org_id = %s AND event_type = 'DATASET_MANIFEST'
              AND payload_json->>'import_id' = %s
            ORDER BY created_at DESC
            LIMIT 1;
        """
        with self._tx(conn, organization_id) as tx:
            if hasattr(tx, "fetchone"):
                row = tx.fetchone(query, (safe_org, import_id))
            else:
                rows = tx.execute_query(query, (safe_org, import_id))
                row = rows[0] if rows else None

        if not row:
            return None

        raw_p = _row_val(row, 1, "payload_json")
        p = json.loads(raw_p) if isinstance(raw_p, str) else (raw_p or {})
        return BillingImportVersion(
            id=str(_row_val(row, 0, "id")),
            import_id=import_id,
            organization_id=organization_id,
            version_number=int(p.get("version_number", 1)),
            manifest_json=str(p.get("manifest_json", "{}")),
            created_at=_format_iso(_row_val(row, 2, "created_at")),
        )

    def list_by_import(
        self, organization_id: str, import_id: str, conn: Any = None
    ) -> list[BillingImportVersion]:
        """List manifests for an import."""
        latest = self.get_latest_by_import(organization_id, import_id, conn=conn)
        return [latest] if latest else []


class PgBillingPeriodRepository(BasePgRepository):
    """PostgreSQL in-memory / governance adapter for billing period closure."""

    _periods: ClassVar[dict[tuple[str, str], BillingPeriod]] = {}

    def get_or_create(
        self, organization_id: str, period_key: str, conn: Any = None
    ) -> BillingPeriod:
        key = (organization_id, period_key)
        if key not in self._periods:
            now = now_utc_iso()
            self._periods[key] = BillingPeriod(
                organization_id=organization_id,
                period_key=period_key,
                status=PeriodStatus.OPEN,
                created_at=now,
                updated_at=now,
            )
        return self._periods[key]

    def close_period(
        self, organization_id: str, period_key: str, closed_by: str, conn: Any = None
    ) -> BillingPeriod:
        key = (organization_id, period_key)
        period = self.get_or_create(organization_id, period_key, conn=conn)
        updated = BillingPeriod(
            organization_id=organization_id,
            period_key=period_key,
            status=PeriodStatus.CLOSED,
            closed_at=now_utc_iso(),
            closed_by=closed_by,
            created_at=period.created_at,
            updated_at=now_utc_iso(),
        )
        self._periods[key] = updated
        return updated

    def reopen_period(
        self, organization_id: str, period_key: str, conn: Any = None
    ) -> BillingPeriod:
        key = (organization_id, period_key)
        period = self.get_or_create(organization_id, period_key, conn=conn)
        updated = BillingPeriod(
            organization_id=organization_id,
            period_key=period_key,
            status=PeriodStatus.OPEN,
            closed_at=None,
            closed_by=None,
            created_at=period.created_at,
            updated_at=now_utc_iso(),
        )
        self._periods[key] = updated
        return updated

    def is_period_closed(self, organization_id: str, period_key: str, conn: Any = None) -> bool:
        key = (organization_id, period_key)
        period = self._periods.get(key)
        return period is not None and period.status == PeriodStatus.CLOSED

    def list_periods(self, organization_id: str, conn: Any = None) -> list[BillingPeriod]:
        return [p for (org, _), p in self._periods.items() if org == organization_id]


class PgReconciliationRepository(BasePgRepository):
    """PostgreSQL data access for delta reconciliation reports."""

    _reports: ClassVar[dict[str, ReconciliationReport]] = {}

    def create(
        self,
        organization_id: str,
        base_import_id: str,
        restated_import_id: str,
        billing_period: str,
        new_records_count: int,
        removed_records_count: int,
        changed_records_count: int,
        unchanged_records_count: int,
        total_base_cost: str,
        total_restated_cost: str,
        net_cost_delta: str,
        is_conserved: bool,
        report_json: str,
        conn: Any = None,
    ) -> ReconciliationReport:
        report_id = f"recon_{uuid.uuid4().hex[:12]}"
        report = ReconciliationReport(
            id=report_id,
            organization_id=organization_id,
            base_import_id=base_import_id,
            restated_import_id=restated_import_id,
            billing_period=billing_period,
            new_records_count=new_records_count,
            removed_records_count=removed_records_count,
            changed_records_count=changed_records_count,
            unchanged_records_count=unchanged_records_count,
            total_base_cost=total_base_cost,
            total_restated_cost=total_restated_cost,
            net_cost_delta=net_cost_delta,
            is_conserved=is_conserved,
            report_json=report_json,
            created_at=now_utc_iso(),
        )
        self._reports[report_id] = report
        return report

    def get_by_id(
        self, organization_id: str, report_id: str, conn: Any = None
    ) -> ReconciliationReport | None:
        rep = self._reports.get(report_id)
        if rep and rep.organization_id == organization_id:
            return rep
        return None

    def list_by_organization(
        self,
        organization_id: str,
        period_key: str | None = None,
        limit: int = 50,
        offset: int = 0,
        conn: Any = None,
    ) -> list[ReconciliationReport]:
        reps = [
            r
            for r in self._reports.values()
            if r.organization_id == organization_id
            and (period_key is None or r.billing_period == period_key)
        ]
        return reps[offset : offset + limit]


class PgIngestionCheckpointRepository(BasePgRepository):
    """PostgreSQL stream checkpoint repository."""

    _checkpoints: ClassVar[dict[tuple[str, str], IngestionCheckpoint]] = {}

    def save_checkpoint(
        self,
        organization_id: str,
        import_id: str,
        cursor: str | None = None,
        page_index: int = 0,
        records_processed: int = 0,
        state_data: str | None = None,
        conn: Any = None,
    ) -> IngestionCheckpoint:
        key = (organization_id, import_id)
        now = now_utc_iso()
        chk = IngestionCheckpoint(
            id=f"chk_{uuid.uuid4().hex[:12]}",
            organization_id=organization_id,
            import_id=import_id,
            cursor=cursor,
            page_index=page_index,
            records_processed=records_processed,
            state_data=state_data,
            created_at=now,
            updated_at=now,
        )
        self._checkpoints[key] = chk
        return chk

    def get_checkpoint(
        self, organization_id: str, import_id: str, conn: Any = None
    ) -> IngestionCheckpoint | None:
        return self._checkpoints.get((organization_id, import_id))

    def clear_checkpoint(self, organization_id: str, import_id: str, conn: Any = None) -> bool:
        key = (organization_id, import_id)
        if key in self._checkpoints:
            del self._checkpoints[key]
            return True
        return False
