"""Storage Repositories for Billing Ingestion Domain.

Provides transactional CRUD access for:
- Cloud accounts
- Ingestion lifecycle state machine runs
- Quarantine error records
- Cryptographic evidence manifests
- Parquet partition catalogs
"""

import logging
import uuid
from typing import Any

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
from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.ingestion.repositories")


class CloudAccountRepository:
    """Manages persistence of cloud provider account connections."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def create(
        self,
        organization_id: str,
        account_id: str,
        name: str,
        provider: CloudProvider = CloudProvider.IBM_CLOUD,
    ) -> CloudAccount:
        """Create and store a new cloud account."""
        acc_id = f"ca_{uuid.uuid4().hex[:12]}"
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO cloud_accounts (
                    id, organization_id, provider, account_id, name, status
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    acc_id,
                    organization_id,
                    provider.value,
                    account_id,
                    name,
                    CloudAccountStatus.ACTIVE.value,
                ),
            )
        return self.get_by_id(organization_id, acc_id)  # type: ignore[return-value]

    def get_by_id(self, organization_id: str, account_id: str) -> CloudAccount | None:
        """Retrieve a cloud account by internal ID enforcing tenant isolation."""
        row = self.db.execute_one(
            """
            SELECT id, organization_id, provider, account_id, name, status,
                   last_sync_at, created_at, updated_at
            FROM cloud_accounts
            WHERE id = ? AND organization_id = ?;
            """,
            (account_id, organization_id),
        )
        if not row:
            return None
        return CloudAccount(**dict(row))

    def list_by_organization(self, organization_id: str) -> list[CloudAccount]:
        """List all registered cloud accounts for an organization."""
        rows = self.db.execute_query(
            """
            SELECT id, organization_id, provider, account_id, name, status,
                   last_sync_at, created_at, updated_at
            FROM cloud_accounts
            WHERE organization_id = ?
            ORDER BY created_at DESC;
            """,
            (organization_id,),
        )
        return [CloudAccount(**dict(r)) for r in rows]

    def update_sync(
        self,
        organization_id: str,
        account_id: str,
        last_sync_at: str,
        status: CloudAccountStatus = CloudAccountStatus.ACTIVE,
    ) -> bool:
        """Update last sync timestamp and status."""
        with self.db.transaction() as conn:
            cursor = conn.execute(
                """
                UPDATE cloud_accounts
                SET last_sync_at = ?, status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND organization_id = ?;
                """,
                (last_sync_at, status.value, account_id, organization_id),
            )
            return cursor.rowcount > 0

    def delete(self, organization_id: str, account_id: str) -> bool:
        """Delete a registered cloud account."""
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM cloud_accounts WHERE id = ? AND organization_id = ?;",
                (account_id, organization_id),
            )
            return cursor.rowcount > 0


class BillingImportRepository:
    """Manages transactional state transitions for billing ingestion runs."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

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
    ) -> BillingImport:
        """Register a new billing ingestion job in the RECEIVED state."""
        import_id = f"imp_{uuid.uuid4().hex[:12]}"
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO billing_imports (
                    id, organization_id, cloud_account_id, source_type,
                    file_name, file_sha256, raw_byte_size, status,
                    billing_period_start, billing_period_end, raw_object_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    import_id,
                    organization_id,
                    cloud_account_id,
                    source_type.value,
                    file_name,
                    file_sha256,
                    raw_byte_size,
                    ImportStatus.RECEIVED.value,
                    billing_period_start,
                    billing_period_end,
                    raw_object_key,
                ),
            )
        return self.get_by_id(organization_id, import_id)  # type: ignore[return-value]

    def get_by_id(self, organization_id: str, import_id: str) -> BillingImport | None:
        """Retrieve an import job by ID scoped strictly to the organization."""
        row = self.db.execute_one(
            """
            SELECT id, organization_id, cloud_account_id, source_type,
                   file_name, file_sha256, raw_object_key, raw_byte_size, row_count,
                   error_count, billing_period_start, billing_period_end,
                   status, error_message, created_at, updated_at
            FROM billing_imports
            WHERE id = ? AND organization_id = ?;
            """,
            (import_id, organization_id),
        )
        if not row:
            return None
        return BillingImport(**dict(row))

    def find_completed_by_sha256(
        self, organization_id: str, file_sha256: str
    ) -> BillingImport | None:
        """Find an already completed import with identical file hash for deduplication."""
        row = self.db.execute_one(
            """
            SELECT id, organization_id, cloud_account_id, source_type,
                   file_name, file_sha256, raw_object_key, raw_byte_size, row_count,
                   error_count, billing_period_start, billing_period_end,
                   status, error_message, created_at, updated_at
            FROM billing_imports
            WHERE organization_id = ? AND file_sha256 = ?
              AND status IN ('COMPLETED', 'COMPLETED_WITH_WARNINGS');
            """,
            (organization_id, file_sha256),
        )
        if not row:
            return None
        return BillingImport(**dict(row))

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
    ) -> None:
        """Update import job status and optional metrics."""
        updates: list[str] = ["status = ?", "updated_at = CURRENT_TIMESTAMP"]
        params: list[Any] = [status.value]

        if error_message is not None:
            updates.append("error_message = ?")
            params.append(error_message)
        if row_count is not None:
            updates.append("row_count = ?")
            params.append(row_count)
        if error_count is not None:
            updates.append("error_count = ?")
            params.append(error_count)
        if raw_byte_size is not None:
            updates.append("raw_byte_size = ?")
            params.append(raw_byte_size)
        if billing_period_start is not None:
            updates.append("billing_period_start = ?")
            params.append(billing_period_start)
        if billing_period_end is not None:
            updates.append("billing_period_end = ?")
            params.append(billing_period_end)

        params.append(import_id)
        sql = f"UPDATE billing_imports SET {', '.join(updates)} WHERE id = ?;"

        with self.db.transaction() as conn:
            conn.execute(sql, tuple(params))

    def list_by_organization(
        self, organization_id: str, limit: int = 50, offset: int = 0
    ) -> list[BillingImport]:
        """List ingestion jobs for an organization with pagination."""
        rows = self.db.execute_query(
            """
            SELECT id, organization_id, cloud_account_id, source_type,
                   file_name, file_sha256, raw_object_key, raw_byte_size, row_count,
                   error_count, billing_period_start, billing_period_end,
                   status, error_message, created_at, updated_at
            FROM billing_imports
            WHERE organization_id = ?
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?;
            """,
            (organization_id, limit, offset),
        )
        return [BillingImport(**dict(r)) for r in rows]

    def find_completed_overlapping(
        self, organization_id: str, start: str, end: str
    ) -> list[BillingImport]:
        """Find completed imports that overlap with the given billing interval."""
        rows = self.db.execute_query(
            """
            SELECT id, organization_id, cloud_account_id, source_type,
                   file_name, file_sha256, raw_object_key, raw_byte_size, row_count,
                   error_count, billing_period_start, billing_period_end,
                   status, error_message, created_at, updated_at
            FROM billing_imports
            WHERE organization_id = ?
              AND status IN ('COMPLETED', 'COMPLETED_WITH_WARNINGS')
              AND billing_period_start IS NOT NULL
              AND billing_period_end IS NOT NULL
              AND billing_period_start < ?
              AND billing_period_end > ?
            ORDER BY created_at DESC;
            """,
            (organization_id, end, start),
        )
        return [BillingImport(**dict(r)) for r in rows]

    def get_interrupted_imports(self, organization_id: str | None = None) -> list[BillingImport]:
        """Find imports currently in non-terminal states that were interrupted by crash/restart."""
        non_terminal_statuses = (
            ImportStatus.RECEIVED.value,
            ImportStatus.FILE_VALIDATION.value,
            ImportStatus.FORMAT_DETECTION.value,
            ImportStatus.VERSION_DETECTION.value,
            ImportStatus.SCHEMA_MAPPING.value,
            ImportStatus.STRUCTURAL_VALIDATION.value,
            ImportStatus.SEMANTIC_VALIDATION.value,
            ImportStatus.DUPLICATE_ANALYSIS.value,
            ImportStatus.NORMALIZATION.value,
            ImportStatus.STAGING.value,
            ImportStatus.PERSISTENCE.value,
            ImportStatus.VERIFICATION.value,
            ImportStatus.EVIDENCE_GENERATION.value,
        )
        placeholders = ",".join("?" for _ in non_terminal_statuses)
        if organization_id:
            query = f"""
                SELECT id, organization_id, cloud_account_id, source_type,
                       file_name, file_sha256, raw_object_key, raw_byte_size, row_count,
                       error_count, billing_period_start, billing_period_end,
                       status, error_message, created_at, updated_at
                FROM billing_imports
                WHERE organization_id = ? AND status IN ({placeholders})
                ORDER BY created_at ASC;
            """
            params: list[Any] = [organization_id, *non_terminal_statuses]
        else:
            query = f"""
                SELECT id, organization_id, cloud_account_id, source_type,
                       file_name, file_sha256, raw_object_key, raw_byte_size, row_count,
                       error_count, billing_period_start, billing_period_end,
                       status, error_message, created_at, updated_at
                FROM billing_imports
                WHERE status IN ({placeholders})
                ORDER BY created_at ASC;
            """
            params = list(non_terminal_statuses)

        rows = self.db.execute_query(query, tuple(params))
        return [BillingImport(**dict(r)) for r in rows]

    def get_active_manifest_paths(self, organization_id: str, import_id: str) -> list[str]:
        """Retrieve active partition file paths for an import job."""
        rows = self.db.execute_query(
            """
            SELECT file_path FROM parquet_manifest
            WHERE organization_id = ? AND import_id = ? AND status = 'ACTIVE';
            """,
            (organization_id, import_id),
        )
        return [str(r["file_path"]) for r in rows]

    def list_datasets(
        self, organization_id: str, limit: int = 50, offset: int = 0
    ) -> list[DatasetSummary]:
        """List active published lakehouse datasets with manifests."""
        rows = self.db.execute_query(
            """
            SELECT id, organization_id, import_id, 1 as version, partition_date,
                   file_path, checksum_sha256, row_count, status, created_at
            FROM parquet_manifest
            WHERE organization_id = ? AND status = 'ACTIVE'
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?;
            """,
            (organization_id, limit, offset),
        )
        return [DatasetSummary(**dict(r)) for r in rows]


