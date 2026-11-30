"""Billing Data Ingestion and Lakehouse Ingress Routes."""

import json
import logging
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    UploadFile,
    status,
)

from veltrix_daemon.api.dependencies import (
    IngestionServiceDep,
    require_permission,
)
from veltrix_daemon.config import Settings, get_settings
from veltrix_daemon.ingestion.models import (
    BillingImportResponse,
    BillingPeriod,
    DatasetSummary,
    QuarantineRecord,
    RawArtifactResponse,
    ReconciliationReport,
)
from veltrix_daemon.ingestion.pipeline import (
    DuplicateImportCancelledError,
    PathTraversalError,
    PayloadLimitExceededError,
    PipelineError,
    QuarantineThresholdExceededError,
    ZipBombDetectedError,
)
from veltrix_daemon.ingestion.reconciliation import (
    ClosedBillingPeriodError,
    FinancialConservationError,
)
from veltrix_daemon.ingestion.resilience import (
    ConcurrentIngestionConflictError,
)
from veltrix_daemon.security.models import Permission, TenantContext

logger = logging.getLogger("veltrix_daemon.routes.ingestion")

router = APIRouter(prefix="/api/v1/organizations", tags=["Ingestion"])

SourcesImportDep = Annotated[TenantContext, Depends(require_permission(Permission.SOURCES_IMPORT))]
SourcesManageDep = Annotated[TenantContext, Depends(require_permission(Permission.SOURCES_MANAGE))]
CostsReadDep = Annotated[TenantContext, Depends(require_permission(Permission.COSTS_READ))]


@router.post(
    "/{org_id}/ingest/upload",
    response_model=BillingImportResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_billing_file(
    org_id: str,
    context: SourcesImportDep,
    ingestion_service: IngestionServiceDep,
    file: Annotated[UploadFile, File(...)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> BillingImportResponse:
    """Upload and ingest a billing dataset (FOCUS 1.2, FOCUS 1.0, or IBM Native CSV/Gzip)."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    filename = file.filename or "upload.csv"
    max_bytes = max(1, settings.max_body_size_mb) * 1024 * 1024
    chunks: list[bytes] = []
    total_read = 0
    try:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > max_bytes:
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=(
                        f"Uploaded payload exceeds configured {settings.max_body_size_mb} MB limit."
                    ),
                )
            chunks.append(chunk)
        raw_payload = b"".join(chunks)
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Failed to read uploaded billing file '%s': %s", filename, exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Failed to read uploaded file.",
        ) from exc

    try:
        return ingestion_service.run_import(
            organization_id=org_id,
            filename=filename,
            raw_payload=raw_payload,
            context=context,
        )
    except PathTraversalError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PayloadLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc)
        ) from exc
    except ZipBombDetectedError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc)
        ) from exc
    except DuplicateImportCancelledError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ClosedBillingPeriodError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ConcurrentIngestionConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except FinancialConservationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except QuarantineThresholdExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except PipelineError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/{org_id}/ingest/jobs", response_model=list[BillingImportResponse])
async def list_ingestion_jobs(
    org_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[BillingImportResponse]:
    """List historical billing ingestion jobs for an organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.list_imports(org_id, limit=limit, offset=offset, context=context)


@router.get("/{org_id}/ingest/jobs/{job_id}", response_model=BillingImportResponse)
async def get_ingestion_job(
    org_id: str,
    job_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
) -> BillingImportResponse:
    """Retrieve status and metadata of an ingestion job."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    job = ingestion_service.get_import(org_id, job_id, context=context)
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Ingestion job '{job_id}' not found.",
        )
    return job


@router.get("/{org_id}/ingest/jobs/{job_id}/manifest", response_model=dict[str, Any])
async def get_ingestion_manifest(
    org_id: str,
    job_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
) -> dict[str, Any]:
    """Retrieve signed cryptographic manifest for a completed ingestion job."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    version = ingestion_service.get_manifest(org_id, job_id, context=context)
    if not version:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Manifest for ingestion job '{job_id}' not found.",
        )
    return json.loads(version.manifest_json)  # type: ignore[no-any-return]


@router.get("/{org_id}/ingest/jobs/{job_id}/quarantine", response_model=list[QuarantineRecord])
async def list_quarantined_records(
    org_id: str,
    job_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
) -> list[QuarantineRecord]:
    """List quarantined malformed records for an ingestion job."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.list_quarantined_records(org_id, job_id, context=context)


@router.get("/{org_id}/ingest/jobs/{job_id}/raw", response_model=RawArtifactResponse)
async def get_raw_artifact_provenance(
    org_id: str,
    job_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
) -> RawArtifactResponse:
    """Retrieve immutable raw vault artifact provenance and metadata."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    raw_art = ingestion_service.get_raw_artifact_metadata(org_id, job_id, context=context)
    if not raw_art:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Raw vault artifact for ingestion job '{job_id}' not found.",
        )
    return raw_art


@router.get("/{org_id}/ingest/datasets", response_model=list[DatasetSummary])
async def list_published_datasets(
    org_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[DatasetSummary]:
    """List published Lakehouse datasets for an organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.list_datasets(org_id, limit=limit, offset=offset, context=context)


@router.get("/{org_id}/ingest/datasets/{dataset_id}", response_model=dict[str, Any])
async def get_dataset_details(
    org_id: str,
    dataset_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
) -> dict[str, Any]:
    """Retrieve published dataset manifest by import or dataset ID."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    version = ingestion_service.get_dataset(org_id, dataset_id, context=context)
    if not version:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Dataset manifest for '{dataset_id}' not found.",
        )
    return json.loads(version.manifest_json)  # type: ignore[no-any-return]


# --- Billing Periods Governance Routes ---


@router.get("/{org_id}/ingest/periods", response_model=list[BillingPeriod])
async def list_billing_periods(
    org_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
) -> list[BillingPeriod]:
    """List tracked billing periods and their closure status."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.list_billing_periods(org_id, context=context)


@router.post("/{org_id}/ingest/periods/{period_key}/close", response_model=BillingPeriod)
async def close_billing_period(
    org_id: str,
    period_key: str,
    context: SourcesManageDep,
    ingestion_service: IngestionServiceDep,
) -> BillingPeriod:
    """Close a billing period, prohibiting in-place restatements."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.close_billing_period(
        organization_id=org_id,
        period_key=period_key,
        closed_by=context.user_id,
        context=context,
    )


