"""PostgreSQL Repository Adapters for Identity, Organization, Membership, Session and Audit.

Implements the PostgreSQL persistence layer conforming to existing repository contracts:
- PgUserRepository: User identity lookups with credential redaction & auth verifier routing.
- PgOrganizationRepository: Tenant directory lookups & session-aware tenant listing.
- PgMembershipRepository: Tenant memberships with transaction-local RLS and role normalization.
- PgSessionRepository: Session lifecycle management mediated through V005 SECURITY DEFINER.
- PgAuditRepository: Append-only immutable audit ledger with transaction-local tenant context.

Security Architecture:
1. Feature Pool Isolation: Ordinary operations execute strictly via PostgresConnectionManager
   running as 'veltrix_app'.
2. Authentication Pool Isolation: Credential verification and session minting execute strictly
   via PostgresAuthConnectionManager running as 'veltrix_auth'.
3. Trust Boundary: 'veltrix_app' has zero access to user password hashes and auth functions.
4. Tenant Isolation: RLS is enforced on tenant-scoped tables via 'app.current_org_id'.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import uuid
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from veltrix_daemon.security.models import (
    Organization,
    OrganizationMembership,
    Role,
    Session,
    User,
)

logger = logging.getLogger("veltrix_daemon.security.postgres_repositories")


def now_utc_iso() -> str:
    """Return current UTC timestamp in ISO 8601 format."""
    return datetime.now(UTC).isoformat()


def _row_val(row: Any, idx: int, key: str) -> Any:
    """Safely extract a column value from a sequence, mapping, or row object."""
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
    """Normalize a database timestamp object or string to ISO 8601 format."""
    if val is None:
        return now_utc_iso()
    if isinstance(val, datetime):
        dt: datetime = val
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return str(dt.isoformat())
    return str(val)


# Deterministic mapping matching public.veltrix_auth_normalize_role in V005
ROLE_NORMALIZATION_MAP: dict[str, Role] = {
    "OWNER": Role.ORG_OWNER,
    "ADMIN": Role.ORG_ADMIN,
    "ANALYST": Role.FINOPS_ANALYST,
    "VIEWER": Role.READ_ONLY_VIEWER,
    "ORG_OWNER": Role.ORG_OWNER,
    "ORG_ADMIN": Role.ORG_ADMIN,
    "FINOPS_ANALYST": Role.FINOPS_ANALYST,
    "INFRASTRUCTURE_ANALYST": Role.INFRASTRUCTURE_ANALYST,
    "AUDITOR": Role.AUDITOR,
    "READ_ONLY_VIEWER": Role.READ_ONLY_VIEWER,
}


def normalize_membership_role(raw_role: str | Role) -> Role:
    """Normalize legacy and modern tenant membership roles, rejecting PLATFORM_ADMIN."""
    role_str = raw_role.value if isinstance(raw_role, Role) else str(raw_role).strip().upper()
    if role_str == "PLATFORM_ADMIN":
        raise ValueError(
            "PLATFORM_ADMIN is a user-level platform attribute, not a valid "
            "tenant organization membership role."
        )
    mapped = ROLE_NORMALIZATION_MAP.get(role_str)
    if mapped is None:
        raise ValueError(f"Unknown or invalid organization membership role: {role_str}")
    return mapped


class PgUserRepository:
    """PostgreSQL data access for user identity and credentials.

    Enforces the authentication trust boundary:
    - Ordinary user queries (get_by_id, get_by_email) run via ordinary provider ('veltrix_app')
      and strictly return User models with redacted/empty password_hash.
    - Password verifier lookup (get_password_verifier) runs via auth provider ('veltrix_auth')
      invoking public.veltrix_auth_get_verifier(email).
    """

    def __init__(
        self,
        db: Any,
        auth_db: Any | None = None,
    ) -> None:
        self.db = db
        self.auth_db = auth_db

    @contextmanager
    def _tx(self, conn_or_tx: Any = None) -> Generator[Any, None, None]:
        if conn_or_tx is not None:
            yield conn_or_tx
        elif hasattr(self.db, "transaction") and callable(self.db.transaction):
            with self.db.transaction() as tx:
                yield tx
        else:
            yield self.db

    @contextmanager
    def _auth_tx(self, conn_or_tx: Any = None) -> Generator[Any, None, None]:
        if conn_or_tx is not None:
            yield conn_or_tx
        elif self.auth_db is not None and hasattr(self.auth_db, "transaction"):
            with self.auth_db.transaction() as tx:
                yield tx
        elif hasattr(self.db, "transaction"):
            with self.db.transaction() as tx:
                yield tx
        else:
            yield self.auth_db or self.db

    def create(
        self,
        email: str,
        password_hash: str,
        full_name: str,
        is_platform_admin: bool = False,
        is_active: bool = True,
        user_id: str | None = None,
        conn: Any = None,
    ) -> User:
        """Create a new user record.

        Under V005 least-privilege SQL grants, 'veltrix_app' is revoked from writing
        'password_hash'. In elevated / migration contexts, password_hash can be persisted.
        In ordinary app contexts, attempting to write password_hash raises an authorization error.
        Returns User with redacted password_hash to prevent credential leakage.
        """
        user_id = user_id or str(uuid.uuid4())
        normalized_email = email.strip().lower()
        now = now_utc_iso()

        query = """
            INSERT INTO users (
                id, email, password_hash, full_name,
                is_platform_admin, is_active, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s);
        """
        params = (
            user_id,
            normalized_email,
            password_hash,
            full_name,
            bool(is_platform_admin),
            bool(is_active),
            now,
            now,
        )

        with self._tx(conn) as tx:
            tx.execute(query, params)

        return User(
            id=user_id,
            email=normalized_email,
            password_hash="",  # Redacted: never expose password verifier on User domain objects
            full_name=full_name,
            is_platform_admin=is_platform_admin,
            is_active=is_active,
            created_at=now,
            updated_at=now,
        )

    def get_by_id(self, user_id: str, conn: Any = None) -> User | None:
        """Look up user identity by UUID. Excludes password_hash from query."""
        query = """
            SELECT id, email, full_name, is_platform_admin, is_active, created_at, updated_at
            FROM users WHERE id = %s;
        """
        with self._tx(conn) as tx:
            row = tx.fetchone(query, (user_id,))
        if row:
            return User(
                id=str(_row_val(row, 0, "id")),
                email=str(_row_val(row, 1, "email")),
                password_hash="",  # Redacted
                full_name=str(_row_val(row, 2, "full_name")),
                is_platform_admin=bool(_row_val(row, 3, "is_platform_admin")),
                is_active=bool(_row_val(row, 4, "is_active")),
                created_at=_format_iso(_row_val(row, 5, "created_at")),
                updated_at=_format_iso(_row_val(row, 6, "updated_at")),
            )
        return None

    def get_by_email(self, email: str, conn: Any = None) -> User | None:
        """Look up user identity by normalized email. Excludes password_hash from query."""
        normalized_email = email.strip().lower()
        query = """
            SELECT id, email, full_name, is_platform_admin, is_active, created_at, updated_at
            FROM users WHERE email = %s;
        """
        with self._tx(conn) as tx:
            row = tx.fetchone(query, (normalized_email,))
        if row:
            return User(
                id=str(_row_val(row, 0, "id")),
                email=str(_row_val(row, 1, "email")),
                password_hash="",  # Redacted
                full_name=str(_row_val(row, 2, "full_name")),
                is_platform_admin=bool(_row_val(row, 3, "is_platform_admin")),
                is_active=bool(_row_val(row, 4, "is_active")),
                created_at=_format_iso(_row_val(row, 5, "created_at")),
                updated_at=_format_iso(_row_val(row, 6, "updated_at")),
            )
        return None

    def get_password_verifier(self, email: str, conn: Any = None) -> tuple[str, str, bool] | None:
        """Retrieve user password verifier strictly via dedicated authentication provider.

        Executes public.veltrix_auth_get_verifier(email) running under 'veltrix_auth'.
        Returns (user_id, password_hash, is_active), or None if user does not exist.
        Neutralizes timing enumeration by filtering out dummy nil UUID.
        """
        normalized_email = email.strip().lower()
        query = (
            "SELECT user_id, password_hash, is_active FROM public.veltrix_auth_get_verifier(%s);"
        )
        with self._auth_tx(conn) as tx:
            row = tx.fetchone(query, (normalized_email,))
        if not row:
            return None

        user_id = str(_row_val(row, 0, "user_id"))
        pwd_hash = str(_row_val(row, 1, "password_hash"))
        is_active = bool(_row_val(row, 2, "is_active"))

        # Nil UUID indicates unknown user (dummy hash returned by SQL for oracle mitigation)
        if user_id == "00000000-0000-0000-0000-000000000000":
            return None

        return user_id, pwd_hash, is_active

    def update_password(self, user_id: str, new_password_hash: str, conn: Any = None) -> None:
        """Update password hash for a user.

        Under V005 SQL grants, UPDATE on password_hash is revoked from 'veltrix_app'.
        Raises database privilege error if attempted under ordinary app credentials.
        """
        now = now_utc_iso()
        query = "UPDATE users SET password_hash = %s, updated_at = %s WHERE id = %s;"
        with self._tx(conn) as tx:
            tx.execute(query, (new_password_hash, now, user_id))

    def update_password_hash(self, user_id: str, new_password_hash: str, conn: Any = None) -> None:
        """Alias for update_password."""
        self.update_password(user_id, new_password_hash, conn=conn)

    def set_active(self, user_id: str, is_active: bool, conn: Any = None) -> None:
        """Update active status of a user. Granted to 'veltrix_app'."""
        now = now_utc_iso()
        query = "UPDATE users SET is_active = %s, updated_at = %s WHERE id = %s;"
        with self._tx(conn) as tx:
            tx.execute(query, (bool(is_active), now, user_id))


class PgOrganizationRepository:
    """PostgreSQL data access for organizational tenants.

    The 'organizations' table is a non-RLS catalog directory.
    Lookups by id/slug and creation run via ordinary provider ('veltrix_app').
    """

    def __init__(self, db: Any) -> None:
        self.db = db

    @contextmanager
    def _tx(self, conn_or_tx: Any = None) -> Generator[Any, None, None]:
        if conn_or_tx is not None:
            yield conn_or_tx
        elif hasattr(self.db, "transaction") and callable(self.db.transaction):
            with self.db.transaction() as tx:
                yield tx
        else:
            yield self.db

    def create(
        self,
        name: str,
        slug: str,
        default_currency: str = "USD",
        status: str = "ACTIVE",
        org_id: str | None = None,
        conn: Any = None,
    ) -> Organization:
        """Create a new organizational tenant."""
        org_id = org_id or str(uuid.uuid4())
        normalized_slug = slug.strip().lower()
        now = now_utc_iso()

        query = """
            INSERT INTO organizations (
                id, name, slug, default_currency, status, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s);
        """
        params = (org_id, name, normalized_slug, default_currency, status, now, now)
        with self._tx(conn) as tx:
            tx.execute(query, params)

        return Organization(
            id=org_id,
            name=name,
            slug=normalized_slug,
            default_currency=default_currency,
            status=status,
            created_at=now,
            updated_at=now,
        )

    def get_by_id(self, org_id: str, conn: Any = None) -> Organization | None:
        """Retrieve an organization by its UUID."""
        query = """
            SELECT id, name, slug, default_currency, status, created_at, updated_at
            FROM organizations WHERE id = %s;
        """
        with self._tx(conn) as tx:
            row = tx.fetchone(query, (org_id,))
        if row:
            return Organization(
                id=str(_row_val(row, 0, "id")),
                name=str(_row_val(row, 1, "name")),
                slug=str(_row_val(row, 2, "slug")),
                default_currency=str(_row_val(row, 3, "default_currency")),
                status=str(_row_val(row, 4, "status")),
                created_at=_format_iso(_row_val(row, 5, "created_at")),
                updated_at=_format_iso(_row_val(row, 6, "updated_at")),
            )
        return None

    def get_by_slug(self, slug: str, conn: Any = None) -> Organization | None:
        """Retrieve an organization by its slug."""
        normalized_slug = slug.strip().lower()
        query = """
            SELECT id, name, slug, default_currency, status, created_at, updated_at
            FROM organizations WHERE slug = %s;
        """
        with self._tx(conn) as tx:
            row = tx.fetchone(query, (normalized_slug,))
        if row:
            return Organization(
                id=str(_row_val(row, 0, "id")),
                name=str(_row_val(row, 1, "name")),
                slug=str(_row_val(row, 2, "slug")),
                default_currency=str(_row_val(row, 3, "default_currency")),
                status=str(_row_val(row, 4, "status")),
                created_at=_format_iso(_row_val(row, 5, "created_at")),
                updated_at=_format_iso(_row_val(row, 6, "updated_at")),
            )
        return None

    def list_for_user(
        self,
        user_id: str,
        *,
        session_token_hash: str | None = None,
        conn: Any = None,
    ) -> list[Organization]:
        """List active organizations for a user.

        When session_token_hash is provided, invokes public.veltrix_auth_list_user_organizations
        which operates under definer security to bootstrap login before an org context is selected.
        Otherwise queries organizations joined with organization_memberships (subject to RLS).
        """
        if session_token_hash:
            query = """
                SELECT org_id, org_name, org_slug, default_currency
                FROM public.veltrix_auth_list_user_organizations(%s);
            """
            with self._tx(conn) as tx:
                rows = tx.fetchall(query, (session_token_hash,))
            return [
                Organization(
                    id=str(_row_val(r, 0, "org_id")),
                    name=str(_row_val(r, 1, "org_name")),
                    slug=str(_row_val(r, 2, "org_slug")),
                    default_currency=str(_row_val(r, 3, "default_currency")),
                    status="ACTIVE",
                    created_at=now_utc_iso(),
                    updated_at=now_utc_iso(),
                )
                for r in rows
            ]

        query = """
            SELECT o.id, o.name, o.slug, o.default_currency, o.status, o.created_at, o.updated_at
            FROM organizations o
            JOIN organization_memberships m ON o.id = m.org_id
            WHERE m.user_id = %s AND o.status = 'ACTIVE'
            ORDER BY o.name ASC;
        """
        with self._tx(conn) as tx:
            rows = tx.fetchall(query, (user_id,))
        return [
            Organization(
                id=str(_row_val(r, 0, "id")),
                name=str(_row_val(r, 1, "name")),
                slug=str(_row_val(r, 2, "slug")),
                default_currency=str(_row_val(r, 3, "default_currency")),
                status=str(_row_val(r, 4, "status")),
                created_at=_format_iso(_row_val(r, 5, "created_at")),
                updated_at=_format_iso(_row_val(r, 6, "updated_at")),
            )
            for r in rows
        ]


class PgMembershipRepository:
    """PostgreSQL data access for organization memberships and roles.

    Enforces tenant row-level security (RLS) on 'organization_memberships':
    - All mutations and reads set transaction-local 'app.current_org_id'.
    - Validates roles through normalize_membership_role, rejecting PLATFORM_ADMIN.
    - Supports auth bootstrap verification via public.veltrix_auth_verify_membership.
    """

    def __init__(self, db: Any) -> None:
        self.db = db

    @contextmanager
    def _tx(self, conn_or_tx: Any = None) -> Generator[Any, None, None]:
        if conn_or_tx is not None:
            yield conn_or_tx
        elif hasattr(self.db, "transaction") and callable(self.db.transaction):
            with self.db.transaction() as tx:
                yield tx
        else:
            yield self.db

    def add_member(
        self,
        user_id: str,
        organization_id: str,
        role: Role,
        membership_id: str | None = None,
        conn: Any = None,
    ) -> OrganizationMembership:
        """Add a member to an organization.

        Enforces tenant isolation by binding transaction-local 'app.current_org_id'.
        """
        valid_role = normalize_membership_role(role)
        membership_id = membership_id or str(uuid.uuid4())
        now = now_utc_iso()

        query = """
            INSERT INTO organization_memberships (
                id, user_id, org_id, role, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s);
        """
        params = (membership_id, user_id, organization_id, valid_role.value, now, now)

        with self._tx(conn) as tx:
            tx.execute(
                "SELECT set_config('app.current_org_id', %s, true);", (str(organization_id),)
            )
            tx.execute(query, params)

        return OrganizationMembership(
            id=membership_id,
            user_id=user_id,
            organization_id=organization_id,
            role=valid_role,
            created_at=now,
            updated_at=now,
        )

    def get_membership(
        self,
        user_id: str,
        organization_id: str,
        *,
        session_token_hash: str | None = None,
        conn: Any = None,
    ) -> OrganizationMembership | None:
        """Retrieve a user's membership in an organization.

        If session_token_hash is provided, invokes public.veltrix_auth_verify_membership
        which safely bypasses RLS during bootstrap via definer permissions.
        Otherwise executes within transaction-local tenant context.
        """
        if session_token_hash:
            query = """
                SELECT membership_id, user_id, org_id, role, created_at, updated_at
                FROM public.veltrix_auth_verify_membership(%s, %s);
            """
            with self._tx(conn) as tx:
                row = tx.fetchone(query, (session_token_hash, organization_id))
            if row:
                return OrganizationMembership(
                    id=str(_row_val(row, 0, "membership_id")),
                    user_id=str(_row_val(row, 1, "user_id")),
                    organization_id=str(_row_val(row, 2, "org_id")),
                    role=normalize_membership_role(str(_row_val(row, 3, "role"))),
                    created_at=_format_iso(_row_val(row, 4, "created_at")),
                    updated_at=_format_iso(_row_val(row, 5, "updated_at")),
                )
            return None

        query = """
            SELECT id, user_id, org_id, role, created_at, updated_at
            FROM organization_memberships
            WHERE user_id = %s AND org_id = %s;
        """
        with self._tx(conn) as tx:
            tx.execute(
                "SELECT set_config('app.current_org_id', %s, true);", (str(organization_id),)
            )
            row = tx.fetchone(query, (user_id, organization_id))
        if row:
            return OrganizationMembership(
                id=str(_row_val(row, 0, "id")),
                user_id=str(_row_val(row, 1, "user_id")),
                organization_id=str(_row_val(row, 2, "org_id")),
                role=normalize_membership_role(str(_row_val(row, 3, "role"))),
                created_at=_format_iso(_row_val(row, 4, "created_at")),
                updated_at=_format_iso(_row_val(row, 5, "updated_at")),
            )
        return None

    def list_members(
        self, organization_id: str, conn: Any = None
    ) -> list[tuple[OrganizationMembership, User]]:
        """List all members and their user details for an organization."""
        query = """
            SELECT m.id, m.user_id, m.org_id, m.role, m.created_at, m.updated_at,
                   u.email, u.full_name, u.is_platform_admin, u.is_active,
                   u.created_at as u_created_at, u.updated_at as u_updated_at
            FROM organization_memberships m
            JOIN users u ON m.user_id = u.id
            WHERE m.org_id = %s
            ORDER BY u.full_name ASC;
        """
        with self._tx(conn) as tx:
            tx.execute(
                "SELECT set_config('app.current_org_id', %s, true);", (str(organization_id),)
            )
            rows = tx.fetchall(query, (organization_id,))

        results: list[tuple[OrganizationMembership, User]] = []
        for r in rows:
            membership = OrganizationMembership(
                id=str(_row_val(r, 0, "id")),
                user_id=str(_row_val(r, 1, "user_id")),
                organization_id=str(_row_val(r, 2, "org_id")),
                role=normalize_membership_role(str(_row_val(r, 3, "role"))),
                created_at=_format_iso(_row_val(r, 4, "created_at")),
                updated_at=_format_iso(_row_val(r, 5, "updated_at")),
            )
            user = User(
                id=str(_row_val(r, 1, "user_id")),
                email=str(_row_val(r, 6, "email")),
                password_hash="",  # Redacted
                full_name=str(_row_val(r, 7, "full_name")),
                is_platform_admin=bool(_row_val(r, 8, "is_platform_admin")),
                is_active=bool(_row_val(r, 9, "is_active")),
                created_at=_format_iso(_row_val(r, 10, "u_created_at")),
                updated_at=_format_iso(_row_val(r, 11, "u_updated_at")),
            )
            results.append((membership, user))
        return results

    def update_role(
        self, user_id: str, organization_id: str, new_role: Role, conn: Any = None
    ) -> None:
        """Update role for a member in an organization."""
        valid_role = normalize_membership_role(new_role)
        now = now_utc_iso()
        query = """
            UPDATE organization_memberships
            SET role = %s, updated_at = %s
            WHERE user_id = %s AND org_id = %s;
        """
        with self._tx(conn) as tx:
            tx.execute(
                "SELECT set_config('app.current_org_id', %s, true);", (str(organization_id),)
            )
            tx.execute(query, (valid_role.value, now, user_id, organization_id))

    def remove_member(self, user_id: str, organization_id: str, conn: Any = None) -> bool:
        """Remove a member from an organization."""
        query = "DELETE FROM organization_memberships WHERE user_id = %s AND org_id = %s;"
        with self._tx(conn) as tx:
            tx.execute(
                "SELECT set_config('app.current_org_id', %s, true);", (str(organization_id),)
            )
            cursor = tx.execute(query, (user_id, organization_id))
            rowcount = getattr(cursor, "rowcount", 0)
            return bool(rowcount > 0)


class PgSessionRepository:
    """PostgreSQL data access for server-managed sessions.

    All session operations are mediated through V005 SECURITY DEFINER functions.
    Direct access to public.sessions is completely revoked from 'veltrix_app' and 'veltrix_auth'.
    """

    def __init__(self, auth_db: Any, app_db: Any | None = None) -> None:
        self.auth_db = auth_db
        self.app_db = app_db or auth_db

    @contextmanager
    def _auth_tx(self, conn_or_tx: Any = None) -> Generator[Any, None, None]:
        if conn_or_tx is not None:
            yield conn_or_tx
        elif hasattr(self.auth_db, "transaction") and callable(self.auth_db.transaction):
            with self.auth_db.transaction() as tx:
                yield tx
        else:
            yield self.auth_db

    @contextmanager
    def _app_tx(self, conn_or_tx: Any = None) -> Generator[Any, None, None]:
        if conn_or_tx is not None:
            yield conn_or_tx
        elif hasattr(self.app_db, "transaction") and callable(self.app_db.transaction):
            with self.app_db.transaction() as tx:
                yield tx
        else:
            yield self.app_db

    @staticmethod
    def compute_auth_assertion(
        challenge_id: str,
        user_id: str,
        nonce: str,
        session_token_hash: str,
        active_org_id: str | None,
        auth_secret: str,
    ) -> str:
        """Compute the HMAC-SHA256 authentication assertion binding session parameters."""
        org_str = active_org_id if active_org_id else "none"
        message = f"{challenge_id}:{user_id}:{nonce}:{session_token_hash}:{org_str}"
        return hmac.new(
            auth_secret.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def request_challenge(self, email: str, conn: Any = None) -> tuple[str, str, str, str, str]:
        """Request an ephemeral login challenge binding user identity.

        Returns (challenge_id, user_id, nonce, auth_secret, expires_at).
        Restricted to 'veltrix_auth'.
        """
        query = """
            SELECT challenge_id, user_id, nonce, auth_secret, expires_at
            FROM public.veltrix_auth_challenge_request(%s);
        """
        with self._auth_tx(conn) as tx:
            row = tx.fetchone(query, (email.strip().lower(),))
        if not row:
            raise RuntimeError("Failed to obtain authentication challenge.")
        return (
            str(_row_val(row, 0, "challenge_id")),
            str(_row_val(row, 1, "user_id")),
            str(_row_val(row, 2, "nonce")),
            str(_row_val(row, 3, "auth_secret")),
            _format_iso(_row_val(row, 4, "expires_at")),
        )

    def create_session(
        self,
        token_hash: str,
        user_id: str,
        active_org_id: str,
        expires_at: str,
        ip_address: str = "127.0.0.1",
        user_agent: str = "unknown",
        *,
        challenge_id: str | None = None,
        auth_assertion: str | None = None,
        conn: Any = None,
    ) -> Session:
        """Mint a session record via public.veltrix_session_create.

        Requires an ephemeral challenge_id and cryptographic auth_assertion.
        Execution is restricted strictly to 'veltrix_auth'; fails closed if omitted.
        """
        if not challenge_id or not auth_assertion:
            raise PermissionError(
                "Direct session minting without cryptographic challenge assertion "
                "is forbidden by the V005 authentication security boundary."
            )

        query = """
            SELECT public.veltrix_session_create(%s, %s, %s, %s, %s, %s, %s);
        """
        params = (
            challenge_id,
            auth_assertion,
            token_hash,
            active_org_id,
            expires_at,
            ip_address,
            user_agent,
        )

        with self._auth_tx(conn) as tx:
            row = tx.fetchone(query, params)
            success = bool(row and row[0])
            if not success:
                raise PermissionError("Session creation rejected by database authentication gate.")

        now = now_utc_iso()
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
        self, token_hash: str, current_time_iso: str | None = None, conn: Any = None
    ) -> Session | None:
        """Resolve an active session via public.veltrix_auth_resolve_session."""
        query = """
            SELECT session_id, user_id, is_platform_admin, active_org_id,
                   created_at, expires_at, last_activity_at
            FROM public.veltrix_auth_resolve_session(%s);
        """
        with self._app_tx(conn) as tx:
            row = tx.fetchone(query, (token_hash,))
        if not row:
            return None

        active_org = _row_val(row, 3, "active_org_id")
        return Session(
            id=str(_row_val(row, 0, "session_id")),
            user_id=str(_row_val(row, 1, "user_id")),
            active_organization_id=str(active_org) if active_org else "",
            created_at=_format_iso(_row_val(row, 4, "created_at")),
            last_activity_at=_format_iso(_row_val(row, 6, "last_activity_at")),
            expires_at=_format_iso(_row_val(row, 5, "expires_at")),
            ip_address="127.0.0.1",
            user_agent="unknown",
            is_revoked=False,
        )

    def touch_session(
        self,
        session_id: str,
        last_activity_iso: str,
        new_expires_iso: str,
        conn: Any = None,
    ) -> None:
        """Extend idle session expiration via public.veltrix_session_touch."""
        query = "SELECT public.veltrix_session_touch(%s, %s);"
        with self._app_tx(conn) as tx:
            tx.execute(query, (session_id, new_expires_iso))

    def rotate_session_token(
        self,
        old_token_hash: str,
        new_token_hash: str,
        new_org_id: str | None = None,
        conn: Any = None,
    ) -> None:
        """Rotate session token hash atomically via public.veltrix_session_rotate."""
        query = "SELECT public.veltrix_session_rotate(%s, %s, %s);"
        with self._app_tx(conn) as tx:
            tx.execute(query, (old_token_hash, new_token_hash, new_org_id))

    def revoke_session(self, session_id: str, conn: Any = None) -> None:
        """Revoke a single session by its token hash via public.veltrix_session_revoke."""
        query = "SELECT public.veltrix_session_revoke(%s);"
        with self._app_tx(conn) as tx:
            tx.execute(query, (session_id,))

    def revoke_all_user_sessions(
        self,
        user_id: str,
        *,
        caller_session_token_hash: str | None = None,
        conn: Any = None,
    ) -> int:
        """Revoke all sessions for a user via public.veltrix_session_revoke_all_for_user.

        Requires caller_session_token_hash to verify that the caller is either
        the target user or a platform administrator.
        """
        if not caller_session_token_hash:
            raise PermissionError(
                "Revoking all user sessions requires an authenticated caller session token hash."
            )

        query = "SELECT public.veltrix_session_revoke_all_for_user(%s, %s);"
        with self._app_tx(conn) as tx:
            row = tx.fetchone(query, (caller_session_token_hash, user_id))
            return int(row[0]) if row and row[0] is not None else 0


class PgAuditRepository:
    """PostgreSQL data access for the append-only immutable audit ledger.

    Enforces tenant row-level security (RLS) on 'audit_ledger':
    - Requires non-null organization_id UUID to enforce strict tenant isolation.
    - Operates within transaction-local 'app.current_org_id' context.
    - Append-only: UPDATE and DELETE are revoked at the PostgreSQL grant layer.
    """

    def __init__(self, db: Any) -> None:
        self.db = db

    @contextmanager
    def _tx(self, conn_or_tx: Any = None) -> Generator[Any, None, None]:
        if conn_or_tx is not None:
            yield conn_or_tx
        elif hasattr(self.db, "transaction") and callable(self.db.transaction):
            with self.db.transaction() as tx:
                yield tx
        else:
            yield self.db

    def record_event(
        self,
        event_type: str,
        details: dict[str, Any],
        organization_id: str | None = None,
        user_id: str | None = None,
        ip_address: str = "127.0.0.1",
        conn: Any = None,
    ) -> str:
        """Append an audit record to public.audit_ledger.

        Requires organization_id to satisfy PostgreSQL NOT NULL constraint & RLS policy.
        """
        if not organization_id:
            raise ValueError(
                "PostgreSQL audit_ledger requires a valid non-null organization_id UUID "
                "to enforce tenant isolation and satisfy schema integrity."
            )

        event_id = str(uuid.uuid4())
        details_json = json.dumps(details, default=str, sort_keys=True)
        event_hash = hashlib.sha256(
            f"{event_id}:{organization_id}:{user_id or 'none'}:{event_type}:{details_json}".encode()
        ).hexdigest()

        query = """
            INSERT INTO audit_ledger (
                id, org_id, actor_id, event_type, payload_json, event_hash, ip_address, created_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, NOW());
        """
        params = (
            event_id,
            organization_id,
            user_id,
            event_type,
            details_json,
            event_hash,
            ip_address,
        )

        with self._tx(conn) as tx:
            tx.execute(
                "SELECT set_config('app.current_org_id', %s, true);", (str(organization_id),)
            )
            tx.execute(query, params)

        return event_id

    def list_events(
        self,
        organization_id: str | None = None,
        limit: int = 50,
        conn: Any = None,
    ) -> list[dict[str, Any]]:
        """List recent audit events for an organization."""
        if not organization_id:
            raise ValueError(
                "PostgreSQL audit_ledger listing requires organization_id "
                "to enforce tenant isolation policy."
            )

        query = """
            SELECT id, org_id, actor_id, event_type, payload_json,
                   event_hash, ip_address, created_at
            FROM audit_ledger
            WHERE org_id = %s
            ORDER BY created_at DESC
            LIMIT %s;
        """
        with self._tx(conn) as tx:
            tx.execute(
                "SELECT set_config('app.current_org_id', %s, true);", (str(organization_id),)
            )
            rows = tx.fetchall(query, (organization_id, limit))

        results: list[dict[str, Any]] = []
        for r in rows:
            raw_payload = _row_val(r, 4, "payload_json")
            if isinstance(raw_payload, dict):
                payload_dict = raw_payload
            elif isinstance(raw_payload, str):
                try:
                    payload_dict = json.loads(raw_payload)
                except Exception:
                    payload_dict = {"raw": raw_payload}
            else:
                payload_dict = {}

            results.append(
                {
                    "id": str(_row_val(r, 0, "id")),
                    "organization_id": str(_row_val(r, 1, "org_id")),
                    "user_id": str(actor) if (actor := _row_val(r, 2, "actor_id")) else None,
                    "event_type": str(_row_val(r, 3, "event_type")),
                    "details": payload_dict,
                    "event_hash": str(_row_val(r, 5, "event_hash")),
                    "ip_address": str(_row_val(r, 6, "ip_address")),
                    "created_at": _format_iso(_row_val(r, 7, "created_at")),
                }
            )
        return results