class QuarantineRepository:
    """Manages records for malformed source rows diverted to quarantine."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def record_quarantine(
        self,
        import_id: str,
        organization_id: str,
        row_number: int,
        raw_data: str,
        error_reason: str,
    ) -> QuarantineRecord:
        """Store a quarantined row entry."""
        rec_id = f"qr_{uuid.uuid4().hex[:12]}"
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO import_quarantine_records (
                    id, import_id, organization_id, row_number, raw_data, error_reason
                ) VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    rec_id,
                    import_id,
                    organization_id,
                    row_number,
                    raw_data[:2000],
                    error_reason[:500],
                ),
            )
        return QuarantineRecord(
            id=rec_id,
            import_id=import_id,
            organization_id=organization_id,
            row_number=row_number,
            raw_data=raw_data[:2000],
            error_reason=error_reason[:500],
            created_at="",
        )

    def list_by_import(self, organization_id: str, import_id: str) -> list[QuarantineRecord]:
        """Retrieve all quarantined records for a given import."""
        rows = self.db.execute_query(
            """
            SELECT id, import_id, organization_id, row_number, raw_data, error_reason, created_at
            FROM import_quarantine_records
            WHERE import_id = ? AND organization_id = ?
            ORDER BY row_number ASC;
            """,
            (import_id, organization_id),
        )
        return [QuarantineRecord(**dict(r)) for r in rows]


class BillingImportVersionRepository:
    """Stores and retrieves signed cryptographic manifests for completed imports."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def create(
        self,
        import_id: str,
        organization_id: str,
        manifest_json: str,
        version_number: int = 1,
    ) -> BillingImportVersion:
        """Persist a cryptographic manifest version."""
        ver_id = f"biv_{uuid.uuid4().hex[:12]}"
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO billing_import_versions (
                    id, import_id, organization_id, version_number, manifest_json
                ) VALUES (?, ?, ?, ?, ?);
                """,
                (ver_id, import_id, organization_id, version_number, manifest_json),
            )
        row = self.db.execute_one(
            "SELECT id, import_id, organization_id, version_number, manifest_json, created_at "
            "FROM billing_import_versions WHERE id = ?;",
            (ver_id,),
        )
        return BillingImportVersion(**dict(row))  # type: ignore[arg-type]

    def get_latest_by_import(
        self, organization_id: str, import_id: str
    ) -> BillingImportVersion | None:
        """Retrieve latest manifest version for an import."""
        row = self.db.execute_one(
            """
            SELECT id, import_id, organization_id, version_number, manifest_json, created_at
            FROM billing_import_versions
            WHERE import_id = ? AND organization_id = ?
            ORDER BY version_number DESC
            LIMIT 1;
            """,
            (import_id, organization_id),
        )
        if not row:
            return None
        return BillingImportVersion(**dict(row))


class BillingPeriodRepository:
    """Manages calendar billing periods and closed-period governance."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def get_period(self, organization_id: str, period_key: str) -> BillingPeriod | None:
        """Retrieve billing period record."""
        row = self.db.execute_one(
            """
            SELECT organization_id, period_key, status, closed_at, closed_by,
                   created_at, updated_at
            FROM billing_periods
            WHERE organization_id = ? AND period_key = ?;
            """,
            (organization_id, period_key),
        )
        if not row:
            return None
        return BillingPeriod(**dict(row))

    def list_periods(self, organization_id: str) -> list[BillingPeriod]:
        """List all tracked billing periods for an organization."""
        rows = self.db.execute_query(
            """
            SELECT organization_id, period_key, status, closed_at, closed_by,
                   created_at, updated_at
            FROM billing_periods
            WHERE organization_id = ?
            ORDER BY period_key DESC;
            """,
            (organization_id,),
        )
        return [BillingPeriod(**dict(r)) for r in rows]

    def close_period(self, organization_id: str, period_key: str, closed_by: str) -> BillingPeriod:
        """Formally close a billing period, prohibiting in-place restatements."""
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO billing_periods (
                    organization_id, period_key, status, closed_at, closed_by
                ) VALUES (?, ?, ?, CURRENT_TIMESTAMP, ?)
                ON CONFLICT(organization_id, period_key) DO UPDATE SET
                    status = excluded.status,
                    closed_at = CURRENT_TIMESTAMP,
                    closed_by = excluded.closed_by,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    organization_id,
                    period_key,
                    PeriodStatus.CLOSED.value,
                    closed_by,
                ),
            )
        period = self.get_period(organization_id, period_key)
        assert period is not None
        return period

    def reopen_period(self, organization_id: str, period_key: str) -> BillingPeriod:
        """Reopen a previously closed billing period."""
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO billing_periods (
                    organization_id, period_key, status, closed_at, closed_by
                ) VALUES (?, ?, ?, NULL, NULL)
                ON CONFLICT(organization_id, period_key) DO UPDATE SET
                    status = excluded.status,
                    closed_at = NULL,
                    closed_by = NULL,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    organization_id,
                    period_key,
                    PeriodStatus.OPEN.value,
                ),
            )
        period = self.get_period(organization_id, period_key)
        assert period is not None
        return period

    def is_period_closed(self, organization_id: str, period_key: str) -> bool:
        """Check whether a billing period is currently closed."""
        period = self.get_period(organization_id, period_key)
        if not period:
            return False
        return period.status == PeriodStatus.CLOSED


