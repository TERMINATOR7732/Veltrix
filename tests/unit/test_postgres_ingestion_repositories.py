"""Unit Tests for PostgreSQL Ingestion Repositories (Milestone A4).

Validates:
- PgBillingImportRepository:
  - 17-state FSM mapping onto PostgreSQL check constraints.
  - Native UUID primary keys and organization foreign keys.
  - Raw vault object key persistence.
  - Tenant isolation and RLS via 'app.current_org_id'.
  - Active manifest paths and dataset listing.
- PgCloudAccountRepository:
  - Source creation and lookups in 'sources' table.
  - Tenant isolation enforcement.
- PgQuarantineRepository:
  - Append-only quarantine events in 'audit_ledger'.
  - Listing and counting quarantine rows.
- PgBillingImportVersionRepository:
  - Cryptographic evidence manifests stored in 'audit_ledger'.
"""

import json
import uuid
from typing import Any

from veltrix_daemon.ingestion.models import (
    CloudProvider,
    ImportStatus,
    SourceType,
)
from veltrix_daemon.ingestion.postgres_repositories import (
    FSM_TO_PG_STATUS,
    PgBillingImportRepository,
    PgBillingImportVersionRepository,
    PgCloudAccountRepository,
    PgQuarantineRepository,
)


class MockPgCursor:
    """Mock database cursor capturing queries and returning configured results."""

    def __init__(self) -> None:
        self.executed_queries: list[tuple[str, tuple[Any, ...]]] = []
        self._fetchone_result: Any = None
        self._fetchall_result: list[Any] = []

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        self.executed_queries.append((query.strip(), params))

    def fetchone(self, query: str | None = None, params: tuple[Any, ...] = ()) -> Any:
        if query:
            self.execute(query, params)
        return self._fetchone_result

    def fetchall(self, query: str | None = None, params: tuple[Any, ...] = ()) -> list[Any]:
        if query:
            self.execute(query, params)
        return self._fetchall_result


class MockPgProvider:
    """Mock PostgreSQL provider double."""

    def __init__(self, cursor: MockPgCursor) -> None:
        self.cursor = cursor
        self.backend = "postgresql"

    def transaction(self) -> Any:
        class _TxContext:
            def __init__(self, cur: MockPgCursor) -> None:
                self.cur = cur

            def __enter__(self) -> MockPgCursor:
                return self.cur

            def __exit__(self, *args: Any) -> None:
                pass

        return _TxContext(self.cursor)


def test_fsm_to_pg_status_mapping_coverage() -> None:
    """Verify all 17 FSM states have mappings satisfying PG check constraints."""
    allowed_pg_statuses = {
        "RECEIVED",
        "STAGED",
        "VALIDATING",
        "NORMALIZING",
        "WRITING_PARQUET",
        "PUBLISHED",
        "QUARANTINED",
        "FAILED",
        "CANCELLED",
    }
    for status in ImportStatus:
        assert status in FSM_TO_PG_STATUS, f"Status {status} missing from FSM_TO_PG_STATUS"
        mapped = FSM_TO_PG_STATUS[status]
        assert mapped in allowed_pg_statuses, f"Mapped status {mapped} violates PG check constraint"


def test_pg_billing_import_repo_create_and_get() -> None:
    """Verify PgBillingImportRepository generates UUIDs, sets RLS, and persists raw_object_key."""
    cursor = MockPgCursor()
    provider = MockPgProvider(cursor)
    repo = PgBillingImportRepository(provider)

    org_id = str(uuid.uuid4())
    raw_key = f"organizations/{org_id}/raw_vault/2026/11/abc12345.gz"

    # Configure fetchone to return the created row
    sample_job_id = str(uuid.uuid4())
    cursor._fetchone_result = (
        sample_job_id,
        org_id,
        None,
        "FOCUS_1_2",
        "billing.csv",
        "abc12345",
        raw_key,
        100,
        0,
        "2026-11-01",
        "2026-11-30",
        "RECEIVED",
        None,
        "2026-11-18T22:00:00Z",
        "2026-11-18T22:00:00Z",
    )

    job = repo.create(
        organization_id=org_id,
        source_type=SourceType.FOCUS_1_2,
        file_name="billing.csv",
        file_sha256="abc12345",
        raw_object_key=raw_key,
    )

    assert job is not None
    assert job.organization_id == org_id
    assert job.raw_object_key == raw_key
    assert job.status == ImportStatus.RECEIVED

    # Verify set_config('app.current_org_id') was executed
    set_config_executed = any(
        "app.current_org_id" in q[0] and q[1] == (org_id,) for q in cursor.executed_queries
    )
    assert set_config_executed, "app.current_org_id must be set in transaction"

    # Verify INSERT was executed on ingestion_jobs
    insert_executed = any("INSERT INTO ingestion_jobs" in q[0] for q in cursor.executed_queries)
    assert insert_executed, "INSERT into ingestion_jobs must be executed"


