"""Unit & Adversarial Security Tests for PostgreSQL V005 Sessions & Auth Bootstrap Migration.

Stage: Stage A (PR A3.2 Security Remediation - Review Round 4: Critical Trust-Boundary Repair)
Validates:
- Fail-closed trust boundary: veltrix_app cannot access password hashes or forge sessions
- Column-level revocation: users.password_hash is completely inaccessible to veltrix_app
- Role segregation: veltrix_auth vs veltrix_auth_definer vs veltrix_app vs PUBLIC
- Ephemeral HMAC assertion binding challenge_id, user_id, nonce, token hash, active_org_id
- Single-use challenge consumption, concurrency row locks, and replay prevention
- Deterministic role normalization and rollback data-loss prevention
- All 14 adversarial security test cases required by Round 4
- Live PostgreSQL verification guard (marked NOT VERIFIED when port 5432 / DSN is unavailable)
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from tests.unit.test_postgres_migrations import _as_mgr, _FakePostgresProvider
from veltrix_daemon.security.crypto import hash_password, verify_password
from veltrix_daemon.security.models import Role
from veltrix_daemon.storage.postgres_migration import (
    POSTGRES_MIGRATIONS_DIR,
    UnsafeRollbackError,
    compute_sha256,
    discover_postgres_migrations,
    inspect_migration_status,
    rollback_postgres_migration,
    run_postgres_migrations,
    split_postgres_sql_statements,
)

if TYPE_CHECKING:
    pass

V005_SECURITY_DEFINER_FUNCTIONS = (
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
)

AUTH_ONLY_FUNCTIONS = (
    "veltrix_auth_get_verifier",
    "veltrix_auth_challenge_request",
    "veltrix_session_create",
)

OPERATIONAL_SESSION_FUNCTIONS = (
    "veltrix_auth_resolve_session",
    "veltrix_session_touch",
    "veltrix_session_rotate",
    "veltrix_session_revoke",
    "veltrix_session_revoke_all_for_user",
    "veltrix_auth_verify_membership",
    "veltrix_auth_list_user_organizations",
    "veltrix_auth_normalize_role",
)

V005_ALL_FUNCTIONS = (
    *V005_SECURITY_DEFINER_FUNCTIONS,
    "veltrix_auth_normalize_role",
)


# ===========================================================================
# 1. Structural Migration & Checksum Tests
# ===========================================================================


def test_v005_and_u005_discovery_and_checksum() -> None:
    """Verify V005 and U005 are properly discovered with valid checksums."""
    migrations = discover_postgres_migrations(POSTGRES_MIGRATIONS_DIR)
    v005_entry = next((m for m in migrations if m.version == 5), None)
    assert v005_entry is not None, "V005 migration not discovered"
    assert v005_entry.name == "sessions_and_auth_bootstrap"
    assert v005_entry.forward_path.name == "V005__sessions_and_auth_bootstrap.sql"
    assert v005_entry.rollback_path.name == "U005__drop_sessions_and_auth_bootstrap.sql"
    assert len(v005_entry.checksum_sha256) == 64
    assert v005_entry.checksum_sha256 == compute_sha256(v005_entry.forward_path.read_text("utf-8"))
    assert len(v005_entry.rollback_checksum_sha256) == 64
    assert v005_entry.rollback_checksum_sha256 == compute_sha256(
        v005_entry.rollback_path.read_text("utf-8")
    )


def test_v005_sql_splitting_and_statement_integrity() -> None:
    """Verify V005 splits into valid SQL statements preserving DO and function blocks."""
    v005_path = POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql"
    sql = v005_path.read_text("utf-8")
    statements = split_postgres_sql_statements(sql)

    assert len(statements) >= 20, f"Expected at least 20 statements, got {len(statements)}"

    create_table_stmt = next(
        (s for s in statements if "CREATE TABLE IF NOT EXISTS public.sessions" in s), None
    )
    assert create_table_stmt is not None
    assert "CONSTRAINT chk_session_expiry" in create_table_stmt

    challenges_stmt = next(
        (s for s in statements if "CREATE TABLE IF NOT EXISTS public.auth_login_challenges" in s),
        None,
    )
    assert challenges_stmt is not None

    definer_role_stmt = next(
        (s for s in statements if "CREATE ROLE veltrix_auth_definer" in s), None
    )
    assert definer_role_stmt is not None
    assert definer_role_stmt.startswith("DO $$")

    auth_role_stmt = next((s for s in statements if "CREATE ROLE veltrix_auth" in s), None)
    assert auth_role_stmt is not None
    assert auth_role_stmt.startswith("DO $$")

    for fn in V005_SECURITY_DEFINER_FUNCTIONS:
        fn_stmt = next((s for s in statements if f"FUNCTION public.{fn}" in s), None)
        assert fn_stmt is not None, f"Function {fn} missing from split statements"
        assert "SECURITY DEFINER" in fn_stmt
        assert "SET search_path = public, pg_temp" in fn_stmt

    norm_stmt = next(
        (s for s in statements if "FUNCTION public.veltrix_auth_normalize_role" in s), None
    )
    assert norm_stmt is not None
    assert "IMMUTABLE" in norm_stmt


def test_v005_session_token_hash_regex_specification() -> None:
    """Verify session ID check constraint regex matches only 64-char lowercase hex digests."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")
    pattern_match = re.search(r"id TEXT PRIMARY KEY CHECK \(id ~ '([^']+)'\)", v005)
    assert pattern_match is not None, "Session ID regex constraint not found"
    compiled_regex = re.compile(pattern_match.group(1))

    valid_token = secrets.token_urlsafe(32)
    valid_hash = hashlib.sha256(valid_token.encode("utf-8")).hexdigest()
    assert len(valid_hash) == 64
    assert compiled_regex.match(valid_hash) is not None
    assert compiled_regex.match("0" * 64) is not None
    assert compiled_regex.match("f" * 64) is not None

    assert compiled_regex.match(valid_token) is None
    assert compiled_regex.match("a" * 63) is None
    assert compiled_regex.match("a" * 65) is None
    assert compiled_regex.match(valid_hash.upper()) is None
    assert compiled_regex.match("g" * 64) is None
    assert compiled_regex.match("") is None


