"""Security Services for Authentication, Identity, Organizations, and Secrets."""

import hashlib
import hmac
import logging
import re
import secrets
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from veltrix_daemon.security.crypto import (
    EncryptedEnvelope,
    KeyManager,
    _default_password_manager,
    decrypt_envelope,
    encrypt_envelope,
    hash_password,
    hash_session_token,
    verify_password,
)
from veltrix_daemon.security.models import (
    InternalWorkerContext,
    InternalWorkerOperation,
    Organization,
    OrganizationMembership,
    Permission,
    Role,
    Session,
    TenantContext,
    User,
)
from veltrix_daemon.security.rbac import get_permissions_for_role
from veltrix_daemon.security.repositories import (
    AuditRepository,
    MembershipRepository,
    OrganizationRepository,
    SecretRepository,
    SessionRepository,
    UserRepository,
    now_utc_iso,
)
from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.security.services")

# Session Lifetime Constants
DEFAULT_SESSION_IDLE_HOURS = 8
DEFAULT_SESSION_MAX_HOURS = 24


class SecurityServiceError(Exception):
    """Base exception for security service errors."""


class InvalidCredentialsError(SecurityServiceError):
    """Raised when authentication credentials do not match."""


class AccountInactiveError(SecurityServiceError):
    """Raised when attempting to authenticate an inactive user account."""


class AuthenticationRequiredError(SecurityServiceError):
    """Raised when session is missing, expired, or invalid."""


class CrossTenantAccessDeniedError(SecurityServiceError):
    """Raised when user attempts to access an organization where they have no active membership."""


class OrganizationInactiveError(SecurityServiceError):
    """Raised when accessing an inactive or suspended organization."""


class PrivilegeEscalationError(SecurityServiceError):
    """Raised when an actor attempts to grant permissions or roles exceeding their own."""


class DuplicateEntityError(SecurityServiceError):
    """Raised when attempting to create an organization or user that already exists."""


# Dummy hash used to equalize execution time on unknown user login attempts
_DUMMY_ARGON2_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$dGVzdHNhbHR2YWx1ZTE2$"
    "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
)


def resolve_tenant_storage_dir(base_data_dir: Path, organization_id: str) -> Path:
    """Safely resolve, validate, and return the tenant storage directory.

    Enforces:
    1. Organization ID format: alphanumeric, dashes, underscores, length 2..64.
    2. Symlink rejection: Symlinks are strictly prohibited.
    3. Traversal prevention: Canonical resolved path must be strictly contained within
       (base_data_dir / "organizations").
    """
    if (
        not organization_id
        or not re.match(r"^[a-zA-Z0-9_\-]+$", organization_id)
        or not (2 <= len(organization_id) <= 64)
    ):
        raise SecurityServiceError(f"Invalid organization identifier format: {organization_id}")

    base_org_dir = (base_data_dir / "organizations").resolve()
    target_path = base_data_dir / "organizations" / organization_id

    # Symlink escape rejection
    if target_path.is_symlink():
        raise SecurityServiceError(
            f"Symlink storage directories are strictly prohibited: {organization_id}"
        )

    resolved_path = target_path.resolve()
    if resolved_path == base_org_dir:
        raise SecurityServiceError(f"Directory traversal violation detected: {organization_id}")

    try:
        resolved_path.relative_to(base_org_dir)
    except ValueError as exc:
        raise SecurityServiceError(
            f"Directory traversal violation detected: {organization_id}"
        ) from exc

    return target_path


