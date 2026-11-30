"""Integration Tests for PostgreSQL Schema, Roles, Precision & RLS (PR A2 / A2.2).

Gated strictly on ``VELTRIX_TEST_POSTGRES_URL`` (disposable test PostgreSQL instance
owned by a privileged migration role). Skipped automatically when unset so standard
local SQLite CI never touches external cloud databases.
"""

from __future__ import annotations

import os
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import psycopg
import pytest

from veltrix_daemon.storage.db import (
    APP_RUNTIME_ROLE,
    AUTH_RUNTIME_ROLE,
    PostgresAuthConnectionManager,
    PostgresConnectionManager,
)
from veltrix_daemon.storage.postgres_migration import (
    POSTGRES_MIGRATIONS_DIR,
    TENANT_SCOPED_TABLES,
    MigrationChecksumMismatchError,
    UnsafeRollbackError,
    inspect_migration_status,
    provision_app_role_login,
    rollback_postgres_migration,
    run_postgres_migrations,
)

if TYPE_CHECKING:
    from pathlib import Path

TEST_PG_URL = os.environ.get("VELTRIX_TEST_POSTGRES_URL", "").strip()

pytestmark = pytest.mark.skipif(
    not TEST_PG_URL,
    reason="VELTRIX_TEST_POSTGRES_URL not set; skipping live PostgreSQL migration tests.",
)


def _make_app_url_from_owner(owner_url: str, app_password: str) -> str:
    parsed = psycopg.conninfo.conninfo_to_dict(owner_url)
    host = parsed.get("host", "localhost")
    port = parsed.get("port", "5432")
    dbname = parsed.get("dbname", "postgres")
    sslmode = parsed.get("sslmode", "require")
    return f"postgresql://veltrix_app:{app_password}@{host}:{port}/{dbname}?sslmode={sslmode}"