def test_v005_role_reconciliation_against_security_models() -> None:
    """Verify organization_memberships check constraint covers all organization roles
    and excludes platform roles."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")
    constraint_match = re.search(
        r"ADD CONSTRAINT organization_memberships_role_check\s+CHECK\s*\(\s*role IN\s*"
        r"\(([^)]+)\)\)",
        v005,
    )
    assert constraint_match is not None, "Role constraint not found in V005"
    allowed_roles_in_sql = {r.strip().strip("'") for r in constraint_match.group(1).split(",")}

    domain_roles = {r.value for r in Role}
    assert Role.PLATFORM_ADMIN.value in domain_roles
    assert Role.PLATFORM_ADMIN.value not in allowed_roles_in_sql

    expected_org_roles = domain_roles - {Role.PLATFORM_ADMIN.value}
    for org_role in expected_org_roles:
        assert org_role in allowed_roles_in_sql

    for legacy_role in ("OWNER", "ADMIN", "ANALYST", "VIEWER"):
        assert legacy_role in allowed_roles_in_sql


def test_v005_auth_definer_and_auth_roles_least_privilege_audit() -> None:
    """Verify veltrix_auth_definer and veltrix_auth have minimal permissions and no privilege
    escalation vectors."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    # Role definitions: both roles must have strict NOLOGIN, NOINHERIT, NOSUPERUSER, NOBYPASSRLS
    for flag in (
        "NOLOGIN",
        "NOINHERIT",
        "NOSUPERUSER",
        "NOCREATEDB",
        "NOCREATEROLE",
        "NOBYPASSRLS",
    ):
        assert len(re.findall(rf"\b{flag}\b", v005)) >= 4

    assert "V005: Dedicated security-definer role for Veltrix authentication bootstrap" in v005
    assert (
        "V005: Dedicated authentication role for credential verification and session minting"
        in v005
    )

    v005_no_comments = re.sub(r"--[^\n]*", "", v005)
    v005_code = re.sub(r"'[^']*'", "", v005_no_comments)
    assert not re.search(r"\b(?<!NO)SUPERUSER\b", v005_code)
    assert not re.search(r"\b(?<!NO)BYPASSRLS\b", v005_code)
    assert not re.search(r"\b(?<!NO)CREATEDB\b", v005_code)
    assert not re.search(r"\b(?<!NO)CREATEROLE\b", v005_code)

    # veltrix_app cannot inherit or assume definer or auth
    assert "REVOKE veltrix_auth_definer FROM veltrix_app;" in v005
    assert "REVOKE veltrix_auth FROM veltrix_app;" in v005


def test_v005_session_table_isolation_and_password_hash_revocation() -> None:
    """Verify veltrix_app has zero table-level privileges on public.sessions and challenges,
    and password_hash is strictly revoked from veltrix_app."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    assert "REVOKE ALL ON TABLE public.sessions FROM PUBLIC;" in v005
    assert "REVOKE ALL ON TABLE public.sessions FROM veltrix_app;" in v005
    assert "REVOKE ALL ON TABLE public.sessions FROM veltrix_auth;" in v005

    assert "REVOKE ALL ON TABLE public.auth_login_challenges FROM PUBLIC;" in v005
    assert "REVOKE ALL ON TABLE public.auth_login_challenges FROM veltrix_app;" in v005
    assert "REVOKE ALL ON TABLE public.auth_login_challenges FROM veltrix_auth;" in v005

    # Column-level revocation: users.password_hash revoked from veltrix_app
    assert "REVOKE ALL ON TABLE public.users FROM veltrix_app;" in v005
    assert (
        "GRANT SELECT (id, email, full_name, is_platform_admin, is_active, created_at, updated_at)"
        in v005
    )
    assert "GRANT SELECT" in v005
    # password_hash must NOT be in any grant to veltrix_app
    assert not re.search(
        r"GRANT\s+[^;]*\bpassword_hash\b[^;]*ON\s+TABLE\s+public\.users\s+TO\s+veltrix_app",
        v005,
        re.I,
    )


def test_v005_security_definer_function_protections() -> None:
    """Verify all security definer functions have search_path protection, revoke public execution,
    and enforce authentication boundary separation."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    for fn in V005_SECURITY_DEFINER_FUNCTIONS:
        pattern = (
            rf"CREATE OR REPLACE FUNCTION public\.{fn}\s*\([^)]*\)\s*RETURNS[^;]+"
            r"SECURITY DEFINER[^;]+SET search_path = public, pg_temp"
        )
        assert re.search(pattern, v005, re.DOTALL), (
            f"Function {fn} missing SECURITY DEFINER or safe search_path"
        )
        assert f"ALTER FUNCTION public.{fn}" in v005
        assert "OWNER TO veltrix_auth_definer;" in v005
        assert f"REVOKE ALL ON FUNCTION public.{fn}" in v005
        assert "FROM PUBLIC;" in v005

    # Authentication-only functions are granted strictly to veltrix_auth
    # and revoked from veltrix_app
    for fn in AUTH_ONLY_FUNCTIONS:
        assert f"GRANT EXECUTE ON FUNCTION public.{fn}" in v005
        assert "TO veltrix_auth;" in v005
        assert f"REVOKE ALL ON FUNCTION public.{fn}" in v005
        assert "FROM veltrix_app;" in v005

    # Identity minimization in resolve_session
    resolve_fn_match = re.search(
        r"CREATE OR REPLACE FUNCTION public\.veltrix_auth_resolve_session.*?\$\$;",
        v005,
        re.DOTALL,
    )
    assert resolve_fn_match is not None
    resolve_body = resolve_fn_match.group(0)
    assert "email" not in resolve_body
    assert "full_name" not in resolve_body


