"""Centralized FastAPI Dependencies for Security, Context Resolution, and RBAC."""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast

from fastapi import Depends, Header, HTTPException, Request, status

from veltrix_daemon.analytics.connection import DuckDBConnectionManager
from veltrix_daemon.analytics.service import AnalyticsService
from veltrix_daemon.config import Settings, get_settings
from veltrix_daemon.ingestion.pipeline import IngestionPipeline
from veltrix_daemon.ingestion.postgres_repositories import (
    PgBillingImportRepository,
    PgBillingImportVersionRepository,
    PgBillingPeriodRepository,
    PgCloudAccountRepository,
    PgIngestionCheckpointRepository,
    PgQuarantineRepository,
    PgReconciliationRepository,
)
from veltrix_daemon.ingestion.repositories import (
    BillingImportRepository,
    BillingImportVersionRepository,
    BillingPeriodRepository,
    CloudAccountRepository,
    IngestionCheckpointRepository,
    QuarantineRepository,
    ReconciliationRepository,
)
from veltrix_daemon.ingestion.resilience import IngestionRecoveryManager
from veltrix_daemon.ingestion.services import CloudSourceService, IngestionService
from veltrix_daemon.resources.service import ResourceService
from veltrix_daemon.security.crypto import KeyManager, hash_session_token
from veltrix_daemon.security.models import Permission, TenantContext
from veltrix_daemon.security.postgres_repositories import (
    PgAuditRepository,
    PgMembershipRepository,
    PgOrganizationRepository,
    PgSessionRepository,
    PgUserRepository,
    now_utc_iso,
)
from veltrix_daemon.security.rbac import get_permissions_for_role
from veltrix_daemon.security.repositories import (
    AuditRepository,
    MembershipRepository,
    OrganizationRepository,
    SecretRepository,
    SessionRepository,
    UserRepository,
)
from veltrix_daemon.security.services import (
    AccountInactiveError,
    AuthenticationRequiredError,
    AuthService,
    CrossTenantAccessDeniedError,
    OrganizationInactiveError,
    OrganizationService,
    SecretService,
    SecurityServiceError,
    resolve_tenant_storage_dir,
)
from veltrix_daemon.security.tenant_context import (
    InvalidTenantIdError,
    tenant_transaction_boundary,
    validate_tenant_uuid,
)
from veltrix_daemon.simulation.service import SimulationService
from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseExecutor,
    DatabaseManager,
    DatabaseProvider,
    PostgresAuthConnectionManager,
    create_auth_database_provider,
    create_database_provider,
    select_database_backend,
)
from veltrix_daemon.storage.parquet import ParquetLakehouseWriter
from veltrix_daemon.storage.vault import RawVaultManager
from veltrix_daemon.verifier.service import SavingsVerificationService

logger = logging.getLogger("veltrix_daemon.api.dependencies")


