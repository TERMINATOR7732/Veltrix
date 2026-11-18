"""Repositories for Identity, Organization, Membership, Session and Secrets.

All database queries use parameterized SQL to prevent SQL injection and ensure
strict organization boundary enforcement.
"""

import json
import logging
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any

from veltrix_daemon.security.crypto import EncryptedEnvelope
from veltrix_daemon.security.models import (
    Organization,
    OrganizationMembership,
    Role,
    Session,
    User,
)
from veltrix_daemon.security.postgres_repositories import (
    PgAuditRepository,
    PgMembershipRepository,
    PgOrganizationRepository,
    PgSessionRepository,
    PgUserRepository,
)
from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.security.repositories")


def now_utc_iso() -> str:
    """Return current UTC timestamp in ISO 8601 format."""
    return datetime.now(UTC).isoformat()


class UserRepository:
    """Data access for user identity and credentials."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def create(
        self,
        email: str,
        password_hash: str,
        full_name: str,
        is_platform_admin: bool = False,
        is_active: bool = True,
        user_id: str | None = None,
    ) -> User:
        user_id = user_id or str(uuid.uuid4())
        normalized_email = email.strip().lower()
        now = now_utc_iso()

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO users (
                    id, email, password_hash, full_name,
                    is_platform_admin, is_active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    user_id,
                    normalized_email,
                    password_hash,
                    full_name,
                    int(is_platform_admin),
                    int(is_active),
                    now,
                    now,
                ),
            )

        return User(
            id=user_id,
            email=normalized_email,
            password_hash=password_hash,
            full_name=full_name,
            is_platform_admin=is_platform_admin,
            is_active=is_active,
            created_at=now,
            updated_at=now,
        )

    def get_by_id(self, user_id: str) -> User | None:
        row = self.db.execute_one("SELECT * FROM users WHERE id = ?;", (user_id,))
        if row:
            return User(
                id=row["id"],
                email=row["email"],
                password_hash=row["password_hash"],
                full_name=row["full_name"],
                is_platform_admin=bool(row["is_platform_admin"]),
                is_active=bool(row["is_active"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        return None

    def get_by_email(self, email: str) -> User | None:
        normalized_email = email.strip().lower()
        row = self.db.execute_one("SELECT * FROM users WHERE email = ?;", (normalized_email,))
        if row:
            return User(
                id=row["id"],
                email=row["email"],
                password_hash=row["password_hash"],
                full_name=row["full_name"],
                is_platform_admin=bool(row["is_platform_admin"]),
                is_active=bool(row["is_active"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        return None

    def update_password(self, user_id: str, new_password_hash: str) -> None:
        now = now_utc_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?;",
                (new_password_hash, now, user_id),
            )

    def update_password_hash(self, user_id: str, new_password_hash: str) -> None:
        """Alias for update_password."""
        self.update_password(user_id, new_password_hash)

    def set_active(self, user_id: str, is_active: bool) -> None:
        now = now_utc_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?;",
                (int(is_active), now, user_id),
            )


class OrganizationRepository:
    """Data access for organizational tenants."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def create(
        self,
        name: str,
        slug: str,
        default_currency: str = "USD",
        status: str = "ACTIVE",
        org_id: str | None = None,
        conn: Any = None,
    ) -> Organization:
        org_id = org_id or str(uuid.uuid4())
        normalized_slug = slug.strip().lower()
        now = now_utc_iso()

        query = """
            INSERT INTO organizations (
                id, name, slug, default_currency, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
        """
        params = (org_id, name, normalized_slug, default_currency, status, now, now)

        if conn is not None:
            conn.execute(query, params)
        else:
            with self.db.transaction() as c:
                c.execute(query, params)

        return Organization(
            id=org_id,
            name=name,
            slug=normalized_slug,
            default_currency=default_currency,
            status=status,
            created_at=now,
            updated_at=now,
        )

    def get_by_id(self, org_id: str) -> Organization | None:
        row = self.db.execute_one("SELECT * FROM organizations WHERE id = ?;", (org_id,))
        if row:
            return Organization(
                id=row["id"],
                name=row["name"],
                slug=row["slug"],
                default_currency=row["default_currency"],
                status=row["status"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        return None

    def get_by_slug(self, slug: str) -> Organization | None:
        row = self.db.execute_one(
            "SELECT * FROM organizations WHERE slug = ?;", (slug.strip().lower(),)
        )
        if row:
            return Organization(
                id=row["id"],
                name=row["name"],
                slug=row["slug"],
                default_currency=row["default_currency"],
                status=row["status"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        return None

    def list_for_user(
        self,
        user_id: str,
        *,
        session_token_hash: str | None = None,
    ) -> list[Organization]:
        query = """
            SELECT o.* FROM organizations o
            JOIN organization_memberships m ON o.id = m.organization_id
            WHERE m.user_id = ? AND o.status = 'ACTIVE'
            ORDER BY o.name ASC;
        """
        rows = self.db.execute_query(query, (user_id,))
        return [
            Organization(
                id=r["id"],
                name=r["name"],
                slug=r["slug"],
                default_currency=r["default_currency"],
                status=r["status"],
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            for r in rows
        ]


class MembershipRepository:
    """Data access for organization memberships and roles."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def add_member(
        self,
        user_id: str,
        organization_id: str,
        role: Role,
        membership_id: str | None = None,
        conn: Any = None,
    ) -> OrganizationMembership:
        membership_id = membership_id or str(uuid.uuid4())
        now = now_utc_iso()

        query = """
            INSERT INTO organization_memberships (
                id, user_id, organization_id, role, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?);
        """
        params = (membership_id, user_id, organization_id, role.value, now, now)

        if conn is not None:
            conn.execute(query, params)
        else:
            with self.db.transaction() as c:
                c.execute(query, params)

        return OrganizationMembership(
            id=membership_id,
            user_id=user_id,
            organization_id=organization_id,
            role=role,
            created_at=now,
            updated_at=now,
        )

    def get_membership(
        self,
        user_id: str,
        organization_id: str,
        *,
        session_token_hash: str | None = None,
    ) -> OrganizationMembership | None:
        query = "SELECT * FROM organization_memberships WHERE user_id = ? AND organization_id = ?;"
        row = self.db.execute_one(query, (user_id, organization_id))
        if row:
            return OrganizationMembership(
                id=row["id"],
                user_id=row["user_id"],
                organization_id=row["organization_id"],
                role=Role(row["role"]),
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        return None

    def list_members(self, organization_id: str) -> list[tuple[OrganizationMembership, User]]:
        query = """
            SELECT m.*, u.email, u.full_name, u.is_platform_admin, u.is_active,
                   u.created_at as u_created_at, u.updated_at as u_updated_at
            FROM organization_memberships m
            JOIN users u ON m.user_id = u.id
            WHERE m.organization_id = ?
            ORDER BY u.full_name ASC;
        """
        rows = self.db.execute_query(query, (organization_id,))
        results: list[tuple[OrganizationMembership, User]] = []
        for r in rows:
            membership = OrganizationMembership(
                id=r["id"],
                user_id=r["user_id"],
                organization_id=r["organization_id"],
                role=Role(r["role"]),
                created_at=r["created_at"],
                updated_at=r["updated_at"],
            )
            user = User(
                id=r["user_id"],
                email=r["email"],
                password_hash="",  # Redacted
                full_name=r["full_name"],
                is_platform_admin=bool(r["is_platform_admin"]),
                is_active=bool(r["is_active"]),
                created_at=r["u_created_at"],
                updated_at=r["u_updated_at"],
            )
            results.append((membership, user))
        return results

    def update_role(self, user_id: str, organization_id: str, new_role: Role) -> None:
        now = now_utc_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE organization_memberships
                SET role = ?, updated_at = ?
                WHERE user_id = ? AND organization_id = ?;
                """,
                (new_role.value, now, user_id, organization_id),
            )

    def remove_member(self, user_id: str, organization_id: str) -> bool:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM organization_memberships WHERE user_id = ? AND organization_id = ?;",
                (user_id, organization_id),
            )
            return cursor.rowcount > 0


class SessionRepository:
    """Data access for server-managed session tokens."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def create_session(
        self,
        token_hash: str,
        user_id: str,
        active_org_id: str,
        expires_at: str,
        ip_address: str = "127.0.0.1",
        user_agent: str = "unknown",
    ) -> Session:
        now = now_utc_iso()
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    id, user_id, active_organization_id, created_at,
                    last_activity_at, expires_at, ip_address, user_agent, is_revoked
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0);
                """,
                (token_hash, user_id, active_org_id, now, now, expires_at, ip_address, user_agent),
            )
        return Session(
            id=token_hash,
            user_id=user_id,
            active_organization_id=active_org_id,
            created_at=now,
            last_activity_at=now,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent,
            is_revoked=False,
        )

    def get_active_session(
        self, token_hash: str, current_time_iso: str | None = None
    ) -> Session | None:
        current_time_iso = current_time_iso or now_utc_iso()
        query = """
            SELECT * FROM sessions
            WHERE id = ? AND is_revoked = 0 AND expires_at > ?;
        """
        row = self.db.execute_one(query, (token_hash, current_time_iso))
        if row:
            return Session(
                id=row["id"],
                user_id=row["user_id"],
                active_organization_id=row["active_organization_id"],
                created_at=row["created_at"],
                last_activity_at=row["last_activity_at"],
                expires_at=row["expires_at"],
                ip_address=row["ip_address"],
                user_agent=row["user_agent"],
                is_revoked=bool(row["is_revoked"]),
            )
        return None

    def touch_session(self, session_id: str, last_activity_iso: str, new_expires_iso: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET last_activity_at = ?, expires_at = ? WHERE id = ?;",
                (last_activity_iso, new_expires_iso, session_id),
            )

    def rotate_session_token(
        self, old_token_hash: str, new_token_hash: str, new_org_id: str | None = None
    ) -> None:
        now = now_utc_iso()
        with self.db.transaction() as conn:
            if new_org_id:
                conn.execute(
                    """
                    UPDATE sessions
                    SET id = ?, active_organization_id = ?, last_activity_at = ?
                    WHERE id = ?;
                    """,
                    (new_token_hash, new_org_id, now, old_token_hash),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET id = ?, last_activity_at = ? WHERE id = ?;",
                    (new_token_hash, now, old_token_hash),
                )

    def revoke_session(self, session_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE sessions SET is_revoked = 1 WHERE id = ?;", (session_id,))

    def revoke_all_user_sessions(self, user_id: str) -> int:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE sessions SET is_revoked = 1 WHERE user_id = ?;", (user_id,)
            )
            return cursor.rowcount


class SecretRepository:
    """Data access for envelope-encrypted secrets."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def store_secret(
        self,
        organization_id: str,
        secret_name: str,
        envelope: EncryptedEnvelope,
        conn: sqlite3.Connection | None = None,
    ) -> str:
        secret_id = str(uuid.uuid4())
        now = now_utc_iso()
        sql = """
            INSERT INTO encrypted_secrets (
                id, organization_id, secret_name, key_version,
                wrapped_dek_hex, nonce_hex, ciphertext_hex, tag_hex,
                aad_text, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(organization_id, secret_name) DO UPDATE SET
                key_version = excluded.key_version,
                wrapped_dek_hex = excluded.wrapped_dek_hex,
                nonce_hex = excluded.nonce_hex,
                ciphertext_hex = excluded.ciphertext_hex,
                tag_hex = excluded.tag_hex,
                aad_text = excluded.aad_text,
                updated_at = excluded.updated_at;
        """
        params = (
            secret_id,
            organization_id,
            secret_name,
            envelope.key_version,
            envelope.wrapped_dek_hex,
            envelope.nonce_hex,
            envelope.ciphertext_hex,
            envelope.tag_hex,
            envelope.aad_text,
            now,
            now,
        )
        if conn is not None:
            conn.execute(sql, params)
        else:
            with self.db.transaction() as c:
                c.execute(sql, params)
        return secret_id

    def get_secret(self, organization_id: str, secret_name: str) -> EncryptedEnvelope | None:
        query = "SELECT * FROM encrypted_secrets WHERE organization_id = ? AND secret_name = ?;"
        row = self.db.execute_one(query, (organization_id, secret_name))
        if row:
            return EncryptedEnvelope(
                key_version=row["key_version"],
                wrapped_dek_hex=row["wrapped_dek_hex"],
                nonce_hex=row["nonce_hex"],
                ciphertext_hex=row["ciphertext_hex"],
                tag_hex=row["tag_hex"],
                aad_text=row["aad_text"],
            )
        return None

    def list_secret_names(self, organization_id: str) -> list[str]:
        query = (
            "SELECT secret_name FROM encrypted_secrets "
            "WHERE organization_id = ? ORDER BY secret_name ASC;"
        )
        rows = self.db.execute_query(query, (organization_id,))
        return [r["secret_name"] for r in rows]

    def list_secrets_for_organization(
        self, organization_id: str
    ) -> list[tuple[str, EncryptedEnvelope]]:
        """Return all secret names and envelopes for an organization."""
        query = (
            "SELECT secret_name, key_version, wrapped_dek_hex, "
            "nonce_hex, ciphertext_hex, tag_hex, aad_text "
            "FROM encrypted_secrets WHERE organization_id = ? ORDER BY secret_name ASC;"
        )
        rows = self.db.execute_query(query, (organization_id,))
        return [
            (
                row["secret_name"],
                EncryptedEnvelope(
                    key_version=row["key_version"],
                    wrapped_dek_hex=row["wrapped_dek_hex"],
                    nonce_hex=row["nonce_hex"],
                    ciphertext_hex=row["ciphertext_hex"],
                    tag_hex=row["tag_hex"],
                    aad_text=row["aad_text"],
                ),
            )
            for row in rows
        ]

    def delete_secret(self, organization_id: str, secret_name: str) -> bool:
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM encrypted_secrets WHERE organization_id = ? AND secret_name = ?;",
                (organization_id, secret_name),
            )
            return cursor.rowcount > 0


class AuditRepository:
    """Data access for append-only audit events."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def record_event(
        self,
        event_type: str,
        details: dict[str, Any],
        organization_id: str | None = None,
        user_id: str | None = None,
        ip_address: str = "127.0.0.1",
        conn: Any = None,
    ) -> str:
        event_id = str(uuid.uuid4())
        now = now_utc_iso()
        details_json = json.dumps(details, default=str)
        query = """
            INSERT INTO audit_events (
                id, organization_id, user_id, event_type, details_json, ip_address, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?);
        """
        params = (event_id, organization_id, user_id, event_type, details_json, ip_address, now)

        if conn is not None:
            conn.execute(query, params)
        else:
            with self.db.transaction() as c:
                c.execute(query, params)
        return event_id

    def list_events(
        self, organization_id: str | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        if organization_id:
            query = (
                "SELECT * FROM audit_events "
                "WHERE organization_id = ? ORDER BY created_at DESC LIMIT ?;"
            )
            rows = self.db.execute_query(query, (organization_id, limit))
        else:
            query = "SELECT * FROM audit_events ORDER BY created_at DESC LIMIT ?;"
            rows = self.db.execute_query(query, (limit,))

        return [
            {
                "id": r["id"],
                "organization_id": r["organization_id"],
                "user_id": r["user_id"],
                "event_type": r["event_type"],
                "details": json.loads(r["details_json"]),
                "ip_address": r["ip_address"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]


__all__ = [
    "AuditRepository",
    "MembershipRepository",
    "OrganizationRepository",
    "PgAuditRepository",
    "PgMembershipRepository",
    "PgOrganizationRepository",
    "PgSessionRepository",
    "PgUserRepository",
    "SecretRepository",
    "SessionRepository",
    "UserRepository",
    "now_utc_iso",
]
