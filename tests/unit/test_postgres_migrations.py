"""Unit, Static SQL Security & Mocked Execution Tests for PostgreSQL Migrations (PR A2 / A2.2)."""

from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from fastapi import FastAPI

from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.storage.db import DatabaseBackend, PostgresConnectionManager
from veltrix_daemon.storage.postgres_migration import (
    CORE_DATA_TABLES,
    POSTGRES_MIGRATIONS_DIR,
    TENANT_SCOPED_TABLES,
    MigrationChecksumMismatchError,
    MigrationPartialStateError,
    MigrationPrivilegeError,
    MigrationValidationError,
    PostgresMigrationError,
    UnsafeRollbackError,
    build_scram_sha256_verifier,
    compute_sha256,
    discover_postgres_migrations,
    inspect_migration_status,
    main,
    provision_app_role_login,
    resolve_migration_database_url,
    rollback_postgres_migration,
    run_postgres_migrations,
    split_postgres_sql_statements,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator


class _FakePostgresTransaction:
    """In-memory transaction double for testing PostgresMigrationEngine control flow."""

    def __init__(self, state: _FakePostgresProvider) -> None:
        self._state = state
        self._snapshot_migrations = {k: dict(v) for k, v in state.recorded_migrations.items()}
        self._snapshot_table_exists = state.schema_migrations_exists
        self._snapshot_executed = list(state.executed_sql)
        self.rolled_back = False

    def execute(self, query: str, params: Any = None) -> None:
        self._state.executed_sql.append(query.strip())
        normalized = " ".join(query.strip().split())

        if "pg_advisory_xact_lock" in normalized and self._state.on_advisory_lock is not None:
            self._state.on_advisory_lock(self._state.tx_count, self._state)

        if self._state.fail_on_substring and self._state.fail_on_substring in query:
            raise RuntimeError(
                "simulated PostgreSQL DDL syntax error with postgresql://u:s3cr3t@h/db"
            )

        if "CREATE TABLE IF NOT EXISTS schema_migrations" in normalized:
            self._state.schema_migrations_exists = True
            return

        if normalized.startswith("UPDATE schema_migrations SET status = 'ROLLED_BACK'"):
            assert params is not None
            applied_by, duration_ms, version = params
            rec = self._state.recorded_migrations[int(version)]
            if "AND status = 'APPLIED'" in normalized and rec["status"] != "APPLIED":
                return
            rec["status"] = "ROLLED_BACK"
            rec["applied_by"] = str(applied_by)
            rec["applied_at"] = datetime.now(UTC)
            rec["execution_duration_ms"] = int(duration_ms)

    def fetchone(self, query: str, params: Any = None) -> tuple[Any, ...] | None:
        normalized = " ".join(query.strip().split())
        if "SELECT current_user" in normalized:
            return (self._state.current_user,)
        if "to_regclass('public.schema_migrations')" in normalized:
            return ("schema_migrations",) if self._state.schema_migrations_exists else (None,)
        if normalized.startswith("SELECT to_regclass(%s)"):
            tbl = str(params[0]).replace("public.", "")
            if self._state.existing_tables is None or tbl in self._state.existing_tables:
                return (tbl,)
            return (None,)
        if normalized.startswith("SELECT COUNT(*) FROM "):
            tbl = normalized.replace("SELECT COUNT(*) FROM ", "").rstrip(";").strip().strip('"')
            return (self._state.table_row_counts.get(tbl, 0),)
        if normalized.startswith("INSERT INTO schema_migrations"):
            assert params is not None
            version, name, checksum, applied_by, duration_ms = params
            ver = int(version)
            existing = self._state.recorded_migrations.get(ver)
            if (
                "WHERE schema_migrations.status = 'ROLLED_BACK'" in normalized
                and existing is not None
                and existing["status"] != "ROLLED_BACK"
            ):
                return None
            applied_at = datetime.now(UTC)
            self._state.recorded_migrations[ver] = {
                "version": ver,
                "name": str(name),
                "checksum": str(checksum),
                "status": "APPLIED",
                "applied_by": str(applied_by),
                "applied_at": applied_at,
                "execution_duration_ms": int(duration_ms),
            }
            return (applied_at,)
        if normalized.startswith("SELECT applied_at FROM schema_migrations"):
            ver = int(params[0])
            rec = self._state.recorded_migrations.get(ver)
            return (rec["applied_at"],) if rec else None
        return (1,)

    def fetchall(self, query: str, params: Any = None) -> list[tuple[Any, ...]]:
        normalized = " ".join(query.strip().split())
        if "FROM pg_tables" in normalized:
            base = (
                set(self._state.existing_tables)
                if self._state.existing_tables is not None
                else set(CORE_DATA_TABLES)
            )
            all_tables = (base | set(self._state.table_row_counts.keys())) - {"schema_migrations"}
            return [(name,) for name in sorted(all_tables)]
        if "FROM schema_migrations" in query:
            rows = [
                (
                    r["version"],
                    r["name"],
                    r["checksum"],
                    r["status"],
                    r["applied_by"],
                    r["applied_at"],
                    r["execution_duration_ms"],
                )
                for r in sorted(
                    self._state.recorded_migrations.values(), key=lambda x: int(x["version"])
                )
            ]
            return rows
        return []

    def rollback_state(self) -> None:
        self.rolled_back = True
        self._state.recorded_migrations = self._snapshot_migrations
        self._state.schema_migrations_exists = self._snapshot_table_exists
        self._state.executed_sql = self._snapshot_executed


class _FakePostgresProvider:
    """In-memory mock matching PostgresConnectionManager contract for unit tests."""

    backend = DatabaseBackend.POSTGRESQL

    def __init__(self, *, current_user: str = "neondb_owner") -> None:
        self.current_user = current_user
        self.schema_migrations_exists = False
        self.recorded_migrations: dict[int, dict[str, Any]] = {}
        self.executed_sql: list[str] = []
        self.fail_on_substring: str | None = None
        self.table_row_counts: dict[str, int] = {}
        self.existing_tables: set[str] | None = None
        self.rollback_count = 0
        self.tx_count = 0
        self.on_advisory_lock: Callable[[int, _FakePostgresProvider], None] | None = None

    @contextmanager
    def transaction(self) -> Generator[_FakePostgresTransaction, None, None]:
        self.tx_count += 1
        tx = _FakePostgresTransaction(self)
        try:
            yield tx
        except Exception:
            tx.rollback_state()
            self.rollback_count += 1
            raise


def _as_mgr(provider: _FakePostgresProvider) -> PostgresConnectionManager:
    return cast("PostgresConnectionManager", provider)


# ---------------------------------------------------------------------------
# 1. Static SQL Validation: Schema Precision, Role Hardening, RLS Completeness
# ---------------------------------------------------------------------------


def test_discover_production_postgres_migrations_complete() -> None:
    """Verify bundled V001..V005 forward migrations pair deterministically with U001..U005."""
    migrations = discover_postgres_migrations(POSTGRES_MIGRATIONS_DIR)
    assert [m.version for m in migrations] == [1, 2, 3, 4, 5]
    assert [m.forward_path.name for m in migrations] == [
        "V001__initial_catalog_schema.sql",
        "V002__security_roles_and_grants.sql",
        "V003__enable_tenant_rls_policies.sql",
        "V004__composite_tenant_foreign_keys.sql",
        "V005__sessions_and_auth_bootstrap.sql",
    ]
    assert [m.rollback_path.name for m in migrations] == [
        "U001__drop_initial_catalog.sql",
        "U002__drop_security_roles.sql",
        "U003__drop_tenant_rls_policies.sql",
        "U004__drop_composite_tenant_foreign_keys.sql",
        "U005__drop_sessions_and_auth_bootstrap.sql",
    ]


def test_composite_tenant_foreign_keys_v004_and_u004() -> None:
    """Verify V004 enforces composite (org_id, fk) referential integrity and U004 reverses it."""
    v004 = (POSTGRES_MIGRATIONS_DIR / "V004__composite_tenant_foreign_keys.sql").read_text("utf-8")
    u004 = (POSTGRES_MIGRATIONS_DIR / "U004__drop_composite_tenant_foreign_keys.sql").read_text(
        "utf-8"
    )

    for tbl in ("sources", "ingestion_jobs", "dataset_manifests"):
        assert "UNIQUE (org_id, id)" in v004
        assert f"DROP CONSTRAINT IF EXISTS uq_{tbl}_org_id" in u004

    assert "FOREIGN KEY (org_id, source_id)" in v004
    assert "REFERENCES sources (org_id, id)" in v004
    assert "ON DELETE SET NULL (source_id)" in v004
    assert "FOREIGN KEY (org_id, import_id)" in v004
    assert "FOREIGN KEY (org_id, dataset_version_id)" in v004

    for idx_name in (
        "idx_ingestion_jobs_org_source",
        "idx_dataset_manifests_org_import",
        "idx_financial_records_org_dataset",
    ):
        assert idx_name in v004
        assert f"DROP INDEX IF EXISTS {idx_name};" in u004

    assert not re.search(r"\b(DROP\s+TABLE|TRUNCATE|DROP\s+COLUMN)\b", u004, re.I)


def test_core_schema_financial_precision_and_no_floats() -> None:
    """Verify V001 defines core tables with NUMERIC(38,20), TIMESTAMPTZ, UUID, and zero floats."""
    v001 = (POSTGRES_MIGRATIONS_DIR / "V001__initial_catalog_schema.sql").read_text("utf-8")
    v001_no_comments = re.sub(r"--[^\n]*", "", v001)

    # Zero approximate floating-point types anywhere in DDL
    assert not re.search(
        r"\b(FLOAT|FLOAT4|FLOAT8|REAL|DOUBLE\s+PRECISION)\b", v001_no_comments, re.I
    )

    # All required Stage A + core data tables present
    for tbl in ("schema_migrations", *CORE_DATA_TABLES):
        assert f"CREATE TABLE IF NOT EXISTS {tbl}" in v001

    # Financial amount columns strictly NUMERIC(38,20) with ISO-4217 currency
    assert re.search(r"billed_cost\s+NUMERIC\(38,\s*20\)\s+NOT\s+NULL", v001)
    assert re.search(r"effective_cost\s+NUMERIC\(38,\s*20\)\s+NOT\s+NULL", v001)
    assert re.search(r"pricing_quantity\s+NUMERIC\(38,\s*20\)\s+NOT\s+NULL", v001)
    assert re.search(r"billing_currency\s+CHAR\(3\)\s+NOT\s+NULL", v001)

    # Tenant-owned tables all carry non-null org_id UUID referencing organizations(id)
    for tbl in TENANT_SCOPED_TABLES:
        pattern = (
            rf"CREATE TABLE IF NOT EXISTS {tbl}\s*\(.*?"
            r"org_id\s+UUID\s+NOT\s+NULL\s+REFERENCES\s+organizations\(id\)"
        )
        assert re.search(pattern, v001, re.S), f"Missing non-null org_id FK on {tbl}"


def test_role_migration_enforces_least_privilege_without_passwords() -> None:
    """Verify V002 enforces NOBYPASSRLS, zero hardcoded passwords, and append-only audit grants."""
    v002 = (POSTGRES_MIGRATIONS_DIR / "V002__security_roles_and_grants.sql").read_text("utf-8")

    # Zero embedded password literals in SQL files
    assert not re.search(r"\bPASSWORD\s+'[^']*'", v002, re.I)

    # Strict role constraints in both CREATE and ALTER branches
    for attr in ("NOINHERIT", "NOSUPERUSER", "NOCREATEDB", "NOCREATEROLE", "NOBYPASSRLS"):
        assert len(re.findall(rf"\b{attr}\b", v002)) >= 2

    # Never assign table ownership to runtime role
    assert "OWNER TO veltrix_app" not in v002

    # Revoke public defaults & block schema_migrations access from runtime role
    assert "REVOKE ALL ON SCHEMA public FROM PUBLIC;" in v002
    assert "REVOKE CREATE ON SCHEMA public FROM veltrix_app;" in v002
    assert "GRANT USAGE ON SCHEMA public TO veltrix_app;" in v002
    assert "REVOKE ALL ON TABLE schema_migrations FROM veltrix_app;" in v002

    # Audit ledger must remain append-only (no UPDATE or DELETE for veltrix_app)
    assert "GRANT SELECT, INSERT ON TABLE audit_ledger TO veltrix_app;" in v002
    assert not re.search(
        r"GRANT\s+[^;]*\b(UPDATE|DELETE|ALL)\b[^;]*ON\s+TABLE\s+audit_ledger", v002
    )


def test_rls_migration_covers_every_tenant_table_bidirectionally() -> None:
    """Verify V003 enables+forces RLS and adds USING+WITH CHECK policies on tenant tables."""
    v003 = (POSTGRES_MIGRATIONS_DIR / "V003__enable_tenant_rls_policies.sql").read_text("utf-8")
    u003 = (POSTGRES_MIGRATIONS_DIR / "U003__drop_tenant_rls_policies.sql").read_text("utf-8")

    # Never allow permissive bypass expressions
    assert "USING (true)" not in v003.lower()
    assert "with check (true)" not in v003.lower()

    expected_expr = "org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid"
    for tbl in TENANT_SCOPED_TABLES:
        assert f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;" in v003
        assert f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;" in v003
        policy_pat = (
            rf"CREATE POLICY tenant_isolation_policy ON {tbl}\s+"
            rf"FOR ALL\s+"
            rf"USING \({re.escape(expected_expr)}\)\s+"
            rf"WITH CHECK \({re.escape(expected_expr)}\);"
        )
        assert re.search(policy_pat, v003, re.S), f"Missing bidirectional RLS policy on {tbl}"

        # Rollback cleanly drops policy + disables RLS
        assert f"DROP POLICY IF EXISTS tenant_isolation_policy ON {tbl};" in u003
        assert f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;" in u003
        assert f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;" in u003


def test_sessions_and_auth_bootstrap_v005_and_u005() -> None:
    """Verify V005 schema definitions, auth bootstrap security definer functions,
    and U005 rollback."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")
    u005 = (POSTGRES_MIGRATIONS_DIR / "U005__drop_sessions_and_auth_bootstrap.sql").read_text(
        "utf-8"
    )

    # 1. Sessions table definition & constraints
    assert "CREATE TABLE IF NOT EXISTS public.sessions" in v005
    assert "id TEXT PRIMARY KEY CHECK (id ~ '^[0-9a-f]{64}$')" in v005
    assert "user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE" in v005
    assert "active_org_id UUID REFERENCES public.organizations(id) ON DELETE SET NULL" in v005
    assert "CONSTRAINT chk_session_expiry CHECK (expires_at > created_at)" in v005
    assert "is_revoked BOOLEAN NOT NULL DEFAULT false" in v005

    # 2. Performance indexes on sessions
    for idx_name in (
        "idx_sessions_user_id",
        "idx_sessions_expires_at",
        "idx_sessions_active_org_id",
    ):
        assert f"CREATE INDEX IF NOT EXISTS {idx_name} ON public.sessions" in v005

    # 3. Strict session isolation: zero direct table privileges for runtime application role
    assert "REVOKE ALL ON TABLE public.sessions FROM veltrix_app;" in v005
    assert not re.search(
        r"GRANT\s+[^;]*\b(SELECT|INSERT|UPDATE|DELETE|ALL)\b[^;]*ON\s+TABLE\s+public\.sessions\s+TO\s+veltrix_app",
        v005,
        re.I,
    )

    # 4. Dedicated veltrix_auth_definer and veltrix_auth roles have
    # strictly NOBYPASSRLS, NOLOGIN, NOSUPERUSER
    assert "CREATE ROLE veltrix_auth_definer WITH" in v005
    assert "CREATE ROLE veltrix_auth WITH" in v005
    for flag in (
        "NOLOGIN",
        "NOINHERIT",
        "NOSUPERUSER",
        "NOCREATEDB",
        "NOCREATEROLE",
        "NOBYPASSRLS",
    ):
        assert len(re.findall(rf"\b{flag}\b", v005)) >= 4
    v005_no_comments = re.sub(r"--[^\n]*", "", v005)
    v005_code = re.sub(r"'[^']*'", "", v005_no_comments)
    assert not re.search(r"\b(?<!NO)BYPASSRLS\b", v005_code)
    assert not re.search(r"\b(?<!NO)SUPERUSER\b", v005_code)

    # Trust boundary: veltrix_app cannot inherit or assume definer or auth role
    assert "REVOKE veltrix_auth_definer FROM veltrix_app;" in v005
    assert "REVOKE veltrix_auth FROM veltrix_app;" in v005

    # Column-level revocation: users.password_hash revoked from veltrix_app
    assert "REVOKE ALL ON TABLE public.users FROM veltrix_app;" in v005
    assert (
        "GRANT SELECT (id, email, full_name, is_platform_admin, is_active, created_at, updated_at)"
        in v005
    )

    # 5. Table grants to veltrix_auth_definer are strictly minimal
    for tbl in ("users", "organizations", "organization_memberships"):
        assert f"GRANT SELECT ON TABLE public.{tbl} TO veltrix_auth_definer;" in v005
        assert not re.search(
            rf"GRANT\s+[^;]*\b(INSERT|UPDATE|DELETE|ALL)\b[^;]*ON\s+TABLE\s+public\.{tbl}\s+TO\s+veltrix_auth_definer",
            v005,
            re.I,
        )
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE public.sessions TO veltrix_auth_definer;" in v005
    assert not re.search(
        r"GRANT\s+[^;]*\bDELETE\b[^;]*ON\s+TABLE\s+public\.sessions\s+TO\s+veltrix_auth_definer",
        v005,
        re.I,
    )

    # 6. Scoped RLS policy on organization_memberships for veltrix_auth_definer
    assert (
        "CREATE POLICY auth_bootstrap_membership_policy ON public.organization_memberships" in v005
    )
    assert "TO veltrix_auth_definer" in v005
    assert "FOR SELECT" in v005

    # 7. Role check constraint reconciled with domain roles, excluding PLATFORM_ADMIN
    assert "ALTER TABLE public.organization_memberships" in v005
    domain_org_roles = [
        "OWNER",
        "ADMIN",
        "ANALYST",
        "VIEWER",
        "ORG_OWNER",
        "ORG_ADMIN",
        "FINOPS_ANALYST",
        "INFRASTRUCTURE_ANALYST",
        "AUDITOR",
        "READ_ONLY_VIEWER",
    ]
    constraint_match = re.search(
        r"ADD CONSTRAINT organization_memberships_role_check\s+CHECK\s*\(\s*role IN\s*"
        r"\(([^)]+)\)\)",
        v005,
    )
    assert constraint_match is not None
    for role in domain_org_roles:
        assert f"'{role}'" in constraint_match.group(0)
    assert "'PLATFORM_ADMIN'" not in constraint_match.group(0)

    # 8. Security Definer & Auth Functions with fixed search_path and least-privilege execution
    sec_def_funcs = [
        "veltrix_auth_get_verifier",
        "veltrix_auth_challenge_request",
        "veltrix_session_create",
        "veltrix_auth_resolve_session",
        "veltrix_session_touch",
        "veltrix_session_rotate",
        "veltrix_session_revoke",
        "veltrix_session_revoke_all_for_user",
        "veltrix_auth_verify_membership",
        "veltrix_auth_list_user_organizations",
    ]
    auth_only_funcs = [
        "veltrix_auth_get_verifier",
        "veltrix_auth_challenge_request",
        "veltrix_session_create",
    ]
    operational_funcs = [
        "veltrix_auth_resolve_session",
        "veltrix_session_touch",
        "veltrix_session_rotate",
        "veltrix_session_revoke",
        "veltrix_session_revoke_all_for_user",
        "veltrix_auth_verify_membership",
        "veltrix_auth_list_user_organizations",
        "veltrix_auth_normalize_role",
    ]
    all_funcs = [*sec_def_funcs, "veltrix_auth_normalize_role"]
    for fn in all_funcs:
        assert f"FUNCTION public.{fn}" in v005
        assert f"ALTER FUNCTION public.{fn}" in v005
        assert "OWNER TO veltrix_auth_definer;" in v005
        assert f"REVOKE ALL ON FUNCTION public.{fn}" in v005

    # Authentication-only functions granted to veltrix_auth, revoked from veltrix_app
    for fn in auth_only_funcs:
        assert f"GRANT EXECUTE ON FUNCTION public.{fn}" in v005
        assert "TO veltrix_auth;" in v005
        assert f"REVOKE ALL ON FUNCTION public.{fn}" in v005
        assert "FROM veltrix_app;" in v005

    # Operational session functions granted to veltrix_app and veltrix_auth
    for fn in operational_funcs:
        assert f"GRANT EXECUTE ON FUNCTION public.{fn}" in v005
        assert "TO veltrix_app, veltrix_auth;" in v005

    # All security definer functions specify SET search_path = public, pg_temp
    sec_definer_count = len(re.findall(r"SECURITY\s+DEFINER", v005_no_comments, re.I))
    search_path_count = len(
        re.findall(r"SET\s+search_path\s*=\s*public,\s*pg_temp", v005_no_comments, re.I)
    )
    assert sec_definer_count == len(sec_def_funcs)
    assert search_path_count == len(sec_def_funcs)

    # Identity minimization: resolve_session does NOT expose email or full_name
    resolve_fn_match = re.search(
        r"CREATE OR REPLACE FUNCTION public\.veltrix_auth_resolve_session.*?\$\$;",
        v005,
        re.DOTALL,
    )
    assert resolve_fn_match is not None
    resolve_fn_body = resolve_fn_match.group(0)
    assert "email" not in resolve_fn_body
    assert "full_name" not in resolve_fn_body

    # Auth bootstrap queries never accept caller user_id parameter; only token hash or challenge
    assert "p_session_token_hash TEXT" in v005
    assert "set_config('app.current_org_id'" not in v005

    # 9. Rollback U005 reverses cleanly and protects against data loss
    for fn in all_funcs:
        assert f"DROP FUNCTION IF EXISTS public.{fn}" in u005
    assert (
        "DROP POLICY IF EXISTS auth_bootstrap_membership_policy ON public.organization_memberships;"
        in u005
    )
    assert "DROP ROLE veltrix_auth_definer;" in u005
    assert "DROP ROLE veltrix_auth;" in u005
    assert "DROP TABLE IF EXISTS public.sessions;" in u005
    u005_no_comments = re.sub(r"--[^\n]*", "", u005)
    assert "CASCADE" not in u005_no_comments
    assert "Rollback unsafe:" in u005
    assert "CHECK (role IN ('OWNER', 'ADMIN', 'ANALYST', 'VIEWER'))" in u005


# ---------------------------------------------------------------------------
# 2. SQL Splitter & Discovery Edge Cases
# ---------------------------------------------------------------------------


def test_split_postgres_sql_statements_preserves_dollar_blocks_and_comments() -> None:
    """Verify $$ blocks with internal semicolons split as single statements."""
    script = """
    -- Header comment with semicolon;
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veltrix_app') THEN
            CREATE ROLE veltrix_app WITH NOLOGIN NOBYPASSRLS;
        END IF;
    END $$;
    /* Nested /* comment; */ still comment */
    GRANT USAGE ON SCHEMA public TO veltrix_app;
    """
    stmts = split_postgres_sql_statements(script)
    assert len(stmts) == 2
    assert stmts[0].startswith("DO $$")
    assert stmts[0].endswith("END $$")
    assert stmts[1] == "GRANT USAGE ON SCHEMA public TO veltrix_app"


@pytest.mark.parametrize(
    "bad_sql,match",
    [
        ("DO $$ BEGIN SELECT 1;", "dollar-quoted"),
        ("SELECT 'unterminated;", "single-quoted"),
        ('SELECT "unterminated;', "double-quoted"),
        ("/* unterminated comment", "block comment"),
    ],
)
def test_split_postgres_sql_rejects_unterminated_tokens(bad_sql: str, match: str) -> None:
    """Verify malformed SQL literals/blocks fail closed before DB execution."""
    with pytest.raises(MigrationValidationError, match=match):
        split_postgres_sql_statements(bad_sql)


def test_checksum_normalization_identical_for_crlf_and_lf() -> None:
    """Verify canonical checksum ignores OS newline differences."""
    assert compute_sha256("SELECT 1;\r\nSELECT 2;\r\n") == compute_sha256("SELECT 1;\nSELECT 2;\n")


def test_discover_rejects_duplicate_versions_gaps_and_missing_rollbacks(tmp_path: Path) -> None:
    """Verify migration discovery fails closed on gaps, duplicates, or missing U-files."""
    (tmp_path / "V001__init.sql").write_text("CREATE TABLE a (id INT);", encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="missing its paired rollback"):
        discover_postgres_migrations(tmp_path)

    (tmp_path / "U001__init.sql").write_text("DROP TABLE a;", encoding="utf-8")
    (tmp_path / "V003__gap.sql").write_text("CREATE TABLE b (id INT);", encoding="utf-8")
    (tmp_path / "U003__gap.sql").write_text("DROP TABLE b;", encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="strictly contiguous"):
        discover_postgres_migrations(tmp_path)

    (tmp_path / "V003__gap.sql").unlink()
    (tmp_path / "U003__gap.sql").unlink()
    (tmp_path / "V001__dup.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="Duplicate forward migration"):
        discover_postgres_migrations(tmp_path)


def test_discover_rejects_hardcoded_password_literal(tmp_path: Path) -> None:
    """Verify SQL files with embedded password literals are rejected by static validation."""
    (tmp_path / "V001__bad_role.sql").write_text(
        "CREATE ROLE app WITH LOGIN PASSWORD 'secret123';", encoding="utf-8"
    )
    (tmp_path / "U001__bad_role.sql").write_text("DROP ROLE app;", encoding="utf-8")
    with pytest.raises(MigrationValidationError, match="hardcoded password literal"):
        discover_postgres_migrations(tmp_path)


# ---------------------------------------------------------------------------
# 3. Migration Credentials Separation & Startup Non-Execution
# ---------------------------------------------------------------------------


def test_resolve_migration_url_never_falls_back_to_runtime_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify VELTRIX_DATABASE_URL is never used as fallback for migrations."""
    monkeypatch.delenv("VELTRIX_MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.setenv("VELTRIX_DATABASE_URL", "postgresql://veltrix_app_login:pw@db.local:5432/v")

    settings = Settings(database_url="postgresql://veltrix_app_login:pw@db.local:5432/v")
    with pytest.raises(MigrationPrivilegeError, match="VELTRIX_MIGRATION_DATABASE_URL"):
        resolve_migration_database_url(settings=settings)


def test_resolve_migration_url_rejects_runtime_role_and_matching_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify veltrix_app or runtime-identical URLs are refused cleanly without secret leakage."""
    monkeypatch.delenv("VELTRIX_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(MigrationPrivilegeError, match="veltrix_app"):
        resolve_migration_database_url(
            "postgresql://veltrix_app:TopSecret99@ep-test.ap-southeast-1.aws.neon.tech/neondb"
        )

    owner_url = "postgresql://neondb_owner:OwnerSecret@ep-test.ap-southeast-1.aws.neon.tech/neondb"
    with pytest.raises(MigrationPrivilegeError, match="distinct from runtime"):
        resolve_migration_database_url(owner_url, app_database_url=owner_url)

    resolved = resolve_migration_database_url(
        owner_url,
        app_database_url="postgresql://veltrix_app_login:AppSecret@ep-test.ap-southeast-1.aws.neon.tech/neondb",
    )
    assert "sslmode=require" in resolved
    assert resolved.startswith("postgresql://neondb_owner:")


def test_cli_verify_succeeds_without_database_connection() -> None:
    """Verify `verify` subcommand inspects bundled migrations offline with zero DB connection."""
    exit_code = main(["verify"])
    assert exit_code == 0


# ---------------------------------------------------------------------------
# 4. Forward Execution, Dry-Run, Tamper Detection, Partial Recovery & Rollback
# ---------------------------------------------------------------------------


def test_dry_run_status_and_idempotent_apply(tmp_path: Path) -> None:
    """Verify dry-run does not mutate DB, apply records all versions, and re-run is a no-op."""
    (tmp_path / "V001__t1.sql").write_text("CREATE TABLE t1 (id UUID PRIMARY KEY);", "utf-8")
    (tmp_path / "U001__t1.sql").write_text("DROP TABLE t1;", "utf-8")
    (tmp_path / "V002__t2.sql").write_text("CREATE TABLE t2 (id UUID PRIMARY KEY);", "utf-8")
    (tmp_path / "U002__t2.sql").write_text("DROP TABLE t2;", "utf-8")

    provider = _FakePostgresProvider()

    status_before = inspect_migration_status(_as_mgr(provider), tmp_path, check_db=True)
    assert [m.version for m in status_before.pending] == [1, 2]
    assert not provider.schema_migrations_exists

    planned = run_postgres_migrations(_as_mgr(provider), tmp_path, dry_run=True)
    assert [p.status for p in planned] == ["DRY_RUN_PENDING", "DRY_RUN_PENDING"]
    assert not provider.schema_migrations_exists
    assert provider.recorded_migrations == {}

    applied = run_postgres_migrations(_as_mgr(provider), tmp_path, dry_run=False)
    assert [r.version for r in applied] == [1, 2]
    assert bool(provider.schema_migrations_exists)

    reapplied = run_postgres_migrations(_as_mgr(provider), tmp_path, dry_run=False)
    assert reapplied == []


def test_modified_historical_migration_rejected_and_partial_error_rolls_back(
    tmp_path: Path,
) -> None:
    """Verify tampered checksum fails closed and runtime SQL errors roll back atomically."""
    v1 = tmp_path / "V001__t1.sql"
    v1.write_text("CREATE TABLE t1 (id UUID PRIMARY KEY);", "utf-8")
    (tmp_path / "U001__t1.sql").write_text("DROP TABLE t1;", "utf-8")
    v2 = tmp_path / "V002__t2.sql"
    v2.write_text("CREATE TABLE t2 (id UUID PRIMARY KEY);\nTRIGGER_FAIL;", "utf-8")
    (tmp_path / "U002__t2.sql").write_text("DROP TABLE t2;", "utf-8")

    provider = _FakePostgresProvider()
    provider.fail_on_substring = "TRIGGER_FAIL"

    # V001 succeeds; V002 fails mid-way -> atomic rollback of V002, secret scrubbed in error
    with pytest.raises(PostgresMigrationError, match="V002") as exc_info:
        run_postgres_migrations(_as_mgr(provider), tmp_path)
    assert "s3cr3t" not in str(exc_info.value)
    assert list(provider.recorded_migrations.keys()) == [1]

    # Fix V002, clear failure, tamper V001 -> must raise MigrationChecksumMismatchError
    provider.fail_on_substring = None
    v2.write_text("CREATE TABLE t2 (id UUID PRIMARY KEY);", "utf-8")
    v1.write_text("CREATE TABLE t1 (id UUID PRIMARY KEY, extra TEXT);", "utf-8")

    with pytest.raises(MigrationChecksumMismatchError, match="Checksum mismatch"):
        run_postgres_migrations(_as_mgr(provider), tmp_path)


def test_partial_and_missing_and_out_of_order_detection(tmp_path: Path) -> None:
    """Verify IN_PROGRESS row, deleted disk file, and out-of-order version are caught."""
    v1 = tmp_path / "V001__a.sql"
    v1.write_text("CREATE TABLE a (id INT);", "utf-8")
    (tmp_path / "U001__a.sql").write_text("DROP TABLE a;", "utf-8")
    v2 = tmp_path / "V002__b.sql"
    v2.write_text("CREATE TABLE b (id INT);", "utf-8")
    (tmp_path / "U002__b.sql").write_text("DROP TABLE b;", "utf-8")

    provider = _FakePostgresProvider()
    provider.schema_migrations_exists = True
    provider.recorded_migrations = {
        1: {
            "version": 1,
            "name": "a",
            "checksum": compute_sha256("CREATE TABLE a (id INT);"),
            "status": "IN_PROGRESS",
            "applied_by": "neondb_owner",
            "applied_at": datetime.now(UTC),
            "execution_duration_ms": 10,
        }
    }
    with pytest.raises(MigrationPartialStateError, match="IN_PROGRESS"):
        run_postgres_migrations(_as_mgr(provider), tmp_path)

    # Out-of-order: V002 applied while V001 still pending
    provider.recorded_migrations = {
        2: {
            "version": 2,
            "name": "b",
            "checksum": compute_sha256("CREATE TABLE b (id INT);"),
            "status": "APPLIED",
            "applied_by": "neondb_owner",
            "applied_at": datetime.now(UTC),
            "execution_duration_ms": 10,
        }
    }
    with pytest.raises(MigrationValidationError, match="Out-of-order"):
        run_postgres_migrations(_as_mgr(provider), tmp_path)

    # Missing historical applied file on disk (V003 recorded in DB, only V001..V002 on disk)
    provider.recorded_migrations = {
        1: {
            "version": 1,
            "name": "a",
            "checksum": compute_sha256("CREATE TABLE a (id INT);"),
            "status": "APPLIED",
            "applied_by": "neondb_owner",
            "applied_at": datetime.now(UTC),
            "execution_duration_ms": 10,
        },
        3: {
            "version": 3,
            "name": "deleted_migration",
            "checksum": "abc",
            "status": "APPLIED",
            "applied_by": "neondb_owner",
            "applied_at": datetime.now(UTC),
            "execution_duration_ms": 10,
        },
    }
    with pytest.raises(MigrationValidationError, match="missing from disk"):
        run_postgres_migrations(_as_mgr(provider), tmp_path)


def test_run_migrations_refuses_runtime_role_session(tmp_path: Path) -> None:
    """Verify session running as veltrix_app is rejected before executing DDL."""
    (tmp_path / "V001__a.sql").write_text("CREATE TABLE a (id INT);", "utf-8")
    (tmp_path / "U001__a.sql").write_text("DROP TABLE a;", "utf-8")

    provider = _FakePostgresProvider(current_user="veltrix_app")
    with pytest.raises(MigrationPrivilegeError, match="veltrix_app"):
        run_postgres_migrations(_as_mgr(provider), tmp_path)


def test_rollback_safety_guards_and_clean_reapply() -> None:
    """Verify rollback blocks unsafe data drops and supports clean forward re-apply."""
    provider = _FakePostgresProvider()
    run_postgres_migrations(_as_mgr(provider), POSTGRES_MIGRATIONS_DIR)
    assert sorted(provider.recorded_migrations.keys()) == [1, 2, 3, 4, 5]

    # Empty reason blocked
    with pytest.raises(UnsafeRollbackError, match="audit reason"):
        rollback_postgres_migration(_as_mgr(provider), target_version=2, reason="   ")

    # Destructive DDL without allow_destructive blocked
    with pytest.raises(UnsafeRollbackError, match="allow_destructive=True"):
        rollback_postgres_migration(
            _as_mgr(provider),
            target_version=0,
            reason="rollback test",
            allow_destructive=False,
        )

    # Rolling back U005 requires allow_destructive=True because it drops sessions table
    rolled_v5 = rollback_postgres_migration(
        _as_mgr(provider),
        target_version=4,
        reason="Rollback sessions and auth bootstrap",
        allow_destructive=True,
    )
    assert rolled_v5 == [5]
    assert provider.recorded_migrations[5]["status"] == "ROLLED_BACK"

    # Non-destructive rollback U004 + U003 -> target_version=2 succeeds without allow_destructive
    rolled_rls = rollback_postgres_migration(
        _as_mgr(provider),
        target_version=2,
        reason="Temporarily disable RLS and composite FKs in staging",
    )
    assert rolled_rls == [4, 3]
    assert provider.recorded_migrations[4]["status"] == "ROLLED_BACK"
    assert provider.recorded_migrations[3]["status"] == "ROLLED_BACK"

    # Destructive rollback U001 with populated tenant data fails even with allow_destructive=True
    provider.table_row_counts["organizations"] = 3
    with pytest.raises(UnsafeRollbackError, match="Automatic dropping of user data is prohibited"):
        rollback_postgres_migration(
            _as_mgr(provider),
            target_version=0,
            reason="Full teardown",
            allow_destructive=True,
        )

    # Empty tables + allow_destructive=True completes rollback in reverse order [2, 1]
    provider.table_row_counts.clear()
    rolled_rest = rollback_postgres_migration(
        _as_mgr(provider),
        target_version=0,
        reason="Empty schema teardown",
        allow_destructive=True,
    )
    assert rolled_rest == [2, 1]

    # Re-applying forward migrations after rollback succeeds cleanly
    reapplied = run_postgres_migrations(_as_mgr(provider), POSTGRES_MIGRATIONS_DIR)
    assert [r.version for r in reapplied] == [1, 2, 3, 4, 5]


async def test_startup_lifespan_never_auto_runs_postgres_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify PostgreSQL migrations do NOT execute automatically on normal daemon startup."""

    class _StubPgProvider(_FakePostgresProvider):
        is_initialized = True

        def initialize(self) -> None:
            pass

        def verify_runtime_role(self) -> None:
            pass

        def close(self) -> None:
            pass

    class _StubAuthPgProvider:
        is_initialized = True

        def initialize(self) -> None:
            pass

        def verify_runtime_role(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        "veltrix_daemon.storage.postgres_migration.run_postgres_migrations",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("run_postgres_migrations must never run automatically at startup")
        ),
    )

    app = FastAPI()
    app.state.settings = Settings(
        data_dir=tmp_path,
        database_url="postgresql://veltrix_app_login:pw@db.local:5432/veltrix",
        auth_database_url="postgresql://veltrix_auth_login:pw@db.local:5432/veltrix",
        migration_database_url="postgresql://neondb_owner:pw@db.local:5432/veltrix",
    )
    app.state.db_provider = _StubPgProvider()
    app.state.auth_db_provider = _StubAuthPgProvider()

    async with lifespan(app):
        assert app.state.db_backend == DatabaseBackend.POSTGRESQL
        assert app.state.db_provider.executed_sql == []


# ---------------------------------------------------------------------------
# 5. PR A2.2 Remediation: Concurrency TOCTOU, Rollback, SCRAM & Splitter Tests
# ---------------------------------------------------------------------------


def test_competing_runner_toctou_skips_concurrently_committed_migration(
    tmp_path: Path,
) -> None:
    """MIG-F01: Competing commit between pre-flight and apply tx is skipped cleanly (mocked).

    Note: In-memory fake tests state re-checking and non-overwrite logic under the lock;
    actual multi-session ``pg_advisory_xact_lock`` server blocking requires live PostgreSQL.
    """
    v1_sql = "CREATE TABLE concurrent_t1 (id INT PRIMARY KEY);"
    v2_sql = "CREATE TABLE concurrent_t2 (id INT PRIMARY KEY);"
    (tmp_path / "V001__first.sql").write_text(v1_sql, "utf-8")
    (tmp_path / "U001__first.sql").write_text("DROP TABLE concurrent_t1;", "utf-8")
    (tmp_path / "V002__second.sql").write_text(v2_sql, "utf-8")
    (tmp_path / "U002__second.sql").write_text("DROP TABLE concurrent_t2;", "utf-8")

    provider = _FakePostgresProvider()
    other_applied_at = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    v1_checksum = compute_sha256(v1_sql)

    def simulate_runner_a_commit_v1(tx_index: int, state: _FakePostgresProvider) -> None:
        # tx_index == 1 is Runner B pre-flight; tx_index == 2 is Runner B apply V001 tx.
        if tx_index == 2 and 1 not in state.recorded_migrations:
            state.schema_migrations_exists = True
            state.recorded_migrations[1] = {
                "version": 1,
                "name": "first",
                "checksum": v1_checksum,
                "status": "APPLIED",
                "applied_by": "runner_a_owner",
                "applied_at": other_applied_at,
                "execution_duration_ms": 42,
            }

    provider.on_advisory_lock = simulate_runner_a_commit_v1
    applied = run_postgres_migrations(_as_mgr(provider), tmp_path)

    # Runner B skipped V001 without executing V001 DDL or overwriting runner_a's audit row.
    assert [r.version for r in applied] == [2]
    assert not any("concurrent_t1" in sql for sql in provider.executed_sql)
    assert any("concurrent_t2" in sql for sql in provider.executed_sql)
    assert provider.recorded_migrations[1]["applied_by"] == "runner_a_owner"
    assert provider.recorded_migrations[1]["applied_at"] == other_applied_at


def test_competing_runner_checksum_conflict_under_lock_fails_closed(tmp_path: Path) -> None:
    """MIG-F01: Divergent concurrent commit under lock raises MigrationChecksumMismatchError."""
    (tmp_path / "V001__first.sql").write_text("CREATE TABLE c1 (id INT);", "utf-8")
    (tmp_path / "U001__first.sql").write_text("DROP TABLE c1;", "utf-8")

    provider = _FakePostgresProvider()

    def simulate_divergent_commit(tx_index: int, state: _FakePostgresProvider) -> None:
        if tx_index == 2:
            state.schema_migrations_exists = True
            state.recorded_migrations[1] = {
                "version": 1,
                "name": "first",
                "checksum": "0" * 64,
                "status": "APPLIED",
                "applied_by": "runner_a_owner",
                "applied_at": datetime.now(UTC),
                "execution_duration_ms": 10,
            }

    provider.on_advisory_lock = simulate_divergent_commit
    with pytest.raises(MigrationChecksumMismatchError, match="Checksum mismatch"):
        run_postgres_migrations(_as_mgr(provider), tmp_path)
    assert not any("CREATE TABLE c1" in sql for sql in provider.executed_sql)


def test_schema_migrations_insert_refuses_to_overwrite_applied_record() -> None:
    """MIG-F01: Guarded ON CONFLICT WHERE ROLLED_BACK rejects overwriting APPLIED rows."""
    provider = _FakePostgresProvider()
    provider.schema_migrations_exists = True
    provider.recorded_migrations[1] = {
        "version": 1,
        "name": "existing",
        "checksum": "a" * 64,
        "status": "APPLIED",
        "applied_by": "neondb_owner",
        "applied_at": datetime.now(UTC),
        "execution_duration_ms": 5,
    }
    with provider.transaction() as tx:
        row = tx.fetchone(
            """
            INSERT INTO schema_migrations (
                version, name, checksum, status, applied_by, applied_at, execution_duration_ms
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
            (1, "existing", "b" * 64, "intruder", 1),
        )
    assert row is None
    assert provider.recorded_migrations[1]["checksum"] == "a" * 64


def test_rollback_rejects_invalid_target_version_before_noop() -> None:
    """MIG-F02: target_version > highest_applied raises UnsafeRollbackError instead of []."""
    provider = _FakePostgresProvider()

    # Empty DB: target_version=0 is a safe no-op, but target_version=1 must fail closed
    assert rollback_postgres_migration(_as_mgr(provider), target_version=0, reason="noop") == []
    with pytest.raises(UnsafeRollbackError, match="exceeds current highest applied"):
        rollback_postgres_migration(_as_mgr(provider), target_version=1, reason="invalid target")

    # Apply V001..V002 only; rolling back to target_version=3 (valid on disk) or 99 must fail
    run_postgres_migrations(_as_mgr(provider), POSTGRES_MIGRATIONS_DIR, target_version=2)
    with pytest.raises(UnsafeRollbackError, match="exceeds current highest applied"):
        rollback_postgres_migration(_as_mgr(provider), target_version=3, reason="too high")
    with pytest.raises(UnsafeRollbackError, match="exceeds current highest applied"):
        rollback_postgres_migration(_as_mgr(provider), target_version=99, reason="nonexistent")


def test_rollback_discovers_non_core_populated_tables_via_pg_tables(tmp_path: Path) -> None:
    """MIG-F02: Destructive rollback checks all public tables dynamically, not core-only."""
    (tmp_path / "V001__stage_d.sql").write_text(
        "CREATE TABLE future_stage_d_workloads (id UUID PRIMARY KEY);", "utf-8"
    )
    (tmp_path / "U001__stage_d.sql").write_text("DROP TABLE future_stage_d_workloads;", "utf-8")

    provider = _FakePostgresProvider()
    run_postgres_migrations(_as_mgr(provider), tmp_path)
    provider.table_row_counts["future_stage_d_workloads"] = 7

    with pytest.raises(UnsafeRollbackError, match="future_stage_d_workloads"):
        rollback_postgres_migration(
            _as_mgr(provider),
            target_version=0,
            migrations_dir=tmp_path,
            reason="attempt teardown with future Stage D rows",
            allow_destructive=True,
        )


def test_rollback_toctou_blocks_concurrent_row_insert_and_skips_concurrent_rollback(
    tmp_path: Path,
) -> None:
    """MIG-F02: Re-checks rows & state inside each locked rollback transaction."""
    (tmp_path / "V001__t1.sql").write_text("CREATE TABLE t1 (id INT);", "utf-8")
    (tmp_path / "U001__t1.sql").write_text("DROP TABLE t1;", "utf-8")
    (tmp_path / "V002__t2.sql").write_text("CREATE TABLE t2 (id INT);", "utf-8")
    (tmp_path / "U002__t2.sql").write_text("DROP TABLE t2;", "utf-8")

    # Case A: row inserted concurrently right before U002 apply tx -> blocked before DROP TABLE t2
    provider_a = _FakePostgresProvider()
    run_postgres_migrations(_as_mgr(provider_a), tmp_path)
    provider_a.executed_sql.clear()
    pre_tx = provider_a.tx_count

    def insert_row_before_u2_exec(tx_index: int, state: _FakePostgresProvider) -> None:
        if tx_index == pre_tx + 2:
            state.table_row_counts["t2"] = 1

    provider_a.on_advisory_lock = insert_row_before_u2_exec
    with pytest.raises(UnsafeRollbackError, match="t2"):
        rollback_postgres_migration(
            _as_mgr(provider_a),
            target_version=0,
            migrations_dir=tmp_path,
            reason="toctou row check",
            allow_destructive=True,
        )
    assert not any("DROP TABLE t2" in sql for sql in provider_a.executed_sql)

    # Case B: U002 rolled back concurrently by another session -> skipped cleanly, U001 still runs
    provider_b = _FakePostgresProvider()
    run_postgres_migrations(_as_mgr(provider_b), tmp_path)
    provider_b.executed_sql.clear()
    base_tx = provider_b.tx_count

    def rollback_u2_concurrently(tx_index: int, state: _FakePostgresProvider) -> None:
        if tx_index == base_tx + 2:
            state.recorded_migrations[2]["status"] = "ROLLED_BACK"

    provider_b.on_advisory_lock = rollback_u2_concurrently
    rolled = rollback_postgres_migration(
        _as_mgr(provider_b),
        target_version=0,
        migrations_dir=tmp_path,
        reason="concurrent rollback skip check",
        allow_destructive=True,
    )
    assert rolled == [1]
    assert not any("DROP TABLE t2" in sql for sql in provider_b.executed_sql)
    assert any("DROP TABLE t1" in sql for sql in provider_b.executed_sql)


def test_build_scram_sha256_verifier_and_provision_hardening() -> None:
    """SEC-F03: Pre-hashes SCRAM-SHA-256 locally, rejects whitespace, scrubs errors & __cause__."""
    verifier = build_scram_sha256_verifier("StrongPassw0rd!#", salt=b"0123456789abcdef")
    assert verifier.startswith("SCRAM-SHA-256$4096:")
    assert "StrongPassw0rd!#" not in verifier
    assert verifier == build_scram_sha256_verifier("StrongPassw0rd!#", salt=b"0123456789abcdef")

    with pytest.raises(MigrationPrivilegeError, match="4096"):
        build_scram_sha256_verifier("StrongPassw0rd!#", iterations=100)
    with pytest.raises(MigrationPrivilegeError, match="salt"):
        build_scram_sha256_verifier("StrongPassw0rd!#", salt=b"short")

    provider = _FakePostgresProvider()
    for bad_pw in (
        "short_pw",
        "   xxxxxxxxxxxxx",
        "ValidLengthButSpace ",
        "internal whitespace1",
        "control\ncharacter123",
    ):
        with pytest.raises(MigrationPrivilegeError):
            provision_app_role_login(_as_mgr(provider), bad_pw)

    # Valid password containing SQL single-quote succeeds cleanly without transmitting plaintext
    secret_pw = "Strong'RuntimePassw0rd!2026"
    provision_app_role_login(_as_mgr(provider), secret_pw)
    alter_sql = [s for s in provider.executed_sql if s.startswith('ALTER ROLE "veltrix_app"')][-1]
    assert "PASSWORD 'SCRAM-SHA-256$4096:" in alter_sql
    assert secret_pw not in alter_sql

    # Simulated DB failure scrubs secrets and clears __cause__ (from None)
    class _LeakyFailProvider(_FakePostgresProvider):
        def transaction(self) -> Any:
            @contextmanager
            def _cm() -> Generator[_FakePostgresTransaction, None, None]:
                class _LeakyTx(_FakePostgresTransaction):
                    def execute(self, query: str, params: Any = None) -> None:
                        if "ALTER ROLE" in query:
                            raise RuntimeError(f"boom while running {query} with {secret_pw}")
                        super().execute(query, params)

                yield _LeakyTx(self)

            return _cm()

    with pytest.raises(PostgresMigrationError) as exc_info:
        provision_app_role_login(_as_mgr(_LeakyFailProvider()), secret_pw)
    assert secret_pw not in str(exc_info.value)
    assert "SCRAM-SHA-256$" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


def test_splitter_missing_rollback_format_and_tx_control_rejection(tmp_path: Path) -> None:
    """MIG-F03: Block comment spacing, formatted U{version} message, and TX-control SQL guard."""
    assert split_postgres_sql_statements("SELECT/*c*/1;") == ["SELECT 1"]
    assert split_postgres_sql_statements("SELECT /* a /* b */ c */ 2;") == ["SELECT  2"]

    (tmp_path / "V001__init.sql").write_text("CREATE TABLE a (id INT);", "utf-8")
    with pytest.raises(MigrationValidationError, match=r"U001__\*\.sql"):
        discover_postgres_migrations(tmp_path)

    (tmp_path / "U001__init.sql").write_text("DROP TABLE a;", "utf-8")
    for bad_tx_sql in (
        "BEGIN;\nCREATE TABLE b (id INT);\nCOMMIT;",
        "START TRANSACTION;\nCREATE TABLE b (id INT);",
        "ROLLBACK;",
    ):
        (tmp_path / "V002__badtx.sql").write_text(bad_tx_sql, "utf-8")
        (tmp_path / "U002__badtx.sql").write_text("DROP TABLE IF EXISTS b;", "utf-8")
        with pytest.raises(MigrationValidationError, match="Transaction-control statement"):
            discover_postgres_migrations(tmp_path)


def test_resolve_migration_url_rejects_same_username_across_pooler_and_direct() -> None:
    """SEC-F04: Catch shared privileged username across pooled/unpooled Neon hostnames."""
    direct_owner = (
        "postgresql://neondb_owner:OwnerSecret@ep-abc.ap-southeast-1.aws.neon.tech/neondb"
    )
    pooled_owner = (
        "postgresql://neondb_owner:OwnerSecret@ep-abc-pooler.ap-southeast-1.aws.neon.tech/neondb"
    )
    with pytest.raises(MigrationPrivilegeError, match="least-privilege runtime role"):
        resolve_migration_database_url(direct_owner, app_database_url=pooled_owner)