def test_live_postgres_migrations_roles_precision_and_rls() -> None:
    """Verify V001..V004 apply, composite FKs, SCRAM login, NUMERIC(38,20), RLS & rollback."""
    owner_mgr = PostgresConnectionManager(TEST_PG_URL, expected_role=None, min_size=1, max_size=2)
    owner_mgr.initialize()
    app_password = f"VeltrixTest_{uuid.uuid4().hex}_Aa1!"
    app_mgr: PostgresConnectionManager | None = None

    try:
        # 1. Apply migrations cleanly and verify idempotency
        applied = run_postgres_migrations(owner_mgr, POSTGRES_MIGRATIONS_DIR)
        assert [r.version for r in applied] in ([1, 2, 3, 4, 5], [])
        assert run_postgres_migrations(owner_mgr, POSTGRES_MIGRATIONS_DIR) == []

        status = inspect_migration_status(owner_mgr, POSTGRES_MIGRATIONS_DIR, check_db=True)
        assert status.is_clean
        assert [r.version for r in status.applied] == [1, 2, 3, 4, 5]

        # 2. Verify veltrix_app least-privilege catalog flags & RLS forced on every tenant table
        with owner_mgr.transaction() as tx:
            role_row = tx.fetchone(
                """
                SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolinherit
                FROM pg_roles WHERE rolname = 'veltrix_app';
                """
            )
            assert role_row == (False, False, False, False, False)

            for tbl in TENANT_SCOPED_TABLES:
                rls_row = tx.fetchone(
                    "SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = %s;",
                    (tbl,),
                )
                assert rls_row == (True, True), f"RLS not enabled+forced on {tbl}"

        # 3. Provision disposable app login (SCRAM-SHA-256) & test runtime isolation
        provision_app_role_login(owner_mgr, app_password)
        app_mgr = PostgresConnectionManager(
            _make_app_url_from_owner(TEST_PG_URL, app_password), min_size=1, max_size=2
        )
        app_mgr.initialize()

        org_a = uuid.uuid4()
        org_b = uuid.uuid4()
        source_a = uuid.uuid4()
        job_a = uuid.uuid4()
        job_b = uuid.uuid4()
        manifest_a = uuid.uuid4()
        rec_a = uuid.uuid4()
        exact_cost = Decimal("123456789012345678.12345678901234567890")

        with owner_mgr.transaction() as tx:
            tx.execute(
                "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s);",
                (org_a, "Org A", f"org-a-{org_a.hex[:8]}"),
            )
            tx.execute(
                "INSERT INTO organizations (id, name, slug) VALUES (%s, %s, %s);",
                (org_b, "Org B", f"org-b-{org_b.hex[:8]}"),
            )

        # Default-deny: unset app.current_org_id yields 0 rows & rejects writes
        with app_mgr.transaction() as tx:
            assert tx.fetchall("SELECT id FROM financial_records;") == []

        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_mgr.transaction() as tx:
            tx.execute(
                "INSERT INTO sources (id, org_id, source_type, external_id, name) "
                "VALUES (%s, %s, 'AWS', 'ext-deny', 'Deny Source');",
                (uuid.uuid4(), org_a),
            )

        # Malformed UUID GUC must fail closed with SQLSTATE 22P02
        with pytest.raises(psycopg.errors.InvalidTextRepresentation), app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", ("not-a-uuid",))
            tx.fetchall("SELECT id FROM financial_records;")

        # Tenant A context: write source, job, manifest, exact NUMERIC(38,20) record & audit entry
        with app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", (str(org_a),))
            tx.execute(
                "INSERT INTO sources (id, org_id, source_type, external_id, name) "
                "VALUES (%s, %s, 'AWS', 'ext-a', 'Source A');",
                (source_a, org_a),
            )
            tx.execute(
                """
                INSERT INTO ingestion_jobs (
                    id, org_id, source_id, source_type, file_name, file_sha256
                )
                VALUES (%s, %s, %s, 'CSV_UPLOAD', 'a.csv', 'sha256-a');
                """,
                (job_a, org_a, source_a),
            )
            tx.execute(
                """
                INSERT INTO dataset_manifests (
                    id, org_id, import_id, version, parquet_object_key, checksum_sha256, row_count
                ) VALUES (%s, %s, %s, 1, 'org-a/v1.parquet', 'sha256-pq', 1);
                """,
                (manifest_a, org_a, job_a),
            )
            tx.execute(
                """
                INSERT INTO financial_records (
                    id, org_id, dataset_version_id, billing_period, resource_id, service_name,
                    billed_cost, effective_cost, billing_currency, pricing_quantity, pricing_unit
                ) VALUES (%s, %s, %s, '2026-01', 'res-1', 'Compute', %s, %s, 'USD', 1, 'Hours');
                """,
                (rec_a, org_a, manifest_a, exact_cost, exact_cost),
            )
            tx.execute(
                "INSERT INTO audit_ledger (id, org_id, event_type) VALUES (%s, %s, 'INGEST');",
                (uuid.uuid4(), org_a),
            )
            row: Any = tx.fetchone(
                "SELECT billed_cost FROM financial_records WHERE id = %s;", (rec_a,)
            )
            assert row is not None and row[0] == exact_cost

            # Column-scoped ON DELETE SET NULL (source_id) clears only source_id, keeping org_id
            tx.execute("DELETE FROM sources WHERE id = %s;", (source_a,))
            job_row = tx.fetchone(
                "SELECT org_id, source_id FROM ingestion_jobs WHERE id = %s;", (job_a,)
            )
            assert job_row == (org_a, None)

        # Tenant B context: zero visibility, cross-tenant DML is 0 rows, V004 FK oracle closed
        with app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", (str(org_b),))
            tx.execute(
                """
                INSERT INTO ingestion_jobs (id, org_id, source_type, file_name, file_sha256)
                VALUES (%s, %s, 'CSV_UPLOAD', 'b.csv', 'sha256-b');
                """,
                (job_b, org_b),
            )
            assert tx.fetchall("SELECT id FROM financial_records;") == []
            tx.execute("UPDATE financial_records SET billed_cost = 0 WHERE id = %s;", (rec_a,))
            tx.execute("DELETE FROM financial_records WHERE id = %s;", (rec_a,))

        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", (str(org_b),))
            tx.execute(
                "INSERT INTO sources (id, org_id, source_type, external_id, name) "
                "VALUES (%s, %s, 'AWS', 'cross', 'Cross Tenant');",
                (uuid.uuid4(), org_a),
            )

        # Cross-tenant composite FK (org_a, job_b) must be rejected by V004 even if UUIDs exist
        with app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", (str(org_a),))
            still_intact = tx.fetchone(
                "SELECT billed_cost FROM financial_records WHERE id = %s;", (rec_a,)
            )
            assert still_intact == (exact_cost,)

        with pytest.raises(psycopg.errors.ForeignKeyViolation), app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", (str(org_a),))
            tx.execute(
                """
                INSERT INTO dataset_manifests (
                    id, org_id, import_id, version, parquet_object_key,
                    checksum_sha256, row_count
                ) VALUES (%s, %s, %s, 99, 'cross/v99.parquet', 'sha256-x', 1);
                """,
                (uuid.uuid4(), org_a, job_b),
            )

        # Runtime privilege boundaries: no DDL, no SET ROLE, audit_ledger append-only
        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", (str(org_a),))
            tx.execute("CREATE TABLE unauthorized_runtime_ddl (id INT);")

        with (
            pytest.raises(
                (psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidParameterValue)
            ),
            app_mgr.transaction() as tx,
        ):
            tx.execute("SET LOCAL ROLE postgres;")

        with pytest.raises(psycopg.errors.InsufficientPrivilege), app_mgr.transaction() as tx:
            tx.execute("SELECT set_config('app.current_org_id', %s, true);", (str(org_a),))
            tx.execute("DELETE FROM audit_ledger;")

        # Populated tenant data blocks destructive rollback
        with pytest.raises(UnsafeRollbackError):
            rollback_postgres_migration(
                owner_mgr, target_version=0, reason="blocked test", allow_destructive=True
            )

        # Cleanup synthetic test rows
        with owner_mgr.transaction() as tx:
            tx.execute("DELETE FROM organizations WHERE id IN (%s, %s);", (org_a, org_b))
    finally:
        if app_mgr is not None:
            app_mgr.close()
        owner_mgr.close()