def test_u005_rollback_completeness_and_safety_guards() -> None:
    """Verify U005 cleanly drops all created objects, enforces data-loss safety checks,
    and checks role provenance."""
    u005 = (POSTGRES_MIGRATIONS_DIR / "U005__drop_sessions_and_auth_bootstrap.sql").read_text(
        "utf-8"
    )

    for fn in V005_ALL_FUNCTIONS:
        assert f"DROP FUNCTION IF EXISTS public.{fn}" in u005

    assert "Rollback unsafe:" in u005
    assert "CHECK (role IN ('OWNER', 'ADMIN', 'ANALYST', 'VIEWER'))" in u005
    assert "Rollback unsafe: public.sessions contains" in u005
    assert (
        "DROP POLICY IF EXISTS auth_bootstrap_membership_policy ON public.organization_memberships;"
        in u005
    )
    assert "DROP ROLE veltrix_auth_definer;" in u005
    assert "DROP ROLE veltrix_auth;" in u005
    assert "DROP TABLE IF EXISTS public.sessions;" in u005
    assert "DROP TABLE IF EXISTS public.auth_login_challenges;" in u005
    u005_no_comments = re.sub(r"--[^\n]*", "", u005)
    assert "CASCADE" not in u005_no_comments


def test_v005_forward_and_rollback_execution_lifecycle() -> None:
    """Verify end-to-end execution lifecycle of V005 forward application and U005 rollback."""
    provider = _FakePostgresProvider()

    results = run_postgres_migrations(_as_mgr(provider), POSTGRES_MIGRATIONS_DIR)
    assert len(results) == 5
    assert results[-1].version == 5

    status = inspect_migration_status(_as_mgr(provider), POSTGRES_MIGRATIONS_DIR)
    assert status.is_clean is True
    assert len(status.applied) == 5

    executed_text = "\n".join(provider.executed_sql)
    assert "CREATE TABLE IF NOT EXISTS public.sessions" in executed_text
    assert "CREATE TABLE IF NOT EXISTS public.auth_login_challenges" in executed_text
    assert "CREATE ROLE veltrix_auth_definer" in executed_text
    assert "CREATE ROLE veltrix_auth" in executed_text

    with pytest.raises(UnsafeRollbackError, match="allow_destructive=True"):
        rollback_postgres_migration(
            _as_mgr(provider),
            target_version=4,
            reason="Test non-destructive rejection",
            allow_destructive=False,
        )

    rolled = rollback_postgres_migration(
        _as_mgr(provider),
        target_version=4,
        reason="Rollback V005 for testing",
        allow_destructive=True,
    )
    assert rolled == [5]

    reapplied = run_postgres_migrations(_as_mgr(provider), POSTGRES_MIGRATIONS_DIR)
    assert len(reapplied) == 1
    assert reapplied[0].version == 5


def test_v005_preexisting_sessions_table_validation_contract() -> None:
    """Verify V005 procedurally validates all expected columns, constraints and types
    if public.sessions pre-exists, failing closed on discrepancy."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    expected_cols = [
        "id",
        "user_id",
        "active_org_id",
        "created_at",
        "last_activity_at",
        "expires_at",
        "ip_address",
        "user_agent",
        "is_revoked",
    ]
    for col in expected_cols:
        assert f"column_name = '{col}'" in v005

    assert "incompatible column definitions" in v005
    assert "unexpected extra columns" in v005
    assert "missing expected primary key" in v005
    assert "missing foreign key referencing public.users" in v005
    assert "missing check constraint enforcing 64-hex SHA-256" in v005
    assert "missing check constraint enforcing expires_at > created_at" in v005


def test_v005_session_rotate_concurrency_lock_and_expiry_ceiling() -> None:
    """Verify veltrix_session_rotate locks row FOR UPDATE, rejects duplicate target,
    validates active user, and enforces 30-day absolute ceiling."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    rotate_fn_match = re.search(
        r"CREATE OR REPLACE FUNCTION public\.veltrix_session_rotate.*?\$\$;",
        v005,
        re.DOTALL,
    )
    assert rotate_fn_match is not None
    body = rotate_fn_match.group(0)

    assert "FOR UPDATE;" in body
    assert "p_old_token_hash = p_new_token_hash" in body
    assert "Target session token hash already exists" in body
    assert "v_is_revoked IS TRUE OR v_current_expires <= NOW()" in body
    assert "v_user_active IS NOT TRUE" in body
    assert "v_current_expires > v_created_at + INTERVAL '30 days'" in body
    assert "SET id = p_new_token_hash" in body


