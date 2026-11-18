"""REST API endpoints for Scientific Savings Verification and Cryptographic Ledger (MS-09)."""

from typing import Any

from fastapi import APIRouter, HTTPException, status

from veltrix_daemon.api.dependencies import (
    AuditExportDep,
    EvidenceRecordDep,
    LedgerReadDep,
    SavingsCertifyDep,
    SavingsServiceDep,
)
from veltrix_daemon.security.models import Permission
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError
from veltrix_daemon.verifier.models import (
    BaselineCreateRequest,
    BaselineFreezeRequest,
    FinancialBridgeDTO,
    ImplementationEventRequest,
    LedgerCheckpointDTO,
    LedgerEventDTO,
    LedgerReplayAuditResult,
    SavingsVerificationRequest,
    SavingsVerificationResponse,
)
from veltrix_daemon.verifier.service import enforce_savings_authorization

savings_router = APIRouter(
    prefix="/api/v1/organizations/{org_id}/savings",
    tags=["Savings Verification & Cryptographic Ledger"],
)


@savings_router.post(
    "/baselines",
    status_code=status.HTTP_201_CREATED,
    summary="Create savings baseline",
)
def create_baseline(
    org_id: str,
    request: BaselineCreateRequest,
    tenant_context: EvidenceRecordDep,
    service: SavingsServiceDep,
) -> dict[str, str]:
    """Registers an accumulating baseline anchor for an optimization."""
    try:
        baseline_id = service.create_baseline(tenant_context, org_id, request)
        return {"baseline_id": baseline_id, "status": "ACCUMULATING"}
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@savings_router.post(
    "/baselines/{baseline_id}/freeze",
    status_code=status.HTTP_200_OK,
    summary="Freeze savings baseline",
)
def freeze_baseline(
    org_id: str,
    baseline_id: str,
    request: BaselineFreezeRequest,
    tenant_context: EvidenceRecordDep,
    service: SavingsServiceDep,
) -> dict[str, str]:
    """Freezes an accumulating baseline into an immutable baseline version."""
    try:
        version_id = service.freeze_baseline(tenant_context, org_id, baseline_id, request)
        return {"baseline_id": baseline_id, "baseline_version_id": version_id, "status": "FROZEN"}
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@savings_router.post(
    "/implementations",
    status_code=status.HTTP_201_CREATED,
    summary="Record optimization implementation proof",
)
def record_implementation(
    org_id: str,
    request: ImplementationEventRequest,
    tenant_context: EvidenceRecordDep,
    service: SavingsServiceDep,
) -> dict[str, str]:
    """Records audit confirmation of an infrastructure change."""
    try:
        event_id = service.record_implementation_event(tenant_context, org_id, request)
        return {"implementation_event_id": event_id, "status": "CONFIRMED"}
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@savings_router.post(
    "/verifications",
    response_model=SavingsVerificationResponse,
    status_code=status.HTTP_200_OK,
    summary="Run savings verification",
)
def run_verification(
    org_id: str,
    request: SavingsVerificationRequest,
    tenant_context: SavingsCertifyDep,
    service: SavingsServiceDep,
) -> SavingsVerificationResponse:
    """Executes scientific econometric verification and records to the cryptographic ledger."""
    try:
        return service.verify_savings(tenant_context, org_id, request)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e