def get_db_provider(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> DatabaseProvider:
    """Return the application-scoped DatabaseProvider managed by ASGI lifespan."""
    provider: DatabaseProvider | None = getattr(request.app.state, "db_provider", None)
    if provider is not None:
        return provider

    provider = create_database_provider(settings)
    provider.initialize()
    request.app.state.db_provider = provider
    request.app.state.db_backend = provider.backend
    if isinstance(provider, DatabaseManager):
        request.app.state.db = provider
    return provider


DbProviderDep = Annotated[DatabaseProvider, Depends(get_db_provider)]


def get_auth_db_provider(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> PostgresAuthConnectionManager | None:
    """Return the application-scoped PostgresAuthConnectionManager managed by ASGI lifespan."""
    auth_provider: PostgresAuthConnectionManager | None = getattr(
        request.app.state, "auth_db_provider", None
    )
    if auth_provider is not None:
        return auth_provider

    backend = select_database_backend(settings)
    if backend == DatabaseBackend.POSTGRESQL and settings.is_postgres_auth_enabled:
        auth_provider = create_auth_database_provider(settings)
        if auth_provider is not None:
            auth_provider.initialize()
            request.app.state.auth_db_provider = auth_provider
        return auth_provider
    return None


AuthDbProviderDep = Annotated[PostgresAuthConnectionManager | None, Depends(get_auth_db_provider)]


def get_db(
    db_provider: DbProviderDep,
) -> DatabaseManager:
    """Provide configured SQLite DatabaseManager singleton for existing repositories."""
    if isinstance(db_provider, DatabaseManager):
        return db_provider
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=(
            "PostgreSQL repository adapter for this feature is not yet available "
            "in current persistence tier."
        ),
    )


DbDep = Annotated[DatabaseManager, Depends(get_db)]


def get_user_repo(
    db_provider: DbProviderDep,
    auth_db: AuthDbProviderDep = None,
) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgUserRepository(db=db_provider, auth_db=auth_db)
    return UserRepository(cast(DatabaseManager, db_provider))


def get_org_repo(
    db_provider: DbProviderDep,
) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgOrganizationRepository(db=db_provider)
    return OrganizationRepository(cast(DatabaseManager, db_provider))


def get_membership_repo(
    db_provider: DbProviderDep,
) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgMembershipRepository(db=db_provider)
    return MembershipRepository(cast(DatabaseManager, db_provider))


def get_session_repo(
    db_provider: DbProviderDep,
    auth_db: AuthDbProviderDep = None,
) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgSessionRepository(auth_db=auth_db or db_provider, app_db=db_provider)
    return SessionRepository(cast(DatabaseManager, db_provider))


def get_secret_repo(db: DbDep) -> SecretRepository:
    return SecretRepository(db)


def get_audit_repo(
    db_provider: DbProviderDep,
) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgAuditRepository(db=db_provider)
    return AuditRepository(cast(DatabaseManager, db_provider))


UserRepoDep = Annotated[Any, Depends(get_user_repo)]
OrgRepoDep = Annotated[Any, Depends(get_org_repo)]
MembershipRepoDep = Annotated[Any, Depends(get_membership_repo)]
SessionRepoDep = Annotated[Any, Depends(get_session_repo)]
SecretRepoDep = Annotated[SecretRepository, Depends(get_secret_repo)]
AuditRepoDep = Annotated[Any, Depends(get_audit_repo)]


def get_auth_service(
    db_provider: DbProviderDep,
    user_repo: UserRepoDep,
    org_repo: OrgRepoDep,
    membership_repo: MembershipRepoDep,
    session_repo: SessionRepoDep,
    audit_repo: AuditRepoDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthService:
    return AuthService(
        db=db_provider,
        user_repo=user_repo,
        org_repo=org_repo,
        membership_repo=membership_repo,
        session_repo=session_repo,
        audit_repo=audit_repo,
        data_dir=settings.data_dir,
        idle_timeout_hours=settings.session_idle_hours,
        max_lifetime_hours=settings.session_max_hours,
    )


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


def get_org_service(
    db_provider: DbProviderDep,
    org_repo: OrgRepoDep,
    membership_repo: MembershipRepoDep,
    user_repo: UserRepoDep,
    session_repo: SessionRepoDep,
    audit_repo: AuditRepoDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> OrganizationService:
    return OrganizationService(
        db=db_provider,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=session_repo,
        audit_repo=audit_repo,
        base_data_dir=settings.data_dir,
    )


OrgServiceDep = Annotated[OrganizationService, Depends(get_org_service)]


def get_secret_service(
    db: DbDep,
    secret_repo: SecretRepoDep,
    audit_repo: AuditRepoDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> SecretService:
    key_manager = KeyManager(settings.master_key_secret)
    return SecretService(
        key_manager=key_manager,
        secret_repo=secret_repo,
        db=db,
        audit_repo=audit_repo,
    )


SecretServiceDep = Annotated[SecretService, Depends(get_secret_service)]


def extract_session_token(request: Request) -> str | None:
    """Extract raw session token from Bearer header or fallback cookie."""
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        return token if token else None

    cookie_token = request.cookies.get("veltrix_session")
    if cookie_token:
        token = cookie_token.strip()
        return token if token else None

    return None


async def get_current_tenant_context(
    request: Request,
    org_repo: OrgRepoDep,
    membership_repo: MembershipRepoDep,
    settings: Annotated[Settings, Depends(get_settings)],
    auth_service: Annotated[AuthService | None, Depends(get_auth_service)] = None,
    user_repo: Annotated[Any, Depends(get_user_repo)] = None,
    session_repo: Annotated[Any, Depends(get_session_repo)] = None,
    x_veltrix_org_id: Annotated[str | None, Header(alias="X-Veltrix-Org-Id")] = None,
    x_organization_id: Annotated[str | None, Header(alias="X-Organization-ID")] = None,
) -> TenantContext:
    """Resolve, authenticate, and verify the active TenantContext for the incoming request."""
    raw_token = extract_session_token(request)
    client_ip = request.client.host if request.client else "127.0.0.1"

    if not raw_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Missing session cookie or Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_hash = hash_session_token(raw_token)
    now_iso = now_utc_iso()

    user: Any = None
    active_org: Any = None
    role: Any = None
    permissions: set[Permission] = set()

    if auth_service is not None and hasattr(auth_service, "authenticate_session"):
        try:
            _session, user, active_org, role, permissions = auth_service.authenticate_session(
                raw_token, ip_address=client_ip
            )
        except AuthenticationRequiredError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        except AccountInactiveError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            ) from exc
        except (CrossTenantAccessDeniedError, OrganizationInactiveError) as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            ) from exc
    else:
        if session_repo is None or user_repo is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Authentication repositories unavailable.",
            )
        session = session_repo.get_active_session(token_hash, now_iso)
        if not session or getattr(session, "is_revoked", False):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired, revoked, or invalid.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if getattr(session, "expires_at", None):
            try:
                exp_dt = datetime.fromisoformat(session.expires_at)
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=UTC)
                if datetime.now(UTC) > exp_dt:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Session absolute lifetime exceeded.",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
            except (ValueError, TypeError):
                pass

        user = user_repo.get_by_id(session.user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account not found.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is inactive. Contact platform administrator.",
            )
        if getattr(session, "active_organization_id", None):
            active_org = org_repo.get_by_id(session.active_organization_id)

    # Resolve target organization
    header_org = x_veltrix_org_id or x_organization_id
    target_org_id: str | None = None
    if header_org:
        target_org_id = header_org.strip()
    elif active_org is not None and getattr(active_org, "id", None):
        target_org_id = active_org.id
    else:
        # Pre-tenant discovery flow
        try:
            user_orgs = org_repo.list_for_user(user.id, session_token_hash=token_hash)
        except TypeError:
            user_orgs = org_repo.list_for_user(user.id)

        if not user_orgs:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User has no organization memberships. Access denied.",
            )
        if len(user_orgs) == 1:
            target_org_id = user_orgs[0].id
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Multiple organizations available. "
                    "Please specify organization via X-Veltrix-Org-Id or X-Organization-ID header."
                ),
            )

    if target_org_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing organization context.",
        )

    if select_database_backend(settings) == DatabaseBackend.POSTGRESQL:
        try:
            target_org_id = validate_tenant_uuid(target_org_id)
        except InvalidTenantIdError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    # If target differs from active_org or role was not resolved yet
    if active_org is None or target_org_id != active_org.id or role is None:
        target_org = org_repo.get_by_id(target_org_id)
        if not target_org or target_org.status != "ACTIVE":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Organization not found.",
            )

        try:
            membership = membership_repo.get_membership(
                user.id, target_org.id, session_token_hash=token_hash
            )
        except TypeError:
            membership = membership_repo.get_membership(user.id, target_org.id)

        if not membership:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Cross-tenant access denied: user is not a member of target org.",
            )

        role = membership.role
        permissions = get_permissions_for_role(role)
        active_org = target_org

    try:
        storage_dir = resolve_tenant_storage_dir(settings.data_dir, active_org.id)
    except SecurityServiceError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    return TenantContext(
        user_id=user.id,
        organization_id=active_org.id,
        role=role,
        permissions=permissions,
        storage_dir=storage_dir,
    )