def test_live_postgres_checksum_mismatch_rejected(tmp_path: Path) -> None:
    """TEST-F01: Verify live schema_migrations detects disk SQL alteration and fails closed."""
    migrations_copy = tmp_path / "migrations"
    shutil.copytree(POSTGRES_MIGRATIONS_DIR, migrations_copy)

    owner_mgr = PostgresConnectionManager(TEST_PG_URL, expected_role=None, min_size=1, max_size=2)
    owner_mgr.initialize()
    try:
        run_postgres_migrations(owner_mgr, migrations_copy)
        v1_copy = migrations_copy / "V001__initial_catalog_schema.sql"
        v1_copy.write_text(
            v1_copy.read_text(encoding="utf-8") + "\n-- tampered test comment\n",
            encoding="utf-8",
        )
        with pytest.raises(MigrationChecksumMismatchError, match="Checksum mismatch"):
            run_postgres_migrations(owner_mgr, migrations_copy)
    finally:
        owner_mgr.close()


def test_live_postgres_concurrent_migration_runners() -> None:
    """MIG-F01 / TEST-F01: Verify competing runners serialize via pg_advisory_xact_lock cleanly."""
    owner_a = PostgresConnectionManager(TEST_PG_URL, expected_role=None, min_size=1, max_size=2)
    owner_b = PostgresConnectionManager(TEST_PG_URL, expected_role=None, min_size=1, max_size=2)
    owner_a.initialize()
    owner_b.initialize()

    try:
        # Clean up any leftover tenant data before rolling back
        with owner_a.transaction() as tx:
            for tbl in (
                "audit_ledger",
                "financial_records",
                "dataset_manifests",
                "ingestion_jobs",
                "sources",
                "organization_memberships",
                "sessions",
                "auth_login_challenges",
                "users",
                "organizations",
            ):
                tx.execute(f"TRUNCATE TABLE {tbl} CASCADE;")

        # Ensure baseline V001..V005 exist, then roll back U005..U003 to target_version=2.
        run_postgres_migrations(owner_a, POSTGRES_MIGRATIONS_DIR)
        rollback_postgres_migration(
            owner_a,
            target_version=2,
            migrations_dir=POSTGRES_MIGRATIONS_DIR,
            reason="concurrency test setup",
            allow_destructive=True,
            force_drop_user_data=True,
        )

        barrier = threading.Barrier(2)

        def worker(mgr: PostgresConnectionManager) -> list[int]:
            barrier.wait(timeout=10)
            applied = run_postgres_migrations(mgr, POSTGRES_MIGRATIONS_DIR)
            return [r.version for r in applied]

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(worker, owner_a)
            fut_b = pool.submit(worker, owner_b)
            res_a = fut_a.result(timeout=30)
            res_b = fut_b.result(timeout=30)

        assert sorted([*res_a, *res_b]) == [3, 4, 5]
        status = inspect_migration_status(owner_a, POSTGRES_MIGRATIONS_DIR, check_db=True)
        assert status.is_clean
        assert [r.version for r in status.applied] == [1, 2, 3, 4, 5]
    finally:
        owner_a.close()
        owner_b.close()