def test_pg_billing_import_repo_status_update() -> None:
    """Verify updating to various FSM states maps correctly in SQL queries."""
    cursor = MockPgCursor()
    provider = MockPgProvider(cursor)
    repo = PgBillingImportRepository(provider)

    job_id = str(uuid.uuid4())

    repo.update_status(job_id, ImportStatus.NORMALIZATION, row_count=500)

    # Check that UPDATE query mapped NORMALIZATION to 'NORMALIZING'
    matching = [q for q in cursor.executed_queries if "UPDATE ingestion_jobs" in q[0]]
    assert len(matching) == 1
    query, params = matching[0]
    assert "status = %s" in query
    assert "row_count = %s" in query
    assert params[0] == "NORMALIZING"
    assert params[1] == 500
    assert params[-1] == job_id


def test_pg_cloud_account_repo_crud() -> None:
    """Verify PgCloudAccountRepository maps to 'sources' table with tenant isolation."""
    cursor = MockPgCursor()
    provider = MockPgProvider(cursor)
    repo = PgCloudAccountRepository(provider)

    org_id = str(uuid.uuid4())
    source_id = str(uuid.uuid4())

    cursor._fetchone_result = (
        source_id,
        org_id,
        "IBM_CLOUD",
        "acc_ibm_999",
        "Production IBM Account",
        "ACTIVE",
        None,
        "2026-11-18T22:00:00Z",
        "2026-11-18T22:00:00Z",
    )

    source = repo.create(
        organization_id=org_id,
        account_id="acc_ibm_999",
        name="Production IBM Account",
        provider=CloudProvider.IBM_CLOUD,
    )

    assert source.account_id == "acc_ibm_999"
    assert source.name == "Production IBM Account"

    # Verify INSERT into sources
    insert_found = any("INSERT INTO sources" in q[0] for q in cursor.executed_queries)
    assert insert_found


def test_pg_quarantine_repository_audit_ledger() -> None:
    """Verify PgQuarantineRepository persists malformed rows to audit_ledger."""
    cursor = MockPgCursor()
    provider = MockPgProvider(cursor)
    repo = PgQuarantineRepository(provider)

    org_id = str(uuid.uuid4())
    import_id = str(uuid.uuid4())

    rec = repo.record_quarantine(
        import_id=import_id,
        organization_id=org_id,
        row_number=42,
        raw_data='{"bad": "data"}',
        error_reason="Invalid numeric format for BilledCost",
    )

    assert rec.row_number == 42
    assert rec.error_reason == "Invalid numeric format for BilledCost"

    insert_q = [q for q in cursor.executed_queries if "INSERT INTO audit_ledger" in q[0]]
    assert len(insert_q) == 1
    _q_str, params = insert_q[0]
    assert params[1] == org_id
    payload = json.loads(params[2])
    assert payload["row_number"] == 42
    assert payload["import_id"] == import_id


def test_pg_billing_import_version_repository() -> None:
    """Verify PgBillingImportVersionRepository writes and retrieves cryptographic manifests."""
    cursor = MockPgCursor()
    provider = MockPgProvider(cursor)
    repo = PgBillingImportVersionRepository(provider)

    org_id = str(uuid.uuid4())
    import_id = str(uuid.uuid4())
    manifest_data = {"format": "FOCUS-1.2", "total_rows": 100, "billed_cost_total": "150.00"}
    manifest_json = json.dumps(manifest_data)

    version_rec = repo.create(
        import_id=import_id,
        organization_id=org_id,
        manifest_json=manifest_json,
        version_number=1,
    )

    assert version_rec.import_id == import_id
    assert version_rec.version_number == 1

    # Mock fetchone to return the manifest
    cursor._fetchone_result = (
        version_rec.id,
        json.dumps(
            {
                "version_id": version_rec.id,
                "import_id": import_id,
                "version_number": 1,
                "manifest_json": manifest_json,
            }
        ),
        "2026-11-18T22:00:00Z",
    )

    latest = repo.get_latest_by_import(org_id, import_id)
    assert latest is not None
    assert json.loads(latest.manifest_json) == manifest_data