TenantContextDep = Annotated[TenantContext, Depends(get_current_tenant_context)]


async def get_tenant_db_transaction(
    request: Request,
    tenant_context: Annotated[TenantContext, Depends(get_current_tenant_context)],
    db_provider: Annotated[DatabaseProvider, Depends(get_db_provider)],
) -> AsyncIterator[DatabaseExecutor]:
    """FastAPI generator dependency providing transaction-scoped tenant database session.

    Enforces:
    1. Single unambiguous transaction owner for the duration of the tenant request.
    2. PostgreSQL transaction-local tenant context injection:
       `SELECT set_config('app.current_org_id', %s, true);`
    3. Automatic COMMIT on clean route completion (HTTP 2xx/3xx).
    4. Automatic ROLLBACK on unhandled exceptions, HTTP errors, or client cancellation.
    5. Clean context clearance with zero state leakage across connection pool checkouts.
    6. SQLite compatibility using managed_transaction without set_config.
    """
    with tenant_transaction_boundary(db_provider, tenant_context) as tx:
        yield tx


TenantTxDep = Annotated[DatabaseExecutor, Depends(get_tenant_db_transaction)]


def get_tenant_membership_repo(
    tx: TenantTxDep,
    db_provider: DbProviderDep,
) -> Any:
    """Provide MembershipRepository bound to the active request tenant transaction."""
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgMembershipRepository(db=tx)
    return MembershipRepository(cast(Any, tx))


def get_tenant_audit_repo(
    tx: TenantTxDep,
    db_provider: DbProviderDep,
) -> Any:
    """Provide AuditRepository bound to the active request tenant transaction."""
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgAuditRepository(db=tx)
    return AuditRepository(cast(Any, tx))