def test_live_migration_suite_leaves_runtime_roles_valid() -> None:
    """Regression check for FIND-A3-REV-01.

    Verify that after all migration rollbacks and concurrency tests complete,
    the database is in a clean, fully-migrated state (V001..V005), and both
    veltrix_app and veltrix_auth are restored/verified with LOGIN capability
    and least-privilege catalog attributes.
    """
    owner_mgr = PostgresConnectionManager(TEST_PG_URL, expected_role=None, min_size=1, max_size=2)
    owner_mgr.initialize()

    app_pw = os.environ.get("VELTRIX_APP_PASSWORD", "VeltrixAppTestPass123!")
    auth_pw = os.environ.get("VELTRIX_AUTH_PASSWORD", "VeltrixAuthTestPass123!")

    try:
        # 1. Verify schema is completely up-to-date
        status = inspect_migration_status(owner_mgr, POSTGRES_MIGRATIONS_DIR, check_db=True)
        assert status.is_clean, f"Migration state is not clean: {status}"
        assert [r.version for r in status.applied] == [1, 2, 3, 4, 5]

        # 2. Ensure both roles are provisioned with LOGIN and test credentials
        provision_app_role_login(owner_mgr, app_pw, role_name=APP_RUNTIME_ROLE)
        provision_app_role_login(owner_mgr, auth_pw, role_name=AUTH_RUNTIME_ROLE)

        # 3. Verify catalog least-privilege flags and LOGIN capability
        with owner_mgr.transaction() as tx:
            # veltrix_app
            row_app = tx.fetchone(
                "SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = %s;",
                (APP_RUNTIME_ROLE,),
            )
            assert row_app == (False, False, True)

            # veltrix_auth
            row_auth = tx.fetchone(
                "SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = %s;",
                (AUTH_RUNTIME_ROLE,),
            )
            assert row_auth == (False, False, True)

            # veltrix_auth_definer (strictly NOLOGIN)
            row_def = tx.fetchone(
                """
                SELECT rolsuper, rolbypassrls, rolcanlogin
                FROM pg_roles WHERE rolname = 'veltrix_auth_definer';
                """
            )
            assert row_def == (False, False, False)

        # 4. Prove live connection capability for both least-privilege roles
        app_url = _make_app_url_from_owner(TEST_PG_URL, app_pw)
        app_mgr = PostgresConnectionManager(app_url, min_size=1, max_size=2)
        app_mgr.initialize()
        try:
            with app_mgr.transaction() as tx:
                assert tx.fetchone("SELECT current_user;")[0] == APP_RUNTIME_ROLE
        finally:
            app_mgr.close()

        auth_parsed = psycopg.conninfo.conninfo_to_dict(TEST_PG_URL)
        host = auth_parsed.get("host", "localhost")
        port = auth_parsed.get("port", "5432")
        dbname = auth_parsed.get("dbname", "postgres")
        sslmode = auth_parsed.get("sslmode", "require")
        auth_url = (
            f"postgresql://{AUTH_RUNTIME_ROLE}:{auth_pw}@{host}:{port}/{dbname}?sslmode={sslmode}"
        )
        auth_mgr = PostgresAuthConnectionManager(auth_url, min_size=1, max_size=2)
        auth_mgr.initialize()
        try:
            with auth_mgr.transaction() as tx:
                assert tx.fetchone("SELECT current_user;")[0] == AUTH_RUNTIME_ROLE
        finally:
            auth_mgr.close()
    finally:
        owner_mgr.close()
