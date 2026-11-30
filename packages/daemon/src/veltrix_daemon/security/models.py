"""Domain Models and DTOs for Identity, RBAC, Sessions, and Organizations."""

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class Role(StrEnum):
    """Operational Roles across Platform and Organizations."""

    PLATFORM_ADMIN = "PLATFORM_ADMIN"
    ORG_OWNER = "ORG_OWNER"
    ORG_ADMIN = "ORG_ADMIN"
    FINOPS_ANALYST = "FINOPS_ANALYST"
    INFRASTRUCTURE_ANALYST = "INFRASTRUCTURE_ANALYST"
    AUDITOR = "AUDITOR"
    READ_ONLY_VIEWER = "READ_ONLY_VIEWER"


class Permission(StrEnum):
    """Granular Capability Permissions."""

    COSTS_READ = "costs:read"
    SOURCES_IMPORT = "sources:import"
    SOURCES_MANAGE = "sources:manage"
    ANOMALIES_MANAGE = "anomalies:manage"
    BUDGETS_MANAGE = "budgets:manage"
    RESOURCES_READ = "resources:read"
    RESOURCES_WRITE = "resources:write"
    SIMULATIONS_RUN = "simulations:run"
    RECS_APPROVE = "recs:approve"
    EVIDENCE_RECORD = "evidence:record"
    SAVINGS_CERTIFY = "savings:certify"
    LEDGER_READ = "ledger:read"
    AUDIT_EXPORT = "audit:export"
    ORG_ADMIN = "org:admin"
    SYSTEM_ADMIN = "system:admin"


class User(BaseModel):
    """Internal representation of a user identity."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    password_hash: str
    full_name: str
    is_platform_admin: bool = False
    is_active: bool = True
    created_at: str
    updated_at: str


class Organization(BaseModel):
    """Internal representation of an organizational tenant."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    slug: str
    default_currency: str = "USD"
    status: str = "ACTIVE"
    created_at: str
    updated_at: str


class OrganizationMembership(BaseModel):
    """Mapping between a user and an organization with a specific role."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str
    organization_id: str
    role: Role
    created_at: str
    updated_at: str


class Session(BaseModel):
    """Server-managed session record."""

    model_config = ConfigDict(from_attributes=True)

    id: str  # SHA-256 token digest
    user_id: str
    active_organization_id: str
    created_at: str
    last_activity_at: str
    expires_at: str
    ip_address: str = "127.0.0.1"
    user_agent: str = "unknown"
    is_revoked: bool = False


class TenantContext(BaseModel):
    """Immutable runtime security context bound to an authenticated request."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    user_id: str
    organization_id: str
    role: Role
    permissions: set[Permission]
    storage_dir: Path


class InternalWorkerOperation(StrEnum):
    """Permitted operations for internal daemon workers."""

    READ = "secrets:read"
    WRITE = "secrets:write"
    LIST = "secrets:list"
    DELETE = "secrets:delete"
    ROTATE = "secrets:rotate"


class InternalWorkerContext(BaseModel):
    """Explicit, narrowly-scoped authorization context for internal daemon tasks.

    Scoped strictly to a specific worker name, target organization_id,
    and a specific set of allowed operations. Authenticated via HMAC token
    derived from the daemon master key. Ordinary tenants cannot forge this context.
    """

    model_config = ConfigDict(frozen=True)

    worker_id: str
    organization_id: str
    allowed_operations: set[str] = Field(default_factory=set)
    token: str = Field(description="HMAC signature validating internal daemon authorization")


# --- API Request and Response DTOs ---


class UserResponse(BaseModel):
    """Public user identity projection (never exposes password_hash)."""

    id: str
    email: str
    full_name: str
    is_platform_admin: bool
    is_active: bool
    created_at: str


class OrganizationResponse(BaseModel):
    """Public organization tenant projection."""

    id: str
    name: str
    slug: str
    default_currency: str
    status: str
    created_at: str


class MembershipResponse(BaseModel):
    """Membership information including role."""

    id: str
    user_id: str
    organization_id: str
    role: Role
    user_email: str | None = None
    user_name: str | None = None
    created_at: str


class LoginRequest(BaseModel):
    """Login payload."""

    email: str = Field(
        min_length=3,
        max_length=255,
        pattern=r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$",
        description="User email address",
    )
    password: str = Field(min_length=1)


class LoginResponse(BaseModel):
    """Successful authentication response."""

    user: UserResponse
    active_organization: OrganizationResponse
    role: Role
    permissions: list[str]
    session_token: str  # Transmitted in cookie as well


class SwitchOrgRequest(BaseModel):
    """Request payload to switch active tenant context."""

    organization_id: str


class ChangePasswordRequest(BaseModel):
    """Password change payload."""

    current_password: str
    new_password: str


class CreateOrgRequest(BaseModel):
    """Payload to create a new organization."""

    name: str = Field(min_length=2, max_length=100)
    slug: str = Field(min_length=2, max_length=50, pattern=r"^[a-z0-9-]+$")
    default_currency: str = Field(default="USD", min_length=3, max_length=3)


class AddMemberRequest(BaseModel):
    """Payload to add a user to an organization."""

    user_id: str
    role: Role


class UpdateMemberRoleRequest(BaseModel):
    """Payload to update a member's role."""

    role: Role