@router.post("/{org_id}/ingest/periods/{period_key}/reopen", response_model=BillingPeriod)
async def reopen_billing_period(
    org_id: str,
    period_key: str,
    context: SourcesManageDep,
    ingestion_service: IngestionServiceDep,
) -> BillingPeriod:
    """Reopen a previously closed billing period."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.reopen_billing_period(
        organization_id=org_id,
        period_key=period_key,
        context=context,
    )


# --- Reconciliation Reports Routes ---


@router.get("/{org_id}/ingest/reconciliations", response_model=list[ReconciliationReport])
async def list_reconciliations(
    org_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
    period_key: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[ReconciliationReport]:
    """List delta reconciliation reports for an organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.list_reconciliation_reports(
        organization_id=org_id,
        period_key=period_key,
        limit=limit,
        offset=offset,
        context=context,
    )


@router.get(
    "/{org_id}/ingest/reconciliations/{report_id}",
    response_model=ReconciliationReport,
)
async def get_reconciliation_report(
    org_id: str,
    report_id: str,
    context: CostsReadDep,
    ingestion_service: IngestionServiceDep,
) -> ReconciliationReport:
    """Retrieve detailed delta reconciliation report by ID."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    report = ingestion_service.get_reconciliation_report(org_id, report_id, context=context)
    if not report:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Reconciliation report '{report_id}' not found.",
        )
    return report


# --- Ingestion Crash Recovery Route ---


@router.post("/{org_id}/ingest/recovery", response_model=list[BillingImportResponse])
async def trigger_ingestion_recovery(
    org_id: str,
    context: SourcesManageDep,
    ingestion_service: IngestionServiceDep,
) -> list[BillingImportResponse]:
    """Trigger crash recovery to fail and clean up interrupted in-flight jobs."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return ingestion_service.recover_interrupted_jobs(organization_id=org_id, context=context)