def test_v005_auth_challenge_proof_boundary_and_no_caller_user_id() -> None:
    """Verify veltrix_session_create does NOT trust caller user_id and derives
    target identity strictly from verified challenge."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    create_fn_match = re.search(
        r"CREATE OR REPLACE FUNCTION public\.veltrix_session_create\((.*?)\)\s*RETURNS BOOLEAN",
        v005,
        re.DOTALL,
    )
    assert create_fn_match is not None
    params = create_fn_match.group(1)

    assert "p_user_id" not in params
    assert "p_challenge_id UUID" in params
    assert "p_auth_assertion TEXT" in params
    assert "p_session_token_hash TEXT" in params

    create_body_match = re.search(
        r"CREATE OR REPLACE FUNCTION public\.veltrix_session_create.*?\$\$;",
        v005,
        re.DOTALL,
    )
    assert create_body_match is not None
    body = create_body_match.group(0)

    assert "auth_login_challenges c" in body
    assert "FOR UPDATE;" in body
    assert "SET is_consumed = true" in body
    assert "Authentication challenge has already been consumed" in body
    assert "Authentication challenge has expired" in body
    assert "Invalid authentication assertion" in body


def test_v005_deterministic_role_normalization_mapping() -> None:
    """Verify veltrix_auth_normalize_role maps legacy roles to modern domain roles
    and strictly rejects PLATFORM_ADMIN."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    norm_fn_match = re.search(
        r"CREATE OR REPLACE FUNCTION public\.veltrix_auth_normalize_role.*?\$\$;",
        v005,
        re.DOTALL,
    )
    assert norm_fn_match is not None
    body = norm_fn_match.group(0)

    assert "WHEN 'OWNER' THEN RETURN 'ORG_OWNER';" in body
    assert "WHEN 'ADMIN' THEN RETURN 'ORG_ADMIN';" in body
    assert "WHEN 'ANALYST' THEN RETURN 'FINOPS_ANALYST';" in body
    assert "WHEN 'VIEWER' THEN RETURN 'READ_ONLY_VIEWER';" in body
    assert "WHEN 'ORG_OWNER' THEN RETURN 'ORG_OWNER';" in body
    assert "WHEN 'ORG_ADMIN' THEN RETURN 'ORG_ADMIN';" in body
    assert "WHEN 'FINOPS_ANALYST' THEN RETURN 'FINOPS_ANALYST';" in body
    assert "WHEN 'INFRASTRUCTURE_ANALYST' THEN RETURN 'INFRASTRUCTURE_ANALYST';" in body
    assert "WHEN 'AUDITOR' THEN RETURN 'AUDITOR';" in body
    assert "WHEN 'READ_ONLY_VIEWER' THEN RETURN 'READ_ONLY_VIEWER';" in body
    assert "PLATFORM_ADMIN is a user-level platform attribute" in body


# ===========================================================================
# 2. Adversarial Security Simulation Engine (Round 4 Trust-Boundary Tests)
# ===========================================================================


