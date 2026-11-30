"""Service Layer for Cloud Sources and Ingestion with Strict Tenant Authorization.

Enforces:
- Service-layer tenant authorization via TenantContext or signed InternalWorkerContext.
- Protection against cross-tenant source, import, and manifest access.
- Secure storage of cloud account API keys in SecretService.
- Integration with IngestionPipeline and IBMCloudClient.
"""

import logging
from decimal import Decimal
from typing import Any, cast

from veltrix_daemon.ingestion.models import (
    BillingImportResponse,
    BillingImportVersion,
    BillingPeriod,
    CloudAccountCreateRequest,
    CloudAccountResponse,
    DatasetSummary,
    QuarantineRecord,
    RawArtifactResponse,
    ReconciliationReport,
)
from veltrix_daemon.ingestion.pipeline import IngestionPipeline
from veltrix_daemon.ingestion.repositories import (
    CloudAccountRepository,
)
from veltrix_daemon.ingestion.resilience import IngestionRecoveryManager
from veltrix_daemon.security.models import (
    InternalWorkerContext,
    Permission,
    TenantContext,
)
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError
from veltrix_daemon.security.services import SecretService
from veltrix_daemon.storage.vault import RawVaultManager

logger = logging.getLogger("veltrix_daemon.ingestion.services")


def enforce_tenant_context_authorization(
    organization_id: str,
    required_permission: Permission,
    worker_operation: str,
    context: TenantContext | InternalWorkerContext | None,
    secret_service: SecretService | None = None,
) -> None:
    """Enforce strict tenant authorization across human users and internal workers."""
    if context is None:
        raise AuthorizationError(
            f"Tenant authorization failed: No security context for org '{organization_id}'."
        )

    if isinstance(context, TenantContext):
        if context.organization_id != organization_id:
            raise AuthorizationError(
                f"Tenant isolation violation: context organization '{context.organization_id}' "
                f"does not match requested organization '{organization_id}'."
            )
        if required_permission not in context.permissions:
            raise AccessDeniedError(context.role, required_permission)
        return

    if isinstance(context, InternalWorkerContext):
        if context.organization_id != organization_id:
            msg = (
                f"Worker cross-tenant violation: worker org '{context.organization_id}' "
                f"does not match requested org '{organization_id}'."
            )
            raise AuthorizationError(msg)
        if secret_service is not None:
            # Cryptographic HMAC verification of worker token and capabilities
            secret_service.verify_worker_context(
                context=context,
                organization_id=organization_id,
                operation=worker_operation,
            )
        elif worker_operation not in context.allowed_operations:
            msg = f"Worker '{context.worker_id}' lacks capability '{worker_operation}'."
            raise AuthorizationError(msg)
        return

    raise AuthorizationError(f"Unsupported security context type: {type(context).__name__}")