def get_tenant_org_repo(
    tx: TenantTxDep,
    db_provider: DbProviderDep,
) -> Any:
    """Provide OrganizationRepository bound to the active request tenant transaction."""
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgOrganizationRepository(db=tx)
    return OrganizationRepository(cast(Any, tx))


TenantMembershipRepoDep = Annotated[Any, Depends(get_tenant_membership_repo)]
TenantAuditRepoDep = Annotated[Any, Depends(get_tenant_audit_repo)]
TenantOrgRepoDep = Annotated[Any, Depends(get_tenant_org_repo)]


def get_tenant_org_service(
    tx: TenantTxDep,
    org_repo: TenantOrgRepoDep,
    membership_repo: TenantMembershipRepoDep,
    user_repo: UserRepoDep,
    session_repo: SessionRepoDep,
    audit_repo: TenantAuditRepoDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> OrganizationService:
    """Provide OrganizationService bound to the active request tenant transaction."""
    return OrganizationService(
        db=tx,
        org_repo=org_repo,
        membership_repo=membership_repo,
        user_repo=user_repo,
        session_repo=session_repo,
        audit_repo=audit_repo,
        base_data_dir=settings.data_dir,
    )


TenantOrgServiceDep = Annotated[OrganizationService, Depends(get_tenant_org_service)]


def require_permission(required_perm: Permission) -> Any:
    """Factory creating a FastAPI dependency that enforces a specific permission."""

    async def dependency(
        context: TenantContextDep,
    ) -> TenantContext:
        if required_perm not in context.permissions:
            err_msg = (
                f"Permission denied: action requires '{required_perm.value}'. "
                f"Active role is '{context.role.value}'."
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=err_msg,
            )
        return context

    return dependency


def get_raw_vault(
    settings: Annotated[Settings, Depends(get_settings)],
) -> RawVaultManager:
    """Provide application-scoped immutable RawVaultManager."""
    return RawVaultManager(data_root=settings.data_dir)


RawVaultDep = Annotated[RawVaultManager, Depends(get_raw_vault)]


def get_cloud_account_repo(db_provider: DbProviderDep) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgCloudAccountRepository(db_provider)
    return CloudAccountRepository(cast(DatabaseManager, db_provider))


def get_billing_import_repo(db_provider: DbProviderDep) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgBillingImportRepository(db_provider)
    return BillingImportRepository(cast(DatabaseManager, db_provider))


def get_quarantine_repo(db_provider: DbProviderDep) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgQuarantineRepository(db_provider)
    return QuarantineRepository(cast(DatabaseManager, db_provider))


def get_version_repo(db_provider: DbProviderDep) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgBillingImportVersionRepository(db_provider)
    return BillingImportVersionRepository(cast(DatabaseManager, db_provider))


def get_period_repo(db_provider: DbProviderDep) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgBillingPeriodRepository(db_provider)
    return BillingPeriodRepository(cast(DatabaseManager, db_provider))


def get_recon_repo(db_provider: DbProviderDep) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgReconciliationRepository(db_provider)
    return ReconciliationRepository(cast(DatabaseManager, db_provider))


def get_checkpoint_repo(db_provider: DbProviderDep) -> Any:
    if db_provider.backend == DatabaseBackend.POSTGRESQL:
        return PgIngestionCheckpointRepository(db_provider)
    return IngestionCheckpointRepository(cast(DatabaseManager, db_provider))


CloudAccountRepoDep = Annotated[Any, Depends(get_cloud_account_repo)]
BillingImportRepoDep = Annotated[Any, Depends(get_billing_import_repo)]
QuarantineRepoDep = Annotated[Any, Depends(get_quarantine_repo)]
BillingImportVersionRepoDep = Annotated[Any, Depends(get_version_repo)]
BillingPeriodRepoDep = Annotated[Any, Depends(get_period_repo)]
ReconciliationRepoDep = Annotated[Any, Depends(get_recon_repo)]
CheckpointRepoDep = Annotated[Any, Depends(get_checkpoint_repo)]


def get_lakehouse_writer(
    settings: Annotated[Settings, Depends(get_settings)],
    db_provider: DbProviderDep,
) -> ParquetLakehouseWriter:
    return ParquetLakehouseWriter(data_root=settings.data_dir, db=db_provider)


LakehouseWriterDep = Annotated[ParquetLakehouseWriter, Depends(get_lakehouse_writer)]


def get_recovery_manager(
    import_repo: BillingImportRepoDep,
    checkpoint_repo: CheckpointRepoDep,
    settings: Annotated[Settings, Depends(get_settings)],
) -> IngestionRecoveryManager:
    return IngestionRecoveryManager(
        import_repo=import_repo,
        checkpoint_repo=checkpoint_repo,
        staging_root=Path(settings.data_dir) / "organizations",
    )


RecoveryManagerDep = Annotated[IngestionRecoveryManager, Depends(get_recovery_manager)]


def get_ingestion_pipeline(
    import_repo: BillingImportRepoDep,
    quarantine_repo: QuarantineRepoDep,
    version_repo: BillingImportVersionRepoDep,
    lakehouse_writer: LakehouseWriterDep,
    period_repo: BillingPeriodRepoDep,
    recon_repo: ReconciliationRepoDep,
    raw_vault: RawVaultDep,
) -> IngestionPipeline:
    return IngestionPipeline(
        import_repo=import_repo,
        quarantine_repo=quarantine_repo,
        version_repo=version_repo,
        lakehouse_writer=lakehouse_writer,
        period_repo=period_repo,
        recon_repo=recon_repo,
        raw_vault=raw_vault,
    )


IngestionPipelineDep = Annotated[IngestionPipeline, Depends(get_ingestion_pipeline)]


def get_cloud_source_service(
    account_repo: CloudAccountRepoDep,
    secret_service: SecretServiceDep,
) -> CloudSourceService:
    return CloudSourceService(account_repo=account_repo, secret_service=secret_service)


CloudSourceServiceDep = Annotated[CloudSourceService, Depends(get_cloud_source_service)]


def get_ingestion_service(
    pipeline: IngestionPipelineDep,
    import_repo: BillingImportRepoDep,
    quarantine_repo: QuarantineRepoDep,
    version_repo: BillingImportVersionRepoDep,
    secret_service: SecretServiceDep,
    period_repo: BillingPeriodRepoDep,
    recon_repo: ReconciliationRepoDep,
    recovery_manager: RecoveryManagerDep,
    raw_vault: RawVaultDep,
) -> IngestionService:
    return IngestionService(
        pipeline=pipeline,
        import_repo=import_repo,
        quarantine_repo=quarantine_repo,
        version_repo=version_repo,
        secret_service=secret_service,
        period_repo=period_repo,
        recon_repo=recon_repo,
        recovery_manager=recovery_manager,
        raw_vault=raw_vault,
    )


IngestionServiceDep = Annotated[IngestionService, Depends(get_ingestion_service)]


def get_duckdb_manager(
    settings: Annotated[Settings, Depends(get_settings)],
) -> DuckDBConnectionManager:
    return DuckDBConnectionManager.get_instance(data_root=settings.data_dir)


DuckDBManagerDep = Annotated[DuckDBConnectionManager, Depends(get_duckdb_manager)]


def get_analytics_service(
    duckdb_mgr: DuckDBManagerDep,
    db: DbDep,
    secret_service: SecretServiceDep,
) -> AnalyticsService:
    return AnalyticsService(
        connection_manager=duckdb_mgr,
        db_manager=db,
        secret_service=secret_service,
    )


AnalyticsServiceDep = Annotated[AnalyticsService, Depends(get_analytics_service)]


def get_resource_service(
    db: DbDep,
    secret_service: SecretServiceDep,
    duckdb_mgr: DuckDBManagerDep,
) -> ResourceService:
    return ResourceService(
        db_manager=db,
        secret_service=secret_service,
        duckdb_manager=duckdb_mgr,
    )


ResourceServiceDep = Annotated[ResourceService, Depends(get_resource_service)]
ResourcesReadDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.RESOURCES_READ)),
]
ResourcesWriteDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.RESOURCES_WRITE)),
]


def get_simulation_service(
    db: DbDep,
    secret_service: SecretServiceDep,
) -> SimulationService:
    return SimulationService(
        db_manager=db,
        secret_service=secret_service,
    )


SimulationServiceDep = Annotated[SimulationService, Depends(get_simulation_service)]
SimulationsRunDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.SIMULATIONS_RUN)),
]
RecsApproveDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.RECS_APPROVE)),
]


def get_savings_service(
    db: DbDep,
) -> SavingsVerificationService:
    return SavingsVerificationService(
        db_manager=db,
    )


SavingsServiceDep = Annotated[SavingsVerificationService, Depends(get_savings_service)]
SavingsCertifyDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.SAVINGS_CERTIFY)),
]
EvidenceRecordDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.EVIDENCE_RECORD)),
]
LedgerReadDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.LEDGER_READ)),
]
AuditExportDep = Annotated[
    TenantContext,
    Depends(require_permission(Permission.AUDIT_EXPORT)),
]