class AuthService:
    """Manages user authentication, session tokens, and password lifecycles."""

    def __init__(
        self,
        db: Any,
        user_repo: UserRepository,
        org_repo: OrganizationRepository,
        membership_repo: MembershipRepository,
        session_repo: SessionRepository,
        audit_repo: AuditRepository,
        data_dir: Path,
        idle_timeout_hours: int = DEFAULT_SESSION_IDLE_HOURS,
        max_lifetime_hours: int = DEFAULT_SESSION_MAX_HOURS,
    ) -> None:
        if data_dir is None or not isinstance(data_dir, Path):
            raise ValueError("AuthService requires an explicit Path for data_dir.")
        self.db = db
        self.user_repo = user_repo
        self.org_repo = org_repo
        self.membership_repo = membership_repo
        self.session_repo = session_repo
        self.audit_repo = audit_repo
        self.data_dir = data_dir
        self.idle_timeout_hours = idle_timeout_hours
        self.max_lifetime_hours = max_lifetime_hours

    def login(
        self,
        email: str,
        password: str,
        ip_address: str = "127.0.0.1",
        user_agent: str = "unknown",
    ) -> tuple[str, User, Organization, Role, list[str]]:
        """Authenticate user credentials and establish a secure server-managed session."""
        normalized_email = email.strip().lower()
        user = self.user_repo.get_by_email(normalized_email)

        if user is None:
            # Constant-time mitigation against user enumeration
            verify_password(password, _DUMMY_ARGON2_HASH)
            self.audit_repo.record_event(
                event_type="AUTH_LOGIN_FAILED_UNKNOWN_USER",
                details={"email": normalized_email},
                ip_address=ip_address,
            )
            raise InvalidCredentialsError("Invalid email or password.")

        # Verify password FIRST to avoid inactive user enumeration oracle (FIND-MS02-01)
        if not verify_password(password, user.password_hash):
            self.audit_repo.record_event(
                event_type="AUTH_LOGIN_FAILED_INVALID_PASSWORD",
                details={"user_id": user.id},
                user_id=user.id,
                ip_address=ip_address,
            )
            raise InvalidCredentialsError("Invalid email or password.")

        if not user.is_active:
            self.audit_repo.record_event(
                event_type="AUTH_LOGIN_FAILED_INACTIVE_ACCOUNT",
                details={"user_id": user.id, "email": normalized_email},
                user_id=user.id,
                ip_address=ip_address,
            )
            raise AccountInactiveError(
                "This account has been deactivated. Please contact an administrator."
            )

        # Upgrade outdated password hash parameters if needed (FIND-MS02-08)
        if _default_password_manager.needs_rehash(user.password_hash):
            new_hash = _default_password_manager.hash_password(password)
            self.user_repo.update_password(user.id, new_hash)

        # Find user's active organizations
        user_orgs = self.org_repo.list_for_user(user.id)
        if not user_orgs:
            raise CrossTenantAccessDeniedError(
                "User does not belong to any active organization tenants."
            )

        active_org = user_orgs[0]
        membership = self.membership_repo.get_membership(user.id, active_org.id)
        if not membership:
            raise CrossTenantAccessDeniedError("Membership could not be verified.")

        role = membership.role
        permissions = get_permissions_for_role(role)

        # Generate 256-bit cryptographically secure session token
        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_session_token(raw_token)

        now = datetime.now(UTC)
        expires_at = (now + timedelta(hours=self.idle_timeout_hours)).isoformat()

        self.session_repo.create_session(
            token_hash=token_hash,
            user_id=user.id,
            active_org_id=active_org.id,
            expires_at=expires_at,
            ip_address=ip_address,
            user_agent=user_agent,
        )

        self.audit_repo.record_event(
            event_type="AUTH_LOGIN_SUCCESS",
            details={"user_id": user.id, "organization_id": active_org.id, "role": role.value},
            organization_id=active_org.id,
            user_id=user.id,
            ip_address=ip_address,
        )

        perm_strings = sorted(p.value for p in permissions)
        return raw_token, user, active_org, role, perm_strings

    def authenticate_session(
        self, raw_token: str, ip_address: str = "127.0.0.1"
    ) -> tuple[Session, User, Organization, Role, set[Permission]]:
        """Validate an active session token and resolve its tenant context."""
        if not raw_token or len(raw_token) < 20:
            raise AuthenticationRequiredError("Missing or malformed session token.")

        token_hash = hash_session_token(raw_token)
        now_iso = now_utc_iso()
        session = self.session_repo.get_active_session(token_hash, now_iso)

        if not session:
            raise AuthenticationRequiredError("Session expired, revoked, or invalid.")

        user = self.user_repo.get_by_id(session.user_id)
        if not user or not user.is_active:
            self.session_repo.revoke_session(session.id)
            raise AuthenticationRequiredError("User account deactivated or not found.")

        org = self.org_repo.get_by_id(session.active_organization_id)
        if not org or org.status != "ACTIVE":
            raise OrganizationInactiveError("Active organization is suspended or deleted.")

        try:
            membership = self.membership_repo.get_membership(
                user.id, org.id, session_token_hash=token_hash
            )
        except TypeError:
            membership = self.membership_repo.get_membership(user.id, org.id)
        if not membership:
            self.session_repo.revoke_session(session.id)
            raise CrossTenantAccessDeniedError(
                "User no longer has membership in active organization."
            )

        # Check absolute session lifetime limit
        now_dt = datetime.now(UTC)
        created_dt = datetime.fromisoformat(session.created_at)
        max_lifetime = timedelta(hours=self.max_lifetime_hours)
        if (now_dt - created_dt) > max_lifetime:
            self.session_repo.revoke_session(session.id)
            raise AuthenticationRequiredError("Session absolute lifetime exceeded.")

        # Touch session idle timeout (capped by absolute expiration)
        idle_expires_dt = now_dt + timedelta(hours=self.idle_timeout_hours)
        abs_expires_dt = created_dt + max_lifetime
        new_expires_dt = min(idle_expires_dt, abs_expires_dt)
        self.session_repo.touch_session(session.id, now_iso, new_expires_dt.isoformat())

        role = membership.role
        permissions = get_permissions_for_role(role)
        return session, user, org, role, permissions

    def logout(self, raw_token: str, ip_address: str = "127.0.0.1") -> None:
        """Revoke a session token upon user logout."""
        if raw_token:
            token_hash = hash_session_token(raw_token)
            session = self.session_repo.get_active_session(token_hash)
            if session:
                self.session_repo.revoke_session(session.id)
                self.audit_repo.record_event(
                    event_type="AUTH_LOGOUT",
                    details={
                        "user_id": session.user_id,
                        "organization_id": session.active_organization_id,
                    },
                    organization_id=session.active_organization_id,
                    user_id=session.user_id,
                    ip_address=ip_address,
                )

    def switch_organization(
        self, raw_token: str, target_org_id: str, ip_address: str = "127.0.0.1"
    ) -> tuple[str, TenantContext, Organization]:
        """Switch active tenant context with session token rotation against fixation."""
        session, user, _, _, _ = self.authenticate_session(raw_token, ip_address)

        target_org = self.org_repo.get_by_id(target_org_id)
        if not target_org or target_org.status != "ACTIVE":
            raise OrganizationInactiveError("Requested organization does not exist or is inactive.")

        try:
            membership = self.membership_repo.get_membership(
                user.id, target_org.id, session_token_hash=session.id
            )
        except TypeError:
            membership = self.membership_repo.get_membership(user.id, target_org.id)
        if not membership:
            self.audit_repo.record_event(
                event_type="AUTH_CROSS_TENANT_ACCESS_ATTEMPT",
                details={"user_id": user.id, "target_organization_id": target_org_id},
                user_id=user.id,
                ip_address=ip_address,
            )
            raise CrossTenantAccessDeniedError(
                f"User does not hold an active membership in organization '{target_org_id}'."
            )

        # Rotate session token to prevent session fixation attacks
        new_raw_token = secrets.token_urlsafe(32)
        new_token_hash = hash_session_token(new_raw_token)

        self.session_repo.rotate_session_token(
            old_token_hash=session.id,
            new_token_hash=new_token_hash,
            new_org_id=target_org.id,
        )

        role = membership.role
        permissions = get_permissions_for_role(role)
        storage_dir = resolve_tenant_storage_dir(self.data_dir, target_org.id)

        context = TenantContext(
            user_id=user.id,
            organization_id=target_org.id,
            role=role,
            permissions=permissions,
            storage_dir=storage_dir,
        )

        self.audit_repo.record_event(
            event_type="AUTH_SWITCH_ORG",
            details={
                "user_id": user.id,
                "previous_org": session.active_organization_id,
                "new_org": target_org.id,
                "role": role.value,
            },
            organization_id=target_org.id,
            user_id=user.id,
            ip_address=ip_address,
        )

        return new_raw_token, context, target_org

    def change_password(
        self,
        user_id: str,
        current_password: str,
        new_password: str,
        revoke_other_sessions: bool = True,
        ip_address: str = "127.0.0.1",
    ) -> None:
        """Update password with Argon2id and invalidate existing sessions."""
        user = self.user_repo.get_by_id(user_id)
        if not user:
            raise AuthenticationRequiredError("User identity not found.")

        if not verify_password(current_password, user.password_hash):
            raise InvalidCredentialsError("Current password is not correct.")

        new_hash = hash_password(new_password)
        self.user_repo.update_password(user.id, new_hash)

        if revoke_other_sessions:
            self.session_repo.revoke_all_user_sessions(user.id)

        self.audit_repo.record_event(
            event_type="AUTH_PASSWORD_CHANGED",
            details={"user_id": user.id, "revoked_sessions": revoke_other_sessions},
            user_id=user.id,
            ip_address=ip_address,
        )

    def bootstrap_admin(
        self,
        email: str,
        password: str,
        full_name: str = "Platform Administrator",
        org_name: str = "Default Organization",
        org_slug: str = "default-org",
    ) -> tuple[User, Organization]:
        """Bootstrap initial platform administrator and default organization if uninitialized."""
        normalized_email = email.strip().lower()
        existing_user = self.user_repo.get_by_email(normalized_email)
        existing_org = self.org_repo.get_by_slug(org_slug)

        if existing_user and existing_org:
            return existing_user, existing_org

        hashed = hash_password(password)

        if not existing_user:
            user = self.user_repo.create(
                email=normalized_email,
                password_hash=hashed,
                full_name=full_name,
                is_platform_admin=True,
                is_active=True,
            )
        else:
            user = existing_user

        if not existing_org:
            org = self.org_repo.create(name=org_name, slug=org_slug)
        else:
            org = existing_org

        membership = self.membership_repo.get_membership(user.id, org.id)
        if not membership:
            self.membership_repo.add_member(
                user_id=user.id,
                organization_id=org.id,
                role=Role.ORG_OWNER,
            )

        logger.info(
            "Successfully bootstrapped initial admin user '%s' in org '%s'", user.email, org.slug
        )
        return user, org