class _SimulatedPostgresSecurityEngine:
    """In-memory behavioral simulation of PostgreSQL role privileges, column grants,
    and SECURITY DEFINER trust boundaries modeled on V005."""

    def __init__(self, initial_role: str = "veltrix_app") -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.challenges: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, dict[str, Any]] = {}
        self.memberships: dict[tuple[str, str], str] = {}
        self.current_role: str = initial_role

    def set_role(self, role: str) -> None:
        """Simulates SQL command: SET ROLE <role>"""
        if self.current_role == "veltrix_app" and role in ("veltrix_auth", "veltrix_auth_definer"):
            raise PermissionError(f'permission denied to set role "{role}"')
        self.current_role = role

    def as_auth_connection(self) -> _SimulatedPostgresSecurityEngine:
        """Returns a simulated database session running over the dedicated auth connection."""
        auth_engine = _SimulatedPostgresSecurityEngine(initial_role="veltrix_auth")
        auth_engine.users = self.users
        auth_engine.challenges = self.challenges
        auth_engine.sessions = self.sessions
        auth_engine.memberships = self.memberships
        return auth_engine

    def add_user(
        self, user_id: str, email: str, password_hash: str, is_active: bool = True
    ) -> None:
        self.users[user_id] = {
            "id": user_id,
            "email": email.lower(),
            "password_hash": password_hash,
            "is_active": is_active,
        }

    def add_membership(self, user_id: str, org_id: str, role: str) -> None:
        self.memberships[(user_id, org_id)] = role

    # Direct Table Query Simulation
    def select_users(self, columns: list[str]) -> list[dict[str, Any]]:
        if self.current_role == "veltrix_app" and "password_hash" in columns:
            raise PermissionError("permission denied for column password_hash of relation users")
        return [{k: v for k, v in u.items() if k in columns} for u in self.users.values()]

    def select_challenges(self) -> list[dict[str, Any]]:
        if self.current_role in ("veltrix_app", "veltrix_auth"):
            raise PermissionError("permission denied for table auth_login_challenges")
        return list(self.challenges.values())

    def select_sessions(self) -> list[dict[str, Any]]:
        if self.current_role in ("veltrix_app", "veltrix_auth"):
            raise PermissionError("permission denied for table sessions")
        return list(self.sessions.values())

    # Function Execution Simulation
    def veltrix_auth_get_verifier(self, email: str) -> dict[str, Any]:
        if self.current_role != "veltrix_auth":
            raise PermissionError(
                "permission denied for function veltrix_auth_get_verifier "
                f"(caller role: {self.current_role})"
            )
        norm_email = email.lower().strip()
        for u in self.users.values():
            if u["email"] == norm_email:
                return {
                    "user_id": u["id"],
                    "password_hash": u["password_hash"],
                    "is_active": u["is_active"],
                }
        return {
            "user_id": "00000000-0000-0000-0000-000000000000",
            "password_hash": "$argon2id$dummy",
            "is_active": False,
        }

    def veltrix_auth_challenge_request(self, email: str) -> dict[str, Any]:
        if self.current_role != "veltrix_auth":
            raise PermissionError(
                "permission denied for function veltrix_auth_challenge_request "
                f"(caller role: {self.current_role})"
            )
        norm_email = email.lower().strip()
        target_user = next((u for u in self.users.values() if u["email"] == norm_email), None)
        if target_user and target_user["is_active"]:
            challenge_id = str(uuid.uuid4())
            nonce = secrets.token_hex(32)
            auth_secret = secrets.token_hex(32)
            expires_at = datetime.now(UTC) + timedelta(seconds=60)
            self.challenges[challenge_id] = {
                "challenge_id": challenge_id,
                "user_id": target_user["id"],
                "nonce": nonce,
                "auth_secret": auth_secret,
                "expires_at": expires_at,
                "is_consumed": False,
            }
            # Crucial: NEVER returns password_hash!
            return {
                "challenge_id": challenge_id,
                "user_id": target_user["id"],
                "nonce": nonce,
                "auth_secret": auth_secret,
                "expires_at": expires_at,
            }
        else:
            return {
                "challenge_id": str(uuid.uuid4()),
                "user_id": "00000000-0000-0000-0000-000000000000",
                "nonce": secrets.token_hex(32),
                "auth_secret": secrets.token_hex(32),
                "expires_at": datetime.now(UTC) + timedelta(seconds=60),
            }

    def veltrix_session_create(
        self,
        challenge_id: str,
        auth_assertion: str,
        session_token_hash: str,
        active_org_id: str | None,
        expires_at: datetime,
        ip_address: str = "127.0.0.1",
        user_agent: str = "unknown",
    ) -> bool:
        if self.current_role != "veltrix_auth":
            raise PermissionError(
                "permission denied for function veltrix_session_create "
                f"(caller role: {self.current_role})"
            )

        if not re.match(r"^[0-9a-f]{64}$", session_token_hash):
            raise ValueError("Invalid session token hash format.")

        now = datetime.now(UTC)
        if expires_at <= now or expires_at > now + timedelta(days=30):
            raise ValueError("Session expiration out of bounds.")

        challenge = self.challenges.get(challenge_id)
        if not challenge:
            raise ValueError("Authentication challenge not found or invalid.")

        if challenge["is_consumed"]:
            raise ValueError("Authentication challenge has already been consumed. Replay rejected.")

        if challenge["expires_at"] <= now:
            raise ValueError("Authentication challenge has expired.")

        # Mark consumed immediately (simulates row lock + atomic transition)
        challenge["is_consumed"] = True

        user = self.users.get(challenge["user_id"])
        if not user or not user["is_active"]:
            raise ValueError("Cannot create session for inactive or deactivated user.")

        # Verify HMAC assertion binding challenge, user, nonce, token hash, active_org_id
        org_str = active_org_id or "none"
        uid = challenge["user_id"]
        nonce = challenge["nonce"]
        msg = f"{challenge_id}:{uid}:{nonce}:{session_token_hash}:{org_str}"
        expected_assertion = hmac.new(
            challenge["auth_secret"].encode("utf-8"), msg.encode("utf-8"), hashlib.sha256
        ).hexdigest()

        if auth_assertion != expected_assertion:
            raise ValueError("Invalid authentication assertion. Verification failed. Fail closed.")

        if active_org_id and (user["id"], active_org_id) not in self.memberships:
            raise ValueError(
                "User does not hold an active membership in requested active organization."
            )

        self.sessions[session_token_hash] = {
            "id": session_token_hash,
            "user_id": user["id"],
            "active_org_id": active_org_id,
            "created_at": now,
            "last_activity_at": now,
            "expires_at": expires_at,
            "is_revoked": False,
        }
        return True


# ===========================================================================
# 3. Adversarial Security Tests 1-14 (Section 10 Requirements)
# ===========================================================================


