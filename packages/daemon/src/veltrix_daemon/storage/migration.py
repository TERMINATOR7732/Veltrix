"""SQLite Schema Migration Runner for Veltrix Control Plane.

Applies idempotent, versioned SQL migration scripts in strict dependency order
within atomic SQLite transactions.
"""

import logging
import re
import sqlite3
from pathlib import Path

from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.storage.migration")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def get_migration_files() -> list[tuple[int, str, Path]]:
    """Discover and return all SQL migration files sorted by version."""
    if not MIGRATIONS_DIR.exists():
        logger.warning("Migrations directory not found at %s", MIGRATIONS_DIR)
        return []

    migration_pattern = re.compile(r"^(\d+)_(.+)\.sql$")
    files: list[tuple[int, str, Path]] = []

    for file_path in MIGRATIONS_DIR.glob("*.sql"):
        match = migration_pattern.match(file_path.name)
        if match:
            version = int(match.group(1))
            name = match.group(2)
            files.append((version, name, file_path))

    return sorted(files, key=lambda x: x[0])


class MigrationError(Exception):
    """Raised when a schema migration fails to apply."""


def split_sql_statements(sql: str) -> list[str]:
    """Split SQL script into discrete executable statements, ignoring comments and blanks."""
    statements: list[str] = []
    current: list[str] = []

    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        current.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(current))
            current = []

    if current:
        remaining = "\n".join(current).strip()
        if remaining:
            statements.append(remaining)

    return statements


def ensure_migration_table(conn: sqlite3.Connection) -> None:
    """Ensure the schema_migrations tracking table exists."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )


def get_applied_versions(conn: sqlite3.Connection) -> set[int]:
    """Retrieve set of already applied migration versions."""
    ensure_migration_table(conn)
    cursor = conn.execute("SELECT version FROM schema_migrations;")
    return {row[0] for row in cursor.fetchall()}


def run_migrations(db: DatabaseManager) -> list[int]:
    """Execute all pending SQL migrations in numerical order within atomic transactions.

    Returns list of applied migration versions. Fails closed and rolls back on error.
    """
    migrations = get_migration_files()
    applied_versions: list[int] = []

    for version, name, file_path in migrations:
        sql_content = file_path.read_text(encoding="utf-8")
        statements = split_sql_statements(sql_content)

        # Atomic migration execution per file with serializing transaction
        with db.transaction() as conn:
            existing = get_applied_versions(conn)
            if version in existing:
                continue

            logger.info("Applying migration %03d: %s from %s", version, name, file_path.name)
            try:
                for stmt in statements:
                    conn.execute(stmt)

                conn.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (?, ?);",
                    (version, name),
                )
                applied_versions.append(version)
                logger.info("Successfully applied migration %03d: %s", version, name)
            except Exception as exc:
                logger.error("Failed to apply migration %03d: %s: %s", version, name, exc)
                raise MigrationError(f"Migration {version:03d} failed: {exc}") from exc

    return applied_versions