class OrganizationService:
    """Manages multi-organization isolation, membership, and sandboxed storage paths."""

    def __init__(
        self,
        db: Any,
        org_repo: OrganizationRepository,
        membership_repo: MembershipRepository,
        user_repo: UserRepository,
        session_repo: SessionRepository,
        audit_repo: AuditRepository,
        base_data_dir: Path,
    ) -> None:
        if base_data_dir is None or not isinstance(base_data_dir, Path):
            raise ValueError("OrganizationService requires an explicit Path for base_data_dir.")
        self.db = db
        self.org_repo = org_repo
        self.membership_repo = membership_repo
        self.user_repo = user_repo
        self.session_repo = session_repo
        self.audit_repo = audit_repo
        self.base_data_dir = base_data_dir

    @contextmanager
    def _transaction(self) -> Generator[Any, None, None]:
        """Open an atomic transaction boundary or reuse an existing active transaction."""
        if (
            self.db is not None
            and hasattr(self.db, "transaction")
            and callable(self.db.transaction)
        ):
            with self.db.transaction() as tx:
                yield tx
        else:
            yield None

    def get_organization_storage_dir(self, organization_id: str) -> Path:
        """Resolve and verify sandboxed filesystem path for an organization."""
        return resolve_tenant_storage_dir(self.base_data_dir, organization_id).resolve()

    def create_organization(
        self,
        creator_user_id: str,
        name: str,
        slug: str,
        default_currency: str = "USD",
        ip_address: str = "127.0.0.1",
    ) -> Organization:
        """Create a new organization and initialize its isolated storage tree atomically.

        Guarantees:
        1. Pre-validation of input parameters and slug uniqueness.
        2. Strict verification of creator identity and active status.
        3. Atomic database execution: organization record, owner membership, and
           audit event are bound to a single transaction. If any database write fails,
           all database mutations roll back.
        4. Filesystem compensation: tenant storage directories are initialized during the
           operation. If directory creation or subsequent database commit fails, newly
           created directories are safely removed to prevent orphaned directory trees.
        """
        if not creator_user_id or not str(creator_user_id).strip():
            raise AuthenticationRequiredError("Creator identity required.")
        if not name or not str(name).strip():
            raise ValueError("Organization name cannot be empty.")
        if not slug or not str(slug).strip():
            raise ValueError("Organization slug cannot be empty.")

        normalized_slug = slug.strip().lower()
        if self.org_repo.get_by_slug(normalized_slug):
            raise DuplicateEntityError(
                f"An organization with slug '{normalized_slug}' already exists."
            )

        creator = self.user_repo.get_by_id(creator_user_id)
        if not creator:
            raise AuthenticationRequiredError("Creator identity not found.")
        if hasattr(creator, "is_active") and not creator.is_active:
            raise AuthenticationRequiredError("Creator account is inactive.")

        # Ordered subdirectories: parent 'imports' before nested 'imports/raw'
        subdirs = [
            "analytics",
            "imports",
            "imports/raw",
            "imports/normalized",
            "telemetry",
            "evidence",
            "reports",
            "staging",
        ]

        created_dirs: list[Path] = []
        org_dir: Path | None = None
        org_dir_created = False
        orgs_container = self.base_data_dir / "organizations"
        orgs_container_created = not orgs_container.exists()

        try:
            with self._transaction() as tx:
                org = self.org_repo.create(
                    name=name,
                    slug=normalized_slug,
                    default_currency=default_currency,
                    conn=tx,
                )

                # Creator automatically becomes ORG_OWNER
                self.membership_repo.add_member(
                    user_id=creator.id,
                    organization_id=org.id,
                    role=Role.ORG_OWNER,
                    conn=tx,
                )

                # Initialize physical organization directory structure
                org_dir = self.get_organization_storage_dir(org.id)
                if not org_dir.exists():
                    org_dir.mkdir(parents=True, exist_ok=True)
                    org_dir_created = True

                for subdir in subdirs:
                    target = org_dir / subdir
                    if not target.exists():
                        target.mkdir(parents=True, exist_ok=True)
                        created_dirs.append(target)

                self.audit_repo.record_event(
                    event_type="ORG_CREATED",
                    details={"name": name, "slug": normalized_slug, "creator_id": creator_user_id},
                    organization_id=org.id,
                    user_id=creator_user_id,
                    ip_address=ip_address,
                    conn=tx,
                )

                return org
        except Exception:
            # Filesystem compensation: if database operations or directory creation fail,
            # or if the database transaction rollback occurs, revert newly created directories.
            for d in reversed(created_dirs):
                if d.is_dir():
                    with suppress(OSError):
                        d.rmdir()
            if org_dir is not None and org_dir_created and org_dir.is_dir():
                with suppress(OSError):
                    org_dir.rmdir()
            if orgs_container_created and orgs_container.is_dir():
                with suppress(OSError):
                    orgs_container.rmdir()
            raise

    def add_member(
        self,
        actor_context: TenantContext,
        target_user_id: str,
        role: Role,
        ip_address: str = "127.0.0.1",
    ) -> OrganizationMembership:
        """Add a member to the active organization, preventing privilege escalation."""
        if Permission.ORG_ADMIN not in actor_context.permissions:
            raise PrivilegeEscalationError("Actor lacks 'org:admin' permission to add members.")

        # Enforce owner-only role change invariant (FIND-MS02-04)
        if actor_context.role not in (Role.ORG_OWNER, Role.PLATFORM_ADMIN):
            raise PrivilegeEscalationError(
                "Only an Organization Owner can add members or assign roles."
            )

        # Prevent non-owner from creating ORG_OWNER
        if (
            role == Role.ORG_OWNER
            and actor_context.role != Role.ORG_OWNER
            and actor_context.role != Role.PLATFORM_ADMIN
        ):
            raise PrivilegeEscalationError("Only an Organization Owner can appoint another Owner.")

        target_user = self.user_repo.get_by_id(target_user_id)
        if not target_user:
            raise SecurityServiceError(f"Target user '{target_user_id}' does not exist.")

        existing = self.membership_repo.get_membership(
            target_user_id, actor_context.organization_id
        )
        if existing:
            raise DuplicateEntityError("User is already a member of this organization.")

        membership = self.membership_repo.add_member(
            user_id=target_user_id,
            organization_id=actor_context.organization_id,
            role=role,
        )

        self.audit_repo.record_event(
            event_type="ORG_MEMBER_ADDED",
            details={
                "added_user_id": target_user_id,
                "role": role.value,
                "by": actor_context.user_id,
            },
            organization_id=actor_context.organization_id,
            user_id=actor_context.user_id,
            ip_address=ip_address,
        )

        return membership

    def update_member_role(
        self,
        actor_context: TenantContext,
        target_user_id: str,
        new_role: Role,
        ip_address: str = "127.0.0.1",
    ) -> None:
        """Update a member's role within the organization."""
        if Permission.ORG_ADMIN not in actor_context.permissions:
            raise PrivilegeEscalationError("Actor lacks 'org:admin' permission to modify roles.")

        # Enforce owner-only role change invariant (FIND-MS02-04)
        if actor_context.role not in (Role.ORG_OWNER, Role.PLATFORM_ADMIN):
            raise PrivilegeEscalationError(
                "Only an Organization Owner can add members or assign roles."
            )

        existing = self.membership_repo.get_membership(
            target_user_id, actor_context.organization_id
        )
        if not existing:
            raise SecurityServiceError("User is not a member of this organization.")

        if existing.role == Role.ORG_OWNER and new_role != Role.ORG_OWNER:
            # Check that at least one other owner exists
            members = self.membership_repo.list_members(actor_context.organization_id)
            owners = [m for m, _ in members if m.role == Role.ORG_OWNER]
            if len(owners) <= 1:
                raise SecurityServiceError("Cannot demote the sole Organization Owner.")

        if (
            new_role == Role.ORG_OWNER
            and actor_context.role != Role.ORG_OWNER
            and actor_context.role != Role.PLATFORM_ADMIN
        ):
            raise PrivilegeEscalationError("Only an Organization Owner can appoint another Owner.")

        self.membership_repo.update_role(target_user_id, actor_context.organization_id, new_role)

        self.audit_repo.record_event(
            event_type="ORG_MEMBER_ROLE_UPDATED",
            details={
                "target_user_id": target_user_id,
                "old_role": existing.role.value,
                "new_role": new_role.value,
                "by": actor_context.user_id,
            },
            organization_id=actor_context.organization_id,
            user_id=actor_context.user_id,
            ip_address=ip_address,
        )

    def remove_member(
        self,
        actor_context: TenantContext,
        target_user_id: str,
        ip_address: str = "127.0.0.1",
    ) -> bool:
        """Remove a member from the active organization."""
        if Permission.ORG_ADMIN not in actor_context.permissions:
            raise PrivilegeEscalationError("Actor lacks 'org:admin' permission to remove members.")

        # Enforce owner-only role change invariant (FIND-MS02-04)
        if actor_context.role not in (Role.ORG_OWNER, Role.PLATFORM_ADMIN):
            raise PrivilegeEscalationError("Only an Organization Owner can remove members.")

        existing = self.membership_repo.get_membership(
            target_user_id, actor_context.organization_id
        )
        if not existing:
            return False

        if existing.role == Role.ORG_OWNER:
            members = self.membership_repo.list_members(actor_context.organization_id)
            owners = [m for m, _ in members if m.role == Role.ORG_OWNER]
            if len(owners) <= 1:
                raise SecurityServiceError("Cannot remove the sole Organization Owner.")

        removed = self.membership_repo.remove_member(target_user_id, actor_context.organization_id)

        self.audit_repo.record_event(
            event_type="ORG_MEMBER_REMOVED",
            details={"removed_user_id": target_user_id, "by": actor_context.user_id},
            organization_id=actor_context.organization_id,
            user_id=actor_context.user_id,
            ip_address=ip_address,
        )

        return removed