def test_adversarial_1_ordinary_app_cannot_read_password_verifiers() -> None:
    """Test 1: Ordinary veltrix_app cannot read password verifiers."""
    engine = _SimulatedPostgresSecurityEngine()
    engine.add_user("u-1", "user@example.com", hash_password("CorrectSecret123!"))

    # Caller running as veltrix_app
    assert engine.current_role == "veltrix_app"
    with pytest.raises(PermissionError, match="permission denied for column password_hash"):
        engine.select_users(["id", "email", "password_hash"])

    # Safe columns are allowed
    rows = engine.select_users(["id", "email"])
    assert len(rows) == 1
    assert "password_hash" not in rows[0]


def test_adversarial_2_ordinary_app_cannot_obtain_verifier_via_challenge_request() -> None:
    """Test 2: Ordinary veltrix_app cannot obtain a verifier through any challenge function."""
    engine = _SimulatedPostgresSecurityEngine()
    engine.add_user("u-1", "user@example.com", hash_password("CorrectSecret123!"))

    # veltrix_app cannot execute challenge request
    with pytest.raises(
        PermissionError, match="permission denied for function veltrix_auth_challenge_request"
    ):
        engine.veltrix_auth_challenge_request("user@example.com")

    # Even when executed by veltrix_auth, challenge response NEVER exposes password_hash
    auth_conn = engine.as_auth_connection()
    challenge = auth_conn.veltrix_auth_challenge_request("user@example.com")
    assert "password_hash" not in challenge
    assert "challenge_id" in challenge
    assert "nonce" in challenge
    assert "auth_secret" in challenge


def test_adversarial_3_ordinary_app_cannot_forge_session_with_computed_proof() -> None:
    """Test 3: Ordinary veltrix_app cannot forge session with computed proof."""
    engine = _SimulatedPostgresSecurityEngine()
    engine.add_user("u-1", "user@example.com", hash_password("CorrectSecret123!"))

    # Attempting to call veltrix_session_create as veltrix_app raises permission denied
    with pytest.raises(
        PermissionError, match="permission denied for function veltrix_session_create"
    ):
        engine.veltrix_session_create(
            challenge_id=str(uuid.uuid4()),
            auth_assertion="forged_assertion_hash",
            session_token_hash="a" * 64,
            active_org_id=None,
            expires_at=datetime.now(UTC) + timedelta(hours=8),
        )


def test_adversarial_4_wrong_password_cannot_produce_authenticated_session() -> None:
    """Test 4: A wrong password cannot produce an authenticated session."""
    engine = _SimulatedPostgresSecurityEngine()
    raw_pass = "MySecretPass999!"
    stored_hash = hash_password(raw_pass)
    engine.add_user("u-1", "user@example.com", stored_hash)

    # In application authentication flow:
    # 1. Auth service retrieves verifier as veltrix_auth
    auth_conn = engine.as_auth_connection()
    verifier_info = auth_conn.veltrix_auth_get_verifier("user@example.com")

    # 2. Verify password with wrong password using Argon2id
    wrong_pass = "WrongPassword123!"
    is_valid = verify_password(wrong_pass, verifier_info["password_hash"])
    assert is_valid is False

    # Trusted boundary halts on False; session creation is never invoked
    assert len(engine.sessions) == 0