class CloudSourceService:
    """Manages cloud provider accounts and credentials."""

    def __init__(
        self,
        account_repo: CloudAccountRepository,
        secret_service: SecretService,
    ) -> None:
        self.account_repo = account_repo
        self.secret_service = secret_service

    def create_source(
        self,
        organization_id: str,
        req: CloudAccountCreateRequest,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> CloudAccountResponse:
        """Register a new cloud account with optional encrypted API key."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.SOURCES_MANAGE,
            worker_operation="sources:manage",
            context=context,
            secret_service=self.secret_service,
        )

        account = self.account_repo.create(
            organization_id=organization_id,
            account_id=req.account_id,
            name=req.name,
            provider=req.provider,
        )

        if req.api_key:
            # Store API key in organization secret vault
            secret_name = f"cloud_source_{account.id}_apikey"
            self.secret_service.store_secret(
                organization_id=organization_id,
                secret_name=secret_name,
                plaintext=req.api_key.encode("utf-8"),
                context=context,
            )

        return CloudAccountResponse(**account.model_dump())

    def list_sources(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[CloudAccountResponse]:
        """List registered cloud accounts for an organization."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.SOURCES_MANAGE,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        accounts = self.account_repo.list_by_organization(organization_id)
        return [CloudAccountResponse(**a.model_dump()) for a in accounts]

    def get_source(
        self,
        organization_id: str,
        account_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> CloudAccountResponse | None:
        """Get cloud account details by ID."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.SOURCES_MANAGE,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        account = self.account_repo.get_by_id(organization_id, account_id)
        if not account:
            return None
        return CloudAccountResponse(**account.model_dump())

    def delete_source(
        self,
        organization_id: str,
        account_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> bool:
        """Delete cloud account and its associated stored secret."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.SOURCES_MANAGE,
            worker_operation="sources:manage",
            context=context,
            secret_service=self.secret_service,
        )
        deleted = self.account_repo.delete(organization_id, account_id)
        if deleted:
            try:
                secret_name = f"cloud_source_{account_id}_apikey"
                self.secret_service.delete_secret(organization_id, secret_name, context=context)
            except Exception as exc:
                logger.debug("No secret to delete for cloud source %s: %s", account_id, exc)
        return deleted


class IngestionService:
    """Orchestrates billing ingestion runs and query access."""

    def __init__(
        self,
        pipeline: IngestionPipeline,
        import_repo: Any,
        quarantine_repo: Any,
        version_repo: Any,
        secret_service: SecretService | None = None,
        period_repo: Any | None = None,
        recon_repo: Any | None = None,
        recovery_manager: IngestionRecoveryManager | None = None,
        raw_vault: RawVaultManager | None = None,
    ) -> None:
        self.pipeline = pipeline
        self.import_repo = import_repo
        self.quarantine_repo = quarantine_repo
        self.version_repo = version_repo
        self.secret_service = secret_service
        self.period_repo = period_repo
        self.recon_repo = recon_repo
        self.recovery_manager = recovery_manager
        self.raw_vault = raw_vault or getattr(pipeline, "raw_vault", None)

    def run_import(
        self,
        organization_id: str,
        filename: str,
        raw_payload: bytes,
        cloud_account_id: str | None = None,
        expected_invoice_total: Decimal | None = None,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> BillingImportResponse:
        """Execute billing file ingestion enforcing tenant authorization."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.SOURCES_IMPORT,
            worker_operation="sources:import",
            context=context,
            secret_service=self.secret_service,
        )

        job = self.pipeline.run_pipeline(
            organization_id=organization_id,
            filename=filename,
            raw_payload=raw_payload,
            cloud_account_id=cloud_account_id,
            expected_invoice_total=expected_invoice_total,
        )
        return BillingImportResponse(**job.model_dump())

    def get_import(
        self,
        organization_id: str,
        import_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> BillingImportResponse | None:
        """Get import job status."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        job = self.import_repo.get_by_id(organization_id, import_id)
        if not job:
            return None
        return BillingImportResponse(**job.model_dump())

    def list_imports(
        self,
        organization_id: str,
        limit: int = 50,
        offset: int = 0,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[BillingImportResponse]:
        """List ingestion jobs for an organization."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        jobs = self.import_repo.list_by_organization(organization_id, limit, offset)
        return [BillingImportResponse(**j.model_dump()) for j in jobs]

    def get_manifest(
        self,
        organization_id: str,
        import_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> BillingImportVersion | None:
        """Retrieve cryptographic evidence manifest for an import."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        return cast(
            BillingImportVersion | None,
            self.version_repo.get_latest_by_import(organization_id, import_id),
        )

    def get_raw_artifact_metadata(
        self,
        organization_id: str,
        import_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> RawArtifactResponse | None:
        """Retrieve raw vault artifact provenance and metadata."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        job = self.get_import(organization_id, import_id, context=context)
        if not job or not job.raw_object_key:
            return None

        return RawArtifactResponse(
            import_id=job.id,
            organization_id=job.organization_id,
            file_name=job.file_name,
            file_sha256=job.file_sha256,
            raw_object_key=job.raw_object_key,
            raw_byte_size=job.raw_byte_size,
            status=job.status,
            created_at=job.created_at,
        )

    def read_raw_artifact(
        self,
        organization_id: str,
        import_id: str,
        decompress: bool = True,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> bytes | None:
        """Read original raw payload from immutable vault."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        job = self.get_import(organization_id, import_id, context=context)
        if not job or not job.raw_object_key or not self.raw_vault:
            return None

        return self.raw_vault.read_raw_artifact(
            organization_id=organization_id,
            object_key=job.raw_object_key,
            decompress=decompress,
        )

    def list_datasets(
        self,
        organization_id: str,
        limit: int = 50,
        offset: int = 0,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[DatasetSummary]:
        """List published Lakehouse datasets for an organization."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        if hasattr(self.import_repo, "list_datasets"):
            return self.import_repo.list_datasets(organization_id, limit=limit, offset=offset)  # type: ignore[no-any-return]
        return []

    def get_dataset(
        self,
        organization_id: str,
        dataset_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> BillingImportVersion | None:
        """Inspect published dataset manifest by import or dataset ID."""
        return self.get_manifest(organization_id, dataset_id, context=context)

    def list_quarantined_records(
        self,
        organization_id: str,
        import_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[QuarantineRecord]:
        """Retrieve quarantined rows for an import."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        return cast(
            list[QuarantineRecord],
            self.quarantine_repo.list_by_import(organization_id, import_id),
        )

    def close_billing_period(
        self,
        organization_id: str,
        period_key: str,
        closed_by: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> BillingPeriod:
        """Formally close a billing period, locking it against in-place restatements."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.SOURCES_MANAGE,
            worker_operation="sources:manage",
            context=context,
            secret_service=self.secret_service,
        )
        if not self.period_repo:
            raise RuntimeError("BillingPeriodRepository is not configured.")
        return cast(
            BillingPeriod,
            self.period_repo.close_period(organization_id, period_key, closed_by),
        )

    def reopen_billing_period(
        self,
        organization_id: str,
        period_key: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> BillingPeriod:
        """Reopen a previously closed billing period."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.SOURCES_MANAGE,
            worker_operation="sources:manage",
            context=context,
            secret_service=self.secret_service,
        )
        if not self.period_repo:
            raise RuntimeError("BillingPeriodRepository is not configured.")
        return cast(
            BillingPeriod,
            self.period_repo.reopen_period(organization_id, period_key),
        )

    def list_billing_periods(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[BillingPeriod]:
        """List tracked billing periods and closed states."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        if not self.period_repo:
            return []
        return cast(list[BillingPeriod], self.period_repo.list_periods(organization_id))

    def get_reconciliation_report(
        self,
        organization_id: str,
        report_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> ReconciliationReport | None:
        """Retrieve delta reconciliation report by ID."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        if not self.recon_repo:
            return None
        return cast(
            ReconciliationReport | None,
            self.recon_repo.get_by_id(organization_id, report_id),
        )

    def list_reconciliation_reports(
        self,
        organization_id: str,
        period_key: str | None = None,
        limit: int = 50,
        offset: int = 0,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[ReconciliationReport]:
        """List delta reconciliation reports."""
        enforce_tenant_context_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="sources:read",
            context=context,
            secret_service=self.secret_service,
        )
        if not self.recon_repo:
            return []
        if period_key:
            return cast(
                list[ReconciliationReport],
                self.recon_repo.list_by_period(organization_id, period_key),
            )
        return cast(
            list[ReconciliationReport],
            self.recon_repo.list_by_organization(organization_id, limit, offset),
        )

    def recover_interrupted_jobs(
        self,
        organization_id: str | None = None,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[BillingImportResponse]:
        """Execute crash recovery scan to mark abandoned in-flight jobs as FAILED."""
        if organization_id:
            enforce_tenant_context_authorization(
                organization_id=organization_id,
                required_permission=Permission.SOURCES_MANAGE,
                worker_operation="sources:manage",
                context=context,
                secret_service=self.secret_service,
            )
        if not self.recovery_manager:
            return []
        recovered = self.recovery_manager.recover_interrupted_imports(organization_id)
        return [BillingImportResponse(**job.model_dump()) for job in recovered]