@savings_router.get(
    "/verifications",
    response_model=list[SavingsVerificationResponse],
    summary="List organization savings verifications",
)
def list_verifications(
    org_id: str,
    tenant_context: LedgerReadDep,
    service: SavingsServiceDep,
    limit: int = 50,
    offset: int = 0,
) -> list[SavingsVerificationResponse]:
    """Retrieves persisted savings verification certificates for the authenticated organization."""
    try:
        return service.list_verifications(tenant_context, org_id, limit=limit, offset=offset)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@savings_router.get(
    "/verifications/{verification_id}",
    summary="Get verification certificate",
)
def get_verification(
    org_id: str,
    verification_id: str,
    tenant_context: LedgerReadDep,
    service: SavingsServiceDep,
) -> dict[str, Any]:
    """Retrieves authoritative verification record by ID."""
    try:
        enforce_savings_authorization(tenant_context, org_id, Permission.LEDGER_READ)
        with service.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, organization_id, recommendation_id, verification_status,
                       evidence_grade, savings_classification, primary_attribution_method,
                       currency, counterfactual_spend_micros, observed_spend_micros,
                       gross_efficiency_savings_micros, verified_cash_savings_micros,
                       cost_avoidance_micros, commitment_protected_savings_micros,
                       payback_period_months, economic_roi_12m_percent,
                       all_guardrails_passed, manifest_sha256, is_synthetic, created_at
                FROM savings_verifications
                WHERE id = ? AND organization_id = ?
                """,
                (verification_id, org_id),
            )
            row = cursor.fetchone()
            if not row:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=(
                        f"Verification '{verification_id}' not found for organization '{org_id}'"
                    ),
                )

        return dict(row)
    except HTTPException:
        raise
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@savings_router.get(
    "/verifications/{verification_id}/bridge",
    response_model=FinancialBridgeDTO,
    summary="Get financial reconciliation bridge for verification",
)
def get_verification_bridge(
    org_id: str,
    verification_id: str,
    tenant_context: LedgerReadDep,
    service: SavingsServiceDep,
) -> FinancialBridgeDTO:
    """Retrieves authoritative 16-component financial bridge for verification."""
    try:
        bridge = service.get_financial_bridge(tenant_context, org_id, verification_id)
        if not bridge:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Financial bridge not found for verification '{verification_id}'",
            )
        return bridge
    except HTTPException:
        raise
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@savings_router.get(
    "/ledger/events",
    response_model=list[LedgerEventDTO],
    summary="List cryptographic ledger events",
)
def list_ledger_events(
    org_id: str,
    tenant_context: LedgerReadDep,
    service: SavingsServiceDep,
) -> list[LedgerEventDTO]:
    """Retrieves append-only cryptographic ledger sequence for the organization."""
    try:
        enforce_savings_authorization(tenant_context, org_id, Permission.LEDGER_READ)
        with service.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT ledger_sequence, organization_id, event_id, event_type,
                       related_verification_id, related_recommendation_id,
                       occurred_at_utc, canonical_payload_json, canonical_payload_hash,
                       previous_event_hash, current_event_hash, hash_algorithm,
                       canonicalization_version, is_synthetic
                FROM savings_ledger_events
                WHERE organization_id = ?
                ORDER BY ledger_sequence ASC
                """,
                (org_id,),
            )
            rows = cursor.fetchall()

        return [
            LedgerEventDTO(
                ledger_sequence=r["ledger_sequence"],
                organization_id=r["organization_id"],
                event_id=r["event_id"],
                event_type=r["event_type"],
                related_verification_id=r["related_verification_id"],
                related_recommendation_id=r["related_recommendation_id"],
                occurred_at_utc=r["occurred_at_utc"],
                canonical_payload_json=r["canonical_payload_json"],
                canonical_payload_hash=r["canonical_payload_hash"],
                previous_event_hash=r["previous_event_hash"],
                current_event_hash=r["current_event_hash"],
                hash_algorithm=r["hash_algorithm"],
                canonicalization_version=r["canonicalization_version"],
                is_synthetic=bool(r["is_synthetic"]),
            )
            for r in rows
        ]
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@savings_router.post(
    "/ledger/verify",
    response_model=LedgerReplayAuditResult,
    summary="Verify cryptographic hash chain integrity",
)
def verify_ledger(
    org_id: str,
    tenant_context: LedgerReadDep,
    service: SavingsServiceDep,
) -> LedgerReplayAuditResult:
    """Performs an independent mathematical hash chain verification over the ledger."""
    try:
        enforce_savings_authorization(tenant_context, org_id, Permission.LEDGER_READ)
        return service.audit_ledger(tenant_context, org_id)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@savings_router.post(
    "/ledger/checkpoints",
    response_model=LedgerCheckpointDTO,
    status_code=status.HTTP_201_CREATED,
    summary="Create signed ledger checkpoint",
)
def create_checkpoint(
    org_id: str,
    tenant_context: AuditExportDep,
    service: SavingsServiceDep,
) -> LedgerCheckpointDTO:
    """Anchors current ledger state with a detached Ed25519 digital signature."""
    try:
        enforce_savings_authorization(tenant_context, org_id, Permission.AUDIT_EXPORT)
        return service.create_ledger_checkpoint(tenant_context, org_id)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e