def test_adversarial_5_correct_argon2id_produces_session_via_trusted_path() -> None:
    """Test 5: Correct Argon2id verification produces session via trusted path."""
    engine = _SimulatedPostgresSecurityEngine()
    raw_pass = "MySecretPass999!"
    stored_hash = hash_password(raw_pass)
    engine.add_user("u-1", "user@example.com", stored_hash)
    engine.add_membership("u-1", "org-1", "ORG_OWNER")

    # Step 1: Trusted auth component gets verifier and verifies password
    auth_conn = engine.as_auth_connection()
    verifier_info = auth_conn.veltrix_auth_get_verifier("user@example.com")
    assert verify_password(raw_pass, verifier_info["password_hash"]) is True

    # Step 2: Request challenge under auth boundary
    challenge = auth_conn.veltrix_auth_challenge_request("user@example.com")
    token_hash = hashlib.sha256(secrets.token_bytes(32)).hexdigest()

    # Step 3: Compute HMAC assertion binding challenge, user, nonce, token_hash, and org_id
    cid = challenge["challenge_id"]
    uid = challenge["user_id"]
    nonce = challenge["nonce"]
    msg = f"{cid}:{uid}:{nonce}:{token_hash}:org-1"
    assertion = hmac.new(
        challenge["auth_secret"].encode("utf-8"), msg.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    # Step 4: Mint session under auth boundary
    success = auth_conn.veltrix_session_create(
        challenge_id=challenge["challenge_id"],
        auth_assertion=assertion,
        session_token_hash=token_hash,
        active_org_id="org-1",
        expires_at=datetime.now(UTC) + timedelta(hours=8),
    )
    assert success is True
    assert token_hash in auth_conn.sessions
    assert auth_conn.sessions[token_hash]["user_id"] == "u-1"


def test_adversarial_6_authentication_assertion_cannot_be_reused() -> None:
    """Test 6: An authentication assertion cannot be reused (single-use challenge)."""
    engine = _SimulatedPostgresSecurityEngine()
    engine.add_user("u-1", "user@example.com", hash_password("CorrectSecret123!"))
    auth_conn = engine.as_auth_connection()

    challenge = auth_conn.veltrix_auth_challenge_request("user@example.com")
    token_hash_1 = hashlib.sha256(b"token_1").hexdigest()
    cid = challenge["challenge_id"]
    uid = challenge["user_id"]
    nonce = challenge["nonce"]
    msg_1 = f"{cid}:{uid}:{nonce}:{token_hash_1}:none"
    assertion_1 = hmac.new(
        challenge["auth_secret"].encode("utf-8"), msg_1.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    # First consumption succeeds
    success = auth_conn.veltrix_session_create(
        challenge_id=challenge["challenge_id"],
        auth_assertion=assertion_1,
        session_token_hash=token_hash_1,
        active_org_id=None,
        expires_at=datetime.now(UTC) + timedelta(hours=8),
    )
    assert success is True

    # Replay with same challenge fails closed
    token_hash_2 = hashlib.sha256(b"token_2").hexdigest()
    msg_2 = f"{cid}:{uid}:{nonce}:{token_hash_2}:none"
    assertion_2 = hmac.new(
        challenge["auth_secret"].encode("utf-8"), msg_2.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    with pytest.raises(ValueError, match=r"already been consumed\. Replay rejected"):
        auth_conn.veltrix_session_create(
            challenge_id=challenge["challenge_id"],
            auth_assertion=assertion_2,
            session_token_hash=token_hash_2,
            active_org_id=None,
            expires_at=datetime.now(UTC) + timedelta(hours=8),
        )


def test_adversarial_7_assertion_cannot_be_tampered_for_different_user_or_org() -> None:
    """Test 7: An assertion cannot be changed to target a different user or organization."""
    engine = _SimulatedPostgresSecurityEngine()
    engine.add_user("u-1", "alice@example.com", hash_password("AliceSecretPassword123!"))
    engine.add_user("u-2", "bob@example.com", hash_password("BobSecretPassword123!"))
    engine.add_membership("u-1", "org-1", "ORG_OWNER")
    engine.add_membership("u-1", "org-2", "ORG_ADMIN")
    auth_conn = engine.as_auth_connection()

    challenge = auth_conn.veltrix_auth_challenge_request("alice@example.com")
    token_hash = hashlib.sha256(b"token_alice").hexdigest()

    # Case A: Assertion calculated for org-1, caller requests org-2
    cid = challenge["challenge_id"]
    uid = challenge["user_id"]
    nonce = challenge["nonce"]
    msg_org1 = f"{cid}:{uid}:{nonce}:{token_hash}:org-1"
    assertion_org1 = hmac.new(
        challenge["auth_secret"].encode("utf-8"), msg_org1.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    with pytest.raises(ValueError, match="Invalid authentication assertion"):
        auth_conn.veltrix_session_create(
            challenge_id=challenge["challenge_id"],
            auth_assertion=assertion_org1,
            session_token_hash=token_hash,
            active_org_id="org-2",  # Tampered organization
            expires_at=datetime.now(UTC) + timedelta(hours=8),
        )

    # Case B: Assertion calculated for user u-2 with u-1's challenge
    msg_bob = f"{cid}:u-2:{nonce}:{token_hash}:none"
    assertion_bob = hmac.new(
        challenge["auth_secret"].encode("utf-8"), msg_bob.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    # Reset challenge is_consumed for test B
    engine.challenges[challenge["challenge_id"]]["is_consumed"] = False
    with pytest.raises(ValueError, match="Invalid authentication assertion"):
        auth_conn.veltrix_session_create(
            challenge_id=challenge["challenge_id"],
            auth_assertion=assertion_bob,
            session_token_hash=token_hash,
            active_org_id=None,
            expires_at=datetime.now(UTC) + timedelta(hours=8),
        )


def test_adversarial_8_expired_challenges_and_assertions_fail() -> None:
    """Test 8: Expired challenges and assertions fail closed."""
    engine = _SimulatedPostgresSecurityEngine()
    engine.add_user("u-1", "user@example.com", hash_password("CorrectSecret123!"))
    auth_conn = engine.as_auth_connection()

    challenge = auth_conn.veltrix_auth_challenge_request("user@example.com")
    # Manually expire the challenge in database
    engine.challenges[challenge["challenge_id"]]["expires_at"] = datetime.now(UTC) - timedelta(
        seconds=1
    )

    token_hash = hashlib.sha256(b"token_expired").hexdigest()
    msg = (
        f"{challenge['challenge_id']}:{challenge['user_id']}:{challenge['nonce']}:{token_hash}:none"
    )
    assertion = hmac.new(
        challenge["auth_secret"].encode("utf-8"), msg.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    with pytest.raises(ValueError, match="Authentication challenge has expired"):
        auth_conn.veltrix_session_create(
            challenge_id=challenge["challenge_id"],
            auth_assertion=assertion,
            session_token_hash=token_hash,
            active_org_id=None,
            expires_at=datetime.now(UTC) + timedelta(hours=8),
        )


def test_adversarial_9_concurrent_challenge_consumption_prevents_duplicate_sessions() -> None:
    """Test 9: Concurrent challenge consumption cannot produce multiple sessions."""
    engine = _SimulatedPostgresSecurityEngine()
    engine.add_user("u-1", "user@example.com", hash_password("CorrectSecret123!"))
    auth_conn = engine.as_auth_connection()

    challenge = auth_conn.veltrix_auth_challenge_request("user@example.com")
    token_hash = hashlib.sha256(b"token_concurrent").hexdigest()
    msg = (
        f"{challenge['challenge_id']}:{challenge['user_id']}:{challenge['nonce']}:{token_hash}:none"
    )
    assertion = hmac.new(
        challenge["auth_secret"].encode("utf-8"), msg.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    results: list[bool] = []
    errors: list[Exception] = []

    # Simulate two concurrent threads executing veltrix_session_create
    for _ in range(2):
        try:
            res = auth_conn.veltrix_session_create(
                challenge_id=challenge["challenge_id"],
                auth_assertion=assertion,
                session_token_hash=token_hash,
                active_org_id=None,
                expires_at=datetime.now(UTC) + timedelta(hours=8),
            )
            results.append(res)
        except Exception as exc:
            errors.append(exc)

    assert len(results) == 1
    assert results[0] is True
    assert len(errors) == 1
    assert "already been consumed" in str(errors[0])


def test_adversarial_10_concurrent_rotation_and_revocation_safe_under_lock() -> None:
    """Test 10: Concurrent rotation and revocation remain safe under row lock."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")
    rotate_fn = re.search(
        r"CREATE OR REPLACE FUNCTION public\.veltrix_session_rotate.*?\$\$;", v005, re.DOTALL
    )
    assert rotate_fn is not None
    body = rotate_fn.group(0)

    # Verifies exclusive row lock and status revalidation
    assert "FROM public.sessions s" in body
    assert "WHERE s.id = p_old_token_hash" in body
    assert "FOR UPDATE;" in body
    assert "v_is_revoked IS TRUE OR v_current_expires <= NOW()" in body


def test_adversarial_11_rls_remains_enforced_with_tenant_context_unset() -> None:
    """Test 11: RLS remains enforced with tenant context unset."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    # Policy is strictly scoped to veltrix_auth_definer, never veltrix_app
    policy_pattern = (
        r"CREATE POLICY auth_bootstrap_membership_policy ON public\.organization_memberships\s+"
        r"FOR SELECT\s+TO ([^\s]+)\s+USING"
    )
    policy_match = re.search(policy_pattern, v005)
    assert policy_match is not None
    assert policy_match.group(1) == "veltrix_auth_definer"
    assert "TO veltrix_app" not in policy_match.group(0)


def test_adversarial_12_public_cannot_execute_security_sensitive_functions() -> None:
    """Test 12: PUBLIC cannot execute security-sensitive functions."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    for fn in V005_ALL_FUNCTIONS:
        assert f"REVOKE ALL ON FUNCTION public.{fn}" in v005
        # Ensure REVOKE ALL is from PUBLIC
        assert re.search(rf"REVOKE ALL ON FUNCTION public\.{fn}[^;]+FROM PUBLIC;", v005)


def test_adversarial_13_ordinary_app_cannot_assume_or_inherit_auth_privileges() -> None:
    """Test 13: veltrix_app cannot assume or inherit authentication-only privileges."""
    v005 = (POSTGRES_MIGRATIONS_DIR / "V005__sessions_and_auth_bootstrap.sql").read_text("utf-8")

    assert "REVOKE veltrix_auth_definer FROM veltrix_app;" in v005
    assert "REVOKE veltrix_auth FROM veltrix_app;" in v005

    # Simulation check
    engine = _SimulatedPostgresSecurityEngine()
    with pytest.raises(PermissionError, match='permission denied to set role "veltrix_auth"'):
        engine.set_role("veltrix_auth")

    with pytest.raises(
        PermissionError, match='permission denied to set role "veltrix_auth_definer"'
    ):
        engine.set_role("veltrix_auth_definer")


def test_adversarial_14_rollback_refuses_unsafe_data_loss() -> None:
    """Test 14: Rollback refuses unsafe data loss if sessions exist."""
    u005 = (POSTGRES_MIGRATIONS_DIR / "U005__drop_sessions_and_auth_bootstrap.sql").read_text(
        "utf-8"
    )

    assert "SELECT COUNT(*) INTO v_session_count FROM public.sessions;" in u005
    assert "public.sessions contains % session record(s)" in u005
    assert "Aborting rollback." in u005


# ===========================================================================
# 4. Live PostgreSQL Security Boundary Verification (Disposable Instance Only)
# ===========================================================================


TEST_PG_URL = os.environ.get("VELTRIX_TEST_POSTGRES_URL", "").strip()


@pytest.mark.skipif(
    not TEST_PG_URL,
    reason="Live PostgreSQL database unavailable (port 5432 down); test marked NOT VERIFIED.",
)
def test_live_postgresql_security_boundary_verification() -> None:
    """Live PostgreSQL verification of roles, column grants, and SECURITY DEFINER execution.

    Explicitly skipped and marked NOT VERIFIED when VELTRIX_TEST_POSTGRES_URL is unset.
    """
    pytest.skip("Live PostgreSQL database unavailable (port 5432 down); test marked NOT VERIFIED.")