class ReconciliationRepository:
    """Stores delta reconciliation reports comparing import versions."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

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
    ) -> ReconciliationReport:
        """Store a delta reconciliation report."""
        report_id = f"recon_{uuid.uuid4().hex[:12]}"
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO reconciliation_reports (
                    id, organization_id, base_import_id, restated_import_id,
                    billing_period, new_records_count, removed_records_count,
                    changed_records_count, unchanged_records_count,
                    total_base_cost, total_restated_cost, net_cost_delta,
                    is_conserved, report_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    report_id,
                    organization_id,
                    base_import_id,
                    restated_import_id,
                    billing_period,
                    new_records_count,
                    removed_records_count,
                    changed_records_count,
                    unchanged_records_count,
                    total_base_cost,
                    total_restated_cost,
                    net_cost_delta,
                    1 if is_conserved else 0,
                    report_json,
                ),
            )
        report = self.get_by_id(organization_id, report_id)
        assert report is not None
        return report

    def get_by_id(self, organization_id: str, report_id: str) -> ReconciliationReport | None:
        """Retrieve reconciliation report by ID with tenant isolation."""
        row = self.db.execute_one(
            """
            SELECT id, organization_id, base_import_id, restated_import_id,
                   billing_period, new_records_count, removed_records_count,
                   changed_records_count, unchanged_records_count,
                   total_base_cost, total_restated_cost, net_cost_delta,
                   is_conserved, report_json, created_at
            FROM reconciliation_reports
            WHERE id = ? AND organization_id = ?;
            """,
            (report_id, organization_id),
        )
        if not row:
            return None
        data = dict(row)
        data["is_conserved"] = bool(data["is_conserved"])
        return ReconciliationReport(**data)

    def list_by_period(
        self, organization_id: str, billing_period: str
    ) -> list[ReconciliationReport]:
        """List all reconciliation reports for a specific billing period."""
        rows = self.db.execute_query(
            """
            SELECT id, organization_id, base_import_id, restated_import_id,
                   billing_period, new_records_count, removed_records_count,
                   changed_records_count, unchanged_records_count,
                   total_base_cost, total_restated_cost, net_cost_delta,
                   is_conserved, report_json, created_at
            FROM reconciliation_reports
            WHERE organization_id = ? AND billing_period = ?
            ORDER BY created_at DESC;
            """,
            (organization_id, billing_period),
        )
        reports = []
        for r in rows:
            d = dict(r)
            d["is_conserved"] = bool(d["is_conserved"])
            reports.append(ReconciliationReport(**d))
        return reports

    def list_by_organization(
        self, organization_id: str, limit: int = 50, offset: int = 0
    ) -> list[ReconciliationReport]:
        """List all reconciliation reports for an organization with pagination."""
        rows = self.db.execute_query(
            """
            SELECT id, organization_id, base_import_id, restated_import_id,
                   billing_period, new_records_count, removed_records_count,
                   changed_records_count, unchanged_records_count,
                   total_base_cost, total_restated_cost, net_cost_delta,
                   is_conserved, report_json, created_at
            FROM reconciliation_reports
            WHERE organization_id = ?
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?;
            """,
            (organization_id, limit, offset),
        )
        reports = []
        for r in rows:
            d = dict(r)
            d["is_conserved"] = bool(d["is_conserved"])
            reports.append(ReconciliationReport(**d))
        return reports


class IngestionCheckpointRepository:
    """Manages pagination cursor checkpoints for resilient stream ingestion."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def save_checkpoint(
        self,
        organization_id: str,
        import_id: str,
        cursor: str | None,
        page_index: int,
        records_processed: int,
        state_data: str | None = None,
    ) -> IngestionCheckpoint:
        """Persist or update cursor checkpoint."""
        ckpt_id = f"ckpt_{import_id}"
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ingestion_checkpoints (
                    id, organization_id, import_id, cursor, page_index,
                    records_processed, state_data, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(id) DO UPDATE SET
                    cursor = excluded.cursor,
                    page_index = excluded.page_index,
                    records_processed = excluded.records_processed,
                    state_data = excluded.state_data,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    ckpt_id,
                    organization_id,
                    import_id,
                    cursor,
                    page_index,
                    records_processed,
                    state_data,
                ),
            )
        ckpt = self.get_checkpoint(organization_id, import_id)
        assert ckpt is not None
        return ckpt

    def get_checkpoint(self, organization_id: str, import_id: str) -> IngestionCheckpoint | None:
        """Retrieve existing checkpoint for an import."""
        ckpt_id = f"ckpt_{import_id}"
        row = self.db.execute_one(
            """
            SELECT id, organization_id, import_id, cursor, page_index,
                   records_processed, state_data, created_at, updated_at
            FROM ingestion_checkpoints
            WHERE id = ? AND organization_id = ?;
            """,
            (ckpt_id, organization_id),
        )
        if not row:
            return None
        return IngestionCheckpoint(**dict(row))

    def delete_checkpoint(self, organization_id: str, import_id: str) -> bool:
        """Remove checkpoint upon successful stream completion."""
        ckpt_id = f"ckpt_{import_id}"
        with self.db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM ingestion_checkpoints WHERE id = ? AND organization_id = ?;",
                (ckpt_id, organization_id),
            )
            return cur.rowcount > 0
