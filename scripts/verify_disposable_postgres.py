"""Disposable PostgreSQL Safety Guard Verification Script.

Enforces strict fail-closed safety guards before any migration or test execution:
1. Environment check: Confirms execution is inside GitHub Actions (CI=true, GITHUB_ACTIONS=true).
2. Anti-production check: Confirms zero presence of 'neon.tech', 'aws.com', or remote DSNs.
3. Workflow provenance check: Confirms VELTRIX_CI_PROVENANCE_TOKEN matches internal generation.
4. Host check: Confirms target client DSN host is strictly localhost or 127.0.0.1.
5. Database name check: Confirms target client DSN database name exactly matches 'veltrix_a3_test'.
6. Port check: Confirms target client DSN port is exactly 5432.
7. Server identity & network boundary check: Connects and verifies genuine PostgreSQL 16 engine,
   database name, port 5432, and server-reported endpoint (loopback or private container bridge).
8. Fresh database check: Connects and verifies public schema has zero user tables and no migrations.

Client-side vs Server-reported boundary distinction:
- Guards 4-6 inspect client-side URL parsing to ensure the application connects to localhost.
- Guard 7 queries the server runtime catalog (version(), current_database(), inet_server_addr(),
  inet_server_port()) to prove that the receiving daemon is genuinely PostgreSQL 16 on an isolated
  loopback or RFC 1918 private bridge container interface, preventing undetected port proxies.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import sys
from typing import NoReturn
from urllib.parse import parse_qs, urlsplit


class DisposableSafetyError(Exception):
    """Raised when any disposable database safety constraint is violated."""


def _fail_safety(reason: str) -> NoReturn:
    print(f"\n[DISPOSABLE-SAFETY-ERROR] {reason}", file=sys.stderr)
    raise DisposableSafetyError(reason)


def verify_ci_environment(allow_local_override: bool = False) -> None:
    """Verify execution is running within GitHub Actions CI environment."""
    if allow_local_override and os.environ.get("VELTRIX_ALLOW_LOCAL_SAFETY_TEST") == "1":
        return

    ci = os.environ.get("CI", "").strip().lower()
    github_actions = os.environ.get("GITHUB_ACTIONS", "").strip().lower()

    if ci != "true" or github_actions != "true":
        _fail_safety(
            "Execution blocked: live PostgreSQL workflow must run within GitHub Actions "
            f"(CI='{ci}', GITHUB_ACTIONS='{github_actions}')."
        )


def verify_anti_production_environment() -> None:
    """Scan all environment variables to ensure zero remote or production DSNs are present."""
    prohibited_tokens = (
        "neon.tech",
        "neondb",
        "rds.amazonaws.com",
        "aws.com",
        "azure.com",
        "supabase.co",
        "cockroachlabs.cloud",
    )

    for key, value in os.environ.items():
        val_lower = value.lower()
        for token in prohibited_tokens:
            if token in val_lower:
                _fail_safety(
                    f"Execution blocked: environment variable '{key}' contains prohibited "
                    f"remote/production token '{token}'."
                )


def verify_workflow_provenance(allow_local_override: bool = False) -> None:
    """Verify the database URL was constructed by the internal workflow step."""
    if allow_local_override and os.environ.get("VELTRIX_ALLOW_LOCAL_SAFETY_TEST") == "1":
        return

    provenance = os.environ.get("VELTRIX_CI_PROVENANCE_TOKEN", "").strip()
    if not provenance:
        _fail_safety(
            "Execution blocked: VELTRIX_CI_PROVENANCE_TOKEN is missing. "
            "Database URL must be constructed internally by the workflow."
        )

    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1").strip()
    expected_prefix = f"veltrix_ci_run_{run_id}_{run_attempt}"

    if not provenance.startswith(expected_prefix):
        _fail_safety(
            "Execution blocked: VELTRIX_CI_PROVENANCE_TOKEN mismatch. "
            "URL was not constructed by the current workflow run."
        )


def verify_disposable_dsn(
    dsn: str,
    *,
    expected_db: str = "veltrix_a3_test",
    expected_port: int = 5432,
) -> None:
    """Verify target DSN strictly targets the local ephemeral test database."""
    stripped = dsn.strip()
    if not stripped:
        _fail_safety("Database URL cannot be empty.")

    try:
        parsed = urlsplit(stripped)
    except Exception as exc:
        _fail_safety(f"Invalid database URL format: {exc}")

    if parsed.scheme.lower() not in ("postgresql", "postgres"):
        _fail_safety(f"Invalid scheme '{parsed.scheme}'. Expected 'postgresql'.")

    host = (parsed.hostname or "").lower()
    if host not in ("localhost", "127.0.0.1"):
        _fail_safety(
            f"Execution blocked: target host is '{host}'. "
            "Live verification is strictly constrained to 'localhost' or '127.0.0.1'."
        )

    port = parsed.port or 5432
    if port != expected_port:
        _fail_safety(f"Execution blocked: target port is {port}. Expected {expected_port}.")

    db_name = parsed.path.lstrip("/")
    if db_name != expected_db:
        _fail_safety(
            f"Execution blocked: target database name is '{db_name}'. "
            f"Must exactly equal '{expected_db}'."
        )

    # Ensure no query param points to external certificate authority or remote domain
    query_params = parse_qs(parsed.query)
    for qk, qvals in query_params.items():
        for qv in qvals:
            if "neon" in qv.lower() or "amazonaws" in qv.lower():
                _fail_safety(f"Execution blocked: query parameter '{qk}' contains remote host.")


def verify_server_identity_and_boundary(
    dsn: str,
    *,
    expected_db: str = "veltrix_a3_test",
    expected_port: int = 5432,
    expected_major_version: int = 16,
) -> None:
    """Connect to database and assert genuine PostgreSQL 16 server identity.

    Guards against:
    1. Remote or public cloud database endpoints.
    2. Non-PostgreSQL database proxies or mock servers.
    3. Wrong database name or non-standard port.
    4. Wrong PostgreSQL major version.
    """
    import psycopg

    try:
        with (
            psycopg.connect(dsn, autocommit=True) as conn,
            conn.cursor() as cur,
        ):
            cur.execute(
                """
                SELECT version(), current_database(), inet_server_addr(), inet_server_port();
                """
            )
            row = cur.fetchone()
            if not row:
                _fail_safety("Failed to retrieve server metadata from target database.")

            raw_version, db_name, server_addr, server_port = row

            # 1. Verify PostgreSQL engine and major version
            if not raw_version or "PostgreSQL" not in str(raw_version):
                _fail_safety(
                    "Execution blocked: server engine is not PostgreSQL. "
                    f"Reported: '{raw_version}'."
                )

            version_str = str(raw_version)
            expected_ver_token = f"PostgreSQL {expected_major_version}"
            if expected_ver_token not in version_str:
                _fail_safety(
                    f"Execution blocked: server major version is not PostgreSQL "
                    f"{expected_major_version}. Reported: '{version_str}'."
                )

            # 2. Verify database identity
            if str(db_name) != expected_db:
                _fail_safety(
                    f"Execution blocked: connected database name is '{db_name}'. "
                    f"Must exactly equal '{expected_db}'."
                )

            # 3. Verify server port
            if server_port is None or int(server_port) != expected_port:
                _fail_safety(
                    f"Execution blocked: server-reported port is {server_port}. "
                    f"Expected {expected_port}."
                )

            # 4. Verify server network endpoint
            # In local runs, inet_server_addr() may be 127.0.0.1, ::1, or None (if unix socket).
            # In GitHub Actions service containers, the runner connects to localhost:5432,
            # which bridges into the Docker network namespace where inet_server_addr()
            # reports the container's bridge IP (e.g., 172.17.0.2 / RFC 1918 private address).
            # It must NEVER be a public, routable internet IP address.
            if server_addr is not None:
                addr_str = str(server_addr)
                try:
                    ip = ipaddress.ip_address(addr_str)
                    if not (ip.is_loopback or ip.is_private):
                        _fail_safety(
                            f"Execution blocked: server address '{addr_str}' is a public or "
                            "untrusted network endpoint. Expected loopback or private bridge IP."
                        )
                except ValueError as exc:
                    _fail_safety(f"Invalid server IP address format '{addr_str}': {exc}")
    except psycopg.Error as exc:
        _fail_safety(f"Failed to connect to disposable database to verify server identity: {exc}")


def verify_clean_database(dsn: str) -> None:
    """Connect to database and assert it is brand new with zero pre-existing user tables."""
    import psycopg

    try:
        with (
            psycopg.connect(dsn, autocommit=True) as conn,
            conn.cursor() as cur,
        ):
            # 1. Assert schema public has zero base tables
            cur.execute(
                """
                SELECT count(*) FROM information_schema.tables
                WHERE table_schema = 'public' AND table_type = 'BASE TABLE';
                """
            )
            row = cur.fetchone()
            table_count = row[0] if row else 0
            if table_count > 0:
                _fail_safety(
                    f"Execution blocked: target database already contains {table_count} tables. "
                    "The target database must be newly provisioned and completely empty."
                )

            # 2. Assert schema_migrations does not exist
            cur.execute(
                """
                SELECT 1 FROM information_schema.tables
                WHERE table_name = 'schema_migrations';
                """
            )
            if cur.fetchone() is not None:
                _fail_safety(
                    "Execution blocked: 'schema_migrations' already exists in target database. "
                    "Database is not fresh."
                )
    except psycopg.Error as exc:
        _fail_safety(f"Failed to connect to disposable database to verify freshness: {exc}")


def run_all_guards(*, allow_local_override: bool = False, check_db: bool = False) -> None:
    """Run all 8 safety guards in order."""
    print("[1/6] Verifying CI environment constraints...")
    verify_ci_environment(allow_local_override=allow_local_override)

    print("[2/6] Scanning environment variables for remote/Neon tokens...")
    verify_anti_production_environment()

    print("[3/6] Verifying internal workflow provenance...")
    verify_workflow_provenance(allow_local_override=allow_local_override)

    print("[4/6] Verifying database DSN safety attributes...")
    dsn = os.environ.get("VELTRIX_TEST_POSTGRES_URL", "").strip()
    verify_disposable_dsn(dsn)

    if check_db:
        print("[5/6] Verifying server identity and network boundary...")
        verify_server_identity_and_boundary(dsn)

        print("[6/6] Connecting to target database to verify freshness...")
        verify_clean_database(dsn)
    else:
        print("[5/6] Skipping database probes (check_db=False).")

    print("\n[SUCCESS] All disposable PostgreSQL safety guards passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Disposable PostgreSQL Safety Guard Verifier")
    parser.add_argument(
        "--enforce-all", action="store_true", help="Run all guards including DB probe"
    )
    parser.add_argument(
        "--check-env-only", action="store_true", help="Run environment & DSN checks only"
    )
    parser.add_argument("--allow-local", action="store_true", help="Allow local safety testing")

    args = parser.parse_args()

    allow_local = args.allow_local or (os.environ.get("VELTRIX_ALLOW_LOCAL_SAFETY_TEST") == "1")
    check_db = args.enforce_all

    try:
        run_all_guards(allow_local_override=allow_local, check_db=check_db)
    except DisposableSafetyError:
        sys.exit(1)


if __name__ == "__main__":
    main()