class SecretService:
    """Manages organization credentials using genuine envelope encryption.

    Payloads are encrypted using unique per-secret random DEKs, and DEKs are wrapped
    using organization-scoped KEKs derived from the master secret via RFC 3394 AES Key Wrap.
    """

    def __init__(
        self,
        key_manager: KeyManager,
        secret_repo: SecretRepository,
        db: DatabaseManager | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self.key_manager = key_manager
        self.secret_repo = secret_repo
        self.db = db if db is not None else getattr(secret_repo, "db", None)
        self.audit_repo = audit_repo

    def create_internal_worker_context(
        self,
        worker_id: str,
        organization_id: str,
        allowed_operations: set[str | InternalWorkerOperation],
    ) -> InternalWorkerContext:
        """Create a cryptographically authenticated internal worker authorization context.

        Only callable by trusted daemon runtime components holding the KeyManager.
        """
        ops_set = {
            str(op.value if isinstance(op, InternalWorkerOperation) else op)
            for op in allowed_operations
        }
        token = self._sign_worker_context(worker_id, organization_id, ops_set)
        return InternalWorkerContext(
            worker_id=worker_id,
            organization_id=organization_id,
            allowed_operations=ops_set,
            token=token,
        )

    def _sign_worker_context(
        self,
        worker_id: str,
        organization_id: str,
        allowed_operations: set[str],
    ) -> str:
        ops_str = ",".join(sorted(allowed_operations))
        payload = f"veltrix-internal-worker:{worker_id}:{organization_id}:{ops_str}".encode()
        return hmac.new(self.key_manager.master_key, payload, hashlib.sha256).hexdigest()

    def _verify_worker_context(
        self,
        context: InternalWorkerContext,
        organization_id: str,
        operation: str,
    ) -> None:
        if context.organization_id != organization_id:
            raise SecurityServiceError(
                f"Internal worker organization scope mismatch: worker scoped to "
                f"'{context.organization_id}', target is '{organization_id}'."
            )
        expected_token = self._sign_worker_context(
            context.worker_id, context.organization_id, context.allowed_operations
        )
        if not hmac.compare_digest(context.token, expected_token):
            raise SecurityServiceError("Invalid or forged internal worker token.")
        if operation not in context.allowed_operations:
            raise SecurityServiceError(
                f"Internal worker '{context.worker_id}' is not authorized for "
                f"operation '{operation}'."
            )

    def verify_worker_context(
        self,
        context: InternalWorkerContext,
        organization_id: str,
        operation: str,
    ) -> None:
        """Public verification of an internal worker context."""
        self._verify_worker_context(context, organization_id, operation)

    def _authorize(
        self,
        organization_id: str,
        operation: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> None:
        """Enforce strict service-layer tenant authorization for secret operations."""
        if context is None:
            raise SecurityServiceError(
                f"Authorization context is required for {operation}; missing context rejected."
            )

        if isinstance(context, TenantContext):
            if context.organization_id != organization_id:
                raise SecurityServiceError(
                    f"Cross-tenant secret access violation: actor organization "
                    f"'{context.organization_id}' does not match target '{organization_id}'."
                )
            if Permission.SOURCES_MANAGE not in context.permissions:
                perm_val = Permission.SOURCES_MANAGE.value
                raise SecurityServiceError(
                    f"Actor lacks '{perm_val}' permission required for {operation}."
                )
            return

        if isinstance(context, InternalWorkerContext):
            self._verify_worker_context(context, organization_id, operation)
            return

        raise SecurityServiceError(
            f"Unauthorized context type '{type(context).__name__}' rejected."
        )

    def store_secret(
        self,
        organization_id: str,
        secret_name: str,
        plaintext: bytes,
        aad: bytes = b"",
        context: TenantContext | InternalWorkerContext | None = None,
        key_version: int = 1,
    ) -> None:
        """Encrypt and store an organization secret using genuine envelope encryption."""
        self._authorize(organization_id, InternalWorkerOperation.WRITE, context)
        assert context is not None

        kek = self.key_manager.derive_org_kek(organization_id, key_version=key_version)
        envelope = encrypt_envelope(kek=kek, plaintext=plaintext, aad=aad, key_version=key_version)
        self.secret_repo.store_secret(organization_id, secret_name, envelope)

        if self.audit_repo:
            user_id = context.user_id if isinstance(context, TenantContext) else None
            details: dict[str, Any] = {"secret_name": secret_name, "key_version": key_version}
            if isinstance(context, InternalWorkerContext):
                details["worker_id"] = context.worker_id
            self.audit_repo.record_event(
                event_type="SECRET_STORED",
                details=details,
                organization_id=organization_id,
                user_id=user_id,
            )

    def get_secret(
        self,
        organization_id: str,
        secret_name: str,
        aad: bytes = b"",
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> bytes:
        """Retrieve and decrypt an organization secret."""
        self._authorize(organization_id, InternalWorkerOperation.READ, context)
        assert context is not None

        envelope = self.secret_repo.get_secret(organization_id, secret_name)
        if envelope is None:
            raise SecurityServiceError(f"Secret '{secret_name}' not found for organization.")

        kek = self.key_manager.derive_org_kek(organization_id, key_version=envelope.key_version)
        plaintext = decrypt_envelope(kek=kek, envelope=envelope, aad=aad)

        if self.audit_repo:
            user_id = context.user_id if isinstance(context, TenantContext) else None
            details: dict[str, Any] = {"secret_name": secret_name}
            if isinstance(context, InternalWorkerContext):
                details["worker_id"] = context.worker_id
            self.audit_repo.record_event(
                event_type="SECRET_REVEALED",
                details=details,
                organization_id=organization_id,
                user_id=user_id,
            )

        return plaintext

    def list_secrets(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[str]:
        """List secret names stored for an organization without revealing plaintext."""
        self._authorize(organization_id, InternalWorkerOperation.LIST, context)
        return self.secret_repo.list_secret_names(organization_id)

    def delete_secret(
        self,
        organization_id: str,
        secret_name: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> bool:
        """Delete an encrypted secret."""
        self._authorize(organization_id, InternalWorkerOperation.DELETE, context)
        assert context is not None

        deleted = self.secret_repo.delete_secret(organization_id, secret_name)
        if deleted and self.audit_repo:
            user_id = context.user_id if isinstance(context, TenantContext) else None
            details: dict[str, Any] = {"secret_name": secret_name}
            if isinstance(context, InternalWorkerContext):
                details["worker_id"] = context.worker_id
            self.audit_repo.record_event(
                event_type="SECRET_DELETED",
                details=details,
                organization_id=organization_id,
                user_id=user_id,
            )
        return deleted

    def rotate_organization_secrets(
        self,
        organization_id: str,
        new_key_version: int,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> int:
        """Rotate organization KEK to new_key_version and re-encrypt all stored secrets atomically.

        For each secret:
        1. Unwrap and decrypt using previous key_version KEK.
        2. Generate fresh random DEK.
        3. Encrypt secret payload with new DEK under new key_version.
        4. Wrap new DEK with new KEK (version new_key_version).
        5. Persist updated envelope within an atomic database transaction.
        """
        self._authorize(organization_id, InternalWorkerOperation.ROTATE, context)
        assert context is not None

        secrets = self.secret_repo.list_secrets_for_organization(organization_id)
        if not secrets:
            return 0

        new_kek = self.key_manager.derive_org_kek(organization_id, key_version=new_key_version)

        # Pre-decrypt all secrets to ensure all can be read before writing any updates
        re_encrypted: list[tuple[str, EncryptedEnvelope]] = []
        for name, env in secrets:
            old_kek = self.key_manager.derive_org_kek(organization_id, key_version=env.key_version)
            aad_bytes = env.aad_text.encode("utf-8")
            plaintext = decrypt_envelope(kek=old_kek, envelope=env, aad=aad_bytes)
            new_env = encrypt_envelope(
                kek=new_kek,
                plaintext=plaintext,
                aad=aad_bytes,
                key_version=new_key_version,
            )
            re_encrypted.append((name, new_env))

        # Atomic transaction write
        if self.db:
            with self.db.transaction() as conn:
                for name, new_env in re_encrypted:
                    self.secret_repo.store_secret(organization_id, name, new_env, conn=conn)
        else:
            for name, new_env in re_encrypted:
                self.secret_repo.store_secret(organization_id, name, new_env)

        if self.audit_repo:
            user_id = context.user_id if isinstance(context, TenantContext) else None
            details: dict[str, Any] = {
                "organization_id": organization_id,
                "new_key_version": new_key_version,
                "rotated_count": len(re_encrypted),
            }
            if isinstance(context, InternalWorkerContext):
                details["worker_id"] = context.worker_id
            self.audit_repo.record_event(
                event_type="SECRET_ROTATED",
                details=details,
                organization_id=organization_id,
                user_id=user_id,
            )

        return len(re_encrypted)
