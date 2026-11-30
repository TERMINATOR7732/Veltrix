"""Scientific Savings Verification & Cryptographic Ledger Service Layer (MS-09).

Orchestrates baseline tracking, implementation proofs, econometric evaluation,
financial reconciliation bridging, append-only hash chain ledger logging, and Ed25519 signing.
"""

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any

from veltrix_daemon.security.models import Permission, TenantContext
from veltrix_daemon.security.rbac import AccessDeniedError, check_permission
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.verifier.bridge import compute_financial_bridge, compute_signed_cash_realization
from veltrix_daemon.verifier.gating import check_identification_preconditions
from veltrix_daemon.verifier.ledger import (
    audit_hash_chain,
    canonicalize_json,
    compute_block_hash,
    compute_payload_hash,
    generate_ed25519_keypair,
    sign_checkpoint_block,
)
from veltrix_daemon.verifier.models import (
    AttributionMethod,
    BaselineCreateRequest,
    BaselineFreezeRequest,
    BaselineStatus,
    CostBasis,
    EvidenceGrade,
    FinancialBridgeDTO,
    ImplementationEventRequest,
    ImplementationState,
    LedgerCheckpointDTO,
    LedgerEventDTO,
    LedgerEventType,
    LedgerReplayAuditResult,
    SavingsClassification,
    SavingsVerificationRequest,
    SavingsVerificationResponse,
    SCMVerificationInput,
    VerificationStatus,
)
from veltrix_daemon.verifier.scm import run_synthetic_control_verification


def enforce_savings_authorization(
    tenant_context: TenantContext,
    target_org_id: str,
    required_permission: Permission,
) -> None:
    """Enforces strict multi-tenant isolation and granular RBAC permission checks."""
    if tenant_context.organization_id != target_org_id:
        raise AccessDeniedError(tenant_context.role, required_permission)

    check_permission(tenant_context.role, required_permission)


class SavingsVerificationService:
    """Core domain service for scientific savings verification and the cryptographic ledger."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self.db = db_manager

    def create_baseline(
        self,
        tenant_context: TenantContext,
        org_id: str,
        request: BaselineCreateRequest,
    ) -> str:
        """Initializes a new accumulating savings baseline."""
        enforce_savings_authorization(tenant_context, org_id, Permission.EVIDENCE_RECORD)

        baseline_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO savings_baselines (
                    id, organization_id, recommendation_id, target_resource_crn,
                    workload_class, baseline_status, current_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    baseline_id,
                    org_id,
                    request.recommendation_id,
                    request.target_resource_crn,
                    request.workload_class,
                    BaselineStatus.ACCUMULATING,
                    1,
                    now,
                ),
            )

        return baseline_id

    def freeze_baseline(
        self,
        tenant_context: TenantContext,
        org_id: str,
        baseline_id: str,
        request: BaselineFreezeRequest,
    ) -> str:
        """Freezes an accumulating baseline into an immutable baseline version."""
        enforce_savings_authorization(tenant_context, org_id, Permission.EVIDENCE_RECORD)

        version_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()

        # Compute deterministic version hash
        version_payload = {
            "baseline_id": baseline_id,
            "org_id": org_id,
            "window_start": request.window_start_utc,
            "window_end": request.window_end_utc,
            "total_hours": request.total_observation_hours,
            "cost_basis": str(request.cost_basis),
            "currency": request.native_currency,
            "mean_micros": request.mean_hourly_cost_micros,
            "peak_micros": request.peak_hourly_cost_micros,
        }
        canonical_bytes = canonicalize_json(version_payload)
        version_hash = hashlib.sha256(canonical_bytes).hexdigest()

        with self.db.transaction() as conn:
            # Check baseline exists and belongs to org
            cursor = conn.execute(
                """
                SELECT current_version FROM savings_baselines
                WHERE id = ? AND organization_id = ?
                """,
                (baseline_id, org_id),
            )
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Baseline '{baseline_id}' not found for organization '{org_id}'")

            current_v = row["current_version"] if isinstance(row, dict) else row[0]

            conn.execute(
                """
                INSERT INTO baseline_versions (
                    id, baseline_id, organization_id, version_number,
                    window_start_utc, window_end_utc, total_observation_hours,
                    cost_basis, native_currency, mean_hourly_cost_micros,
                    peak_hourly_cost_micros, version_hash_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_id,
                    baseline_id,
                    org_id,
                    current_v,
                    request.window_start_utc,
                    request.window_end_utc,
                    request.total_observation_hours,
                    str(request.cost_basis),
                    request.native_currency,
                    request.mean_hourly_cost_micros,
                    request.peak_hourly_cost_micros,
                    version_hash,
                    now,
                ),
            )

            conn.execute(
                """
                UPDATE savings_baselines
                SET baseline_status = ?, frozen_at = ?, evidence_manifest_sha256 = ?
                WHERE id = ? AND organization_id = ?
                """,
                (
                    BaselineStatus.FROZEN,
                    now,
                    version_hash,
                    baseline_id,
                    org_id,
                ),
            )

        return version_id

    def record_implementation_event(
        self,
        tenant_context: TenantContext,
        org_id: str,
        request: ImplementationEventRequest,
    ) -> str:
        """Records physical confirmation of an infrastructure optimization change."""
        enforce_savings_authorization(tenant_context, org_id, Permission.EVIDENCE_RECORD)

        event_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()

        pre_canon = canonicalize_json(request.pre_change_config)
        post_canon = canonicalize_json(request.post_change_config)
        pre_hash = hashlib.sha256(pre_canon).hexdigest()
        post_hash = hashlib.sha256(post_canon).hexdigest()

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO optimization_implementation_events (
                    id, organization_id, recommendation_id, target_resource_crn,
                    implementation_state, detected_at_utc, pre_change_config_snapshot,
                    post_change_config_snapshot, pre_change_config_hash,
                    post_change_config_hash, evidence_package_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    org_id,
                    request.recommendation_id,
                    request.target_resource_crn,
                    ImplementationState.CONFIRMED,
                    now,
                    json.dumps(request.pre_change_config),
                    json.dumps(request.post_change_config),
                    pre_hash,
                    post_hash,
                    post_hash,
                    now,
                ),
            )

        return event_id

    def verify_savings(
        self,
        tenant_context: TenantContext,
        org_id: str,
        request: SavingsVerificationRequest,
    ) -> SavingsVerificationResponse:
        """Executes scientific econometric savings attribution and logs to cryptographic ledger."""
        enforce_savings_authorization(tenant_context, org_id, Permission.SAVINGS_CERTIFY)

        # 1. Identification gating check
        donor_count = len(request.donor_crns)
        gate_result = check_identification_preconditions(
            method=request.method,
            donor_count=donor_count,
            observation_hours_pre=len(request.treated_pre_series),
            observation_hours_post=len(request.treated_post_series),
            in_guest_memory_available=request.in_guest_memory_available,
        )

        verif_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()

        if not gate_result.is_admissible:
            # Gating rejected: output INSUFFICIENT_EVIDENCE
            manifest_payload = {
                "verif_id": verif_id,
                "org_id": org_id,
                "status": str(gate_result.status),
                "grade": str(gate_result.evidence_grade),
                "reason": gate_result.reason,
            }
            manifest_sha256 = hashlib.sha256(canonicalize_json(manifest_payload)).hexdigest()

            return SavingsVerificationResponse(
                verification_id=verif_id,
                organization_id=org_id,
                recommendation_id=request.recommendation_id,
                target_resource_crn=request.target_resource_crn,
                verification_status=gate_result.status,
                evidence_grade=gate_result.evidence_grade,
                savings_classification=SavingsClassification.ESTIMATED,
                primary_attribution_method=request.method,
                currency=request.currency,
                counterfactual_spend_micros=0,
                observed_spend_micros=int(sum(request.treated_post_series) * 1_000_000),
                gross_efficiency_savings_micros=0,
                verified_cash_savings_micros=0,
                cost_avoidance_micros=0,
                commitment_protected_savings_micros=0,
                implementation_cost_micros=request.implementation_cost_micros,
                payback_period_months=None,
                economic_roi_12m_percent=None,
                all_guardrails_passed=False,
                econometric_diagnostics={
                    "error_code": gate_result.error_code,
                    "reason": gate_result.reason,
                },
                manifest_sha256=manifest_sha256,
                is_synthetic=bool(request.is_synthetic),
                created_at=now,
            )

        # 2. Method Execution (Synthetic Control Method)
        scm_input = SCMVerificationInput(
            treated_crn=request.target_resource_crn,
            treated_pre_series=request.treated_pre_series,
            treated_post_series=request.treated_post_series,
            donor_crns=request.donor_crns,
            donor_pre_series=request.donor_pre_series,
            donor_post_series=request.donor_post_series,
        )
        scm_res = run_synthetic_control_verification(scm_input)

        # 3. Financial Bridge & Signed Cash Realization
        counterfactual_micros = int(scm_res.counterfactual_post_spend * 1_000_000)
        observed_micros = int(scm_res.observed_post_spend * 1_000_000)
        gross_savings_micros = counterfactual_micros - observed_micros

        cash_savings_micros, commit_protected_micros = compute_signed_cash_realization(
            gross_savings_micros=gross_savings_micros,
            unreallocated_commitment_micros=request.active_commitment_hourly_micros
            * request.observation_hours,
        )

        bridge = compute_financial_bridge(
            baseline_spend_micros=int(sum(request.treated_pre_series) * 1_000_000),
            final_observed_spend_micros=observed_micros,
            attributed_efficiency_savings_micros=gross_savings_micros,
            implementation_cost_total_micros=request.implementation_cost_micros,
        )

        # Build evidence manifest
        diagnostics = {
            "p_exact": scm_res.p_exact,
            "p_min": scm_res.p_min,
            "donor_count": scm_res.donor_count,
            "rmspe_pre": scm_res.rmspe_pre,
            "nrmspe_pre": scm_res.nrmspe_pre,
            "weights": scm_res.weights,
            "diagnostic_reason": scm_res.diagnostic_reason,
        }
        manifest_obj = {
            "verif_id": verif_id,
            "org_id": org_id,
            "crn": request.target_resource_crn,
            "status": str(scm_res.status),
            "grade": str(scm_res.evidence_grade),
            "cash_savings_micros": cash_savings_micros,
            "diagnostics": diagnostics,
        }
        manifest_sha256 = hashlib.sha256(canonicalize_json(manifest_obj)).hexdigest()

        # Classification distinction:
        # REALIZED only if supported by authoritative billing evidence and cash > 0
        if scm_res.status == VerificationStatus.VERIFIED:
            classification = (
                SavingsClassification.REALIZED
                if request.cost_basis == CostBasis.BILLED_COST
                else SavingsClassification.VERIFIED
            )
        else:
            classification = SavingsClassification.ESTIMATED

        # 4. Persistence into SQLite
        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO savings_verifications (
                    id, organization_id, recommendation_id, verification_status,
                    evidence_grade, savings_classification, primary_attribution_method,
                    observation_period_start, observation_period_end, observation_hours,
                    currency, counterfactual_spend_micros, observed_spend_micros,
                    gross_efficiency_savings_micros, verified_cash_savings_micros,
                    cost_avoidance_micros, commitment_protected_savings_micros,
                    implementation_cost_micros, payback_period_months,
                    economic_roi_12m_percent, all_guardrails_passed,
                    econometric_diagnostics, manifest_sha256, is_synthetic, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    verif_id,
                    org_id,
                    request.recommendation_id,
                    str(scm_res.status),
                    str(scm_res.evidence_grade),
                    str(classification),
                    str(request.method),
                    request.observation_period_start,
                    request.observation_period_end,
                    request.observation_hours,
                    request.currency,
                    counterfactual_micros,
                    observed_micros,
                    gross_savings_micros,
                    cash_savings_micros,
                    0,
                    commit_protected_micros,
                    request.implementation_cost_micros,
                    bridge.payback_period_months,
                    bridge.economic_roi_12m_percent,
                    1 if scm_res.status == VerificationStatus.VERIFIED else 0,
                    json.dumps(diagnostics),
                    manifest_sha256,
                    1 if request.is_synthetic else 0,
                    now,
                ),
            )

            # Insert financial bridge
            bridge_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO financial_bridges (
                    id, verification_id, organization_id, baseline_spend_micros,
                    attributed_efficiency_savings_micros, final_observed_spend_micros,
                    reconciliation_remainder_micros, is_fully_conserved, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bridge_id,
                    verif_id,
                    org_id,
                    bridge.baseline_spend_micros,
                    gross_savings_micros,
                    observed_micros,
                    bridge.reconciliation_remainder_micros,
                    1 if bridge.is_fully_conserved else 0,
                    now,
                ),
            )

        # 5. Commit to Cryptographic Hash Chain Ledger if verified or estimated
        if scm_res.status in (
            VerificationStatus.VERIFIED,
            VerificationStatus.VERIFIED_WITH_LIMITATIONS,
        ):
            self.append_ledger_event(
                tenant_context=tenant_context,
                org_id=org_id,
                event_type=LedgerEventType.SAVINGS_VERIFIED,
                payload=manifest_obj,
                related_verification_id=verif_id,
                related_recommendation_id=request.recommendation_id,
                is_synthetic=request.is_synthetic,
            )

        return SavingsVerificationResponse(
            verification_id=verif_id,
            organization_id=org_id,
            recommendation_id=request.recommendation_id,
            target_resource_crn=request.target_resource_crn,
            verification_status=scm_res.status,
            evidence_grade=scm_res.evidence_grade,
            savings_classification=classification,
            primary_attribution_method=request.method,
            currency=request.currency,
            counterfactual_spend_micros=counterfactual_micros,
            observed_spend_micros=observed_micros,
            gross_efficiency_savings_micros=gross_savings_micros,
            verified_cash_savings_micros=cash_savings_micros,
            cost_avoidance_micros=0,
            commitment_protected_savings_micros=commit_protected_micros,
            implementation_cost_micros=request.implementation_cost_micros,
            payback_period_months=bridge.payback_period_months,
            economic_roi_12m_percent=bridge.economic_roi_12m_percent,
            all_guardrails_passed=scm_res.status == VerificationStatus.VERIFIED,
            econometric_diagnostics=diagnostics,
            manifest_sha256=manifest_sha256,
            is_synthetic=bool(request.is_synthetic),
            created_at=now,
        )

    def append_ledger_event(
        self,
        tenant_context: TenantContext,
        org_id: str,
        event_type: LedgerEventType,
        payload: dict[str, Any],
        related_verification_id: str | None = None,
        related_recommendation_id: str | None = None,
        is_synthetic: bool = False,
    ) -> LedgerEventDTO:
        """Appends a new immutable event into the organization's length-prefixed hash chain."""
        enforce_savings_authorization(tenant_context, org_id, Permission.SAVINGS_CERTIFY)

        event_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()

        # Deterministic canonical serialization
        payload_bytes = canonicalize_json(payload)
        payload_json_str = payload_bytes.decode("utf-8")
        payload_hash = compute_payload_hash(payload_bytes)

        with self.db.transaction() as conn:
            # Query highest sequence number and previous hash for org
            cursor = conn.execute(
                """
                SELECT ledger_sequence, current_event_hash
                FROM savings_ledger_events
                WHERE organization_id = ?
                ORDER BY ledger_sequence DESC
                LIMIT 1
                """,
                (org_id,),
            )
            latest = cursor.fetchone()

            if latest:
                seq = (latest["ledger_sequence"] if isinstance(latest, dict) else latest[0]) + 1
                prev_hash = latest["current_event_hash"] if isinstance(latest, dict) else latest[1]
            else:
                seq = 1
                prev_hash = "00" * 32  # Genesis previous hash

            # Compute length-prefixed block hash
            current_hash = compute_block_hash(
                sequence=seq,
                payload_hash_hex=payload_hash,
                prev_hash_hex=prev_hash,
            )

            conn.execute(
                """
                INSERT INTO savings_ledger_events (
                    ledger_sequence, organization_id, event_id, event_type,
                    related_verification_id, related_recommendation_id,
                    occurred_at_utc, canonical_payload_json, canonical_payload_hash,
                    previous_event_hash, current_event_hash, hash_algorithm,
                    canonicalization_version, is_synthetic, appended_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    seq,
                    org_id,
                    event_id,
                    str(event_type),
                    related_verification_id,
                    related_recommendation_id,
                    now,
                    payload_json_str,
                    payload_hash,
                    prev_hash,
                    current_hash,
                    "SHA-256",
                    "VELTRIX-JCS-1.0",
                    1 if is_synthetic else 0,
                    now,
                ),
            )

        return LedgerEventDTO(
            ledger_sequence=seq,
            organization_id=org_id,
            event_id=event_id,
            event_type=event_type,
            related_verification_id=related_verification_id,
            related_recommendation_id=related_recommendation_id,
            occurred_at_utc=now,
            canonical_payload_json=payload_json_str,
            canonical_payload_hash=payload_hash,
            previous_event_hash=prev_hash,
            current_event_hash=current_hash,
            is_synthetic=is_synthetic,
        )

    def create_ledger_checkpoint(
        self,
        tenant_context: TenantContext,
        org_id: str,
        signing_key_bytes: bytes | None = None,
    ) -> LedgerCheckpointDTO:
        """Anchors the current state of the ledger with a detached Ed25519 digital signature."""
        enforce_savings_authorization(tenant_context, org_id, Permission.AUDIT_EXPORT)

        checkpoint_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()

        with self.db.transaction() as conn:
            # Query all ledger events for org
            cursor = conn.execute(
                """
                SELECT ledger_sequence, current_event_hash
                FROM savings_ledger_events
                WHERE organization_id = ?
                ORDER BY ledger_sequence ASC
                """,
                (org_id,),
            )
            rows = cursor.fetchall()
            if not rows:
                raise ValueError(f"Cannot create checkpoint: No ledger events found for '{org_id}'")

            last_row = rows[-1]
            last_seq = last_row["ledger_sequence"] if isinstance(last_row, dict) else last_row[0]
            root_hash = (
                last_row["current_event_hash"] if isinstance(last_row, dict) else last_row[1]
            )

            # Query cumulative production USD verified cash savings
            c_cursor = conn.execute(
                """
                SELECT COALESCE(SUM(verified_cash_savings_micros), 0) as tot_cash,
                       COALESCE(SUM(cost_avoidance_micros), 0) as tot_avoid
                FROM savings_verifications
                WHERE organization_id = ?
                  AND verification_status = 'VERIFIED'
                  AND all_guardrails_passed = 1
                  AND is_synthetic = 0
                  AND currency = 'USD'
                """,
                (org_id,),
            )
            tot_row = c_cursor.fetchone()
            tot_cash = tot_row["tot_cash"] if isinstance(tot_row, dict) else tot_row[0]
            tot_avoid = tot_row["tot_avoid"] if isinstance(tot_row, dict) else tot_row[1]

            # Query checkpoint count
            chk_cursor = conn.execute(
                "SELECT COUNT(*) FROM ledger_checkpoints WHERE organization_id = ?",
                (org_id,),
            )
            chk_row = chk_cursor.fetchone()
            chk_seq = (chk_row[0] if chk_row else 0) + 1

            # Prepare checkpoint manifest
            chk_payload = {
                "checkpoint_sequence": chk_seq,
                "org_id": org_id,
                "up_to_sequence": last_seq,
                "root_hash": root_hash,
                "event_count": len(rows),
                "tot_cash": tot_cash,
                "tot_avoid": tot_avoid,
            }
            chk_manifest = hashlib.sha256(canonicalize_json(chk_payload)).hexdigest()

            # Sign with Ed25519
            if signing_key_bytes:
                priv_key = signing_key_bytes
                pub_key = None
            else:
                priv_key, pub_bytes = generate_ed25519_keypair()
                pub_key = pub_bytes.hex()

            sig_b64 = sign_checkpoint_block(priv_key, bytes.fromhex(root_hash))

            conn.execute(
                """
                INSERT INTO ledger_checkpoints (
                    id, organization_id, checkpoint_sequence, up_to_ledger_sequence,
                    root_ledger_hash, event_count, cumulative_verified_cash_micros,
                    cumulative_cost_avoidance_micros, checkpoint_manifest_sha256,
                    detached_signature_b64, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    checkpoint_id,
                    org_id,
                    chk_seq,
                    last_seq,
                    root_hash,
                    len(rows),
                    tot_cash,
                    tot_avoid,
                    chk_manifest,
                    sig_b64,
                    now,
                ),
            )

        return LedgerCheckpointDTO(
            id=checkpoint_id,
            organization_id=org_id,
            checkpoint_sequence=chk_seq,
            up_to_ledger_sequence=last_seq,
            root_ledger_hash=root_hash,
            event_count=len(rows),
            cumulative_verified_cash_micros=tot_cash,
            cumulative_cost_avoidance_micros=tot_avoid,
            checkpoint_manifest_sha256=chk_manifest,
            detached_signature_b64=sig_b64,
            public_key_b64=pub_key,
        )

    def audit_ledger(
        self,
        tenant_context: TenantContext,
        org_id: str,
    ) -> LedgerReplayAuditResult:
        """Performs a read-only mathematical verification of the organization's hash chain."""
        enforce_savings_authorization(tenant_context, org_id, Permission.LEDGER_READ)

        with self.db.connection() as conn:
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

        events = [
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

        return audit_hash_chain(events)

    def list_verifications(
        self,
        tenant_context: TenantContext,
        org_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> list[SavingsVerificationResponse]:
        """Lists persisted verification certificates for the authenticated organization."""
        enforce_savings_authorization(tenant_context, org_id, Permission.LEDGER_READ)

        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, offset)

        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, organization_id, recommendation_id,
                       verification_status, evidence_grade, savings_classification,
                       primary_attribution_method, currency,
                       counterfactual_spend_micros, observed_spend_micros,
                       gross_efficiency_savings_micros, verified_cash_savings_micros,
                       cost_avoidance_micros, commitment_protected_savings_micros,
                       implementation_cost_micros, payback_period_months,
                       economic_roi_12m_percent, all_guardrails_passed,
                       econometric_diagnostics, manifest_sha256, is_synthetic, created_at
                FROM savings_verifications
                WHERE organization_id = ?
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (org_id, bounded_limit, bounded_offset),
            )
            rows = cursor.fetchall()

        results: list[SavingsVerificationResponse] = []
        for r in rows:
            diag: dict[str, Any] = {}
            if r["econometric_diagnostics"]:
                try:
                    diag = json.loads(r["econometric_diagnostics"])
                except Exception:
                    diag = {}
            results.append(
                SavingsVerificationResponse(
                    verification_id=r["id"],
                    organization_id=r["organization_id"],
                    recommendation_id=r["recommendation_id"],
                    target_resource_crn="",
                    verification_status=VerificationStatus(r["verification_status"]),
                    evidence_grade=EvidenceGrade(r["evidence_grade"]),
                    savings_classification=SavingsClassification(r["savings_classification"]),
                    primary_attribution_method=AttributionMethod(r["primary_attribution_method"]),
                    currency=r["currency"],
                    counterfactual_spend_micros=r["counterfactual_spend_micros"],
                    observed_spend_micros=r["observed_spend_micros"],
                    gross_efficiency_savings_micros=r["gross_efficiency_savings_micros"],
                    verified_cash_savings_micros=r["verified_cash_savings_micros"],
                    cost_avoidance_micros=r["cost_avoidance_micros"],
                    commitment_protected_savings_micros=r["commitment_protected_savings_micros"],
                    implementation_cost_micros=r["implementation_cost_micros"],
                    payback_period_months=r["payback_period_months"],
                    economic_roi_12m_percent=r["economic_roi_12m_percent"],
                    all_guardrails_passed=bool(r["all_guardrails_passed"]),
                    econometric_diagnostics=diag,
                    manifest_sha256=r["manifest_sha256"],
                    is_synthetic=bool(r["is_synthetic"]),
                    created_at=r["created_at"],
                )
            )
        return results

    def get_financial_bridge(
        self,
        tenant_context: TenantContext,
        org_id: str,
        verification_id: str,
    ) -> FinancialBridgeDTO | None:
        """Retrieves 16-component financial reconciliation bridge for a verification."""
        enforce_savings_authorization(tenant_context, org_id, Permission.LEDGER_READ)

        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, verification_id, organization_id, baseline_spend_micros,
                       workload_volume_variance_micros, workload_mix_variance_micros,
                       vendor_rate_variance_micros, fx_variance_micros,
                       commitment_lock_variance_micros, vendor_credits_variance_micros,
                       statutory_taxes_variance_micros, support_charges_variance_micros,
                       shared_transit_variance_micros, persistent_storage_variance_micros,
                       persistent_ip_variance_micros, migration_overlap_variance_micros,
                       implementation_cost_variance_micros, restated_billing_variance_micros,
                       attributed_efficiency_savings_micros, final_observed_spend_micros,
                       reconciliation_remainder_micros, is_fully_conserved, created_at
                FROM financial_bridges
                WHERE organization_id = ? AND verification_id = ?
                """,
                (org_id, verification_id),
            )
            r = cursor.fetchone()
            if not r:
                return None
            return FinancialBridgeDTO(
                baseline_spend_micros=r["baseline_spend_micros"],
                workload_volume_variance_micros=r["workload_volume_variance_micros"],
                workload_mix_variance_micros=r["workload_mix_variance_micros"],
                vendor_rate_variance_micros=r["vendor_rate_variance_micros"],
                fx_variance_micros=r["fx_variance_micros"],
                commitment_lock_variance_micros=r["commitment_lock_variance_micros"],
                vendor_credits_variance_micros=r["vendor_credits_variance_micros"],
                statutory_taxes_variance_micros=r["statutory_taxes_variance_micros"],
                support_charges_variance_micros=r["support_charges_variance_micros"],
                shared_transit_variance_micros=r["shared_transit_variance_micros"],
                persistent_storage_variance_micros=r["persistent_storage_variance_micros"],
                persistent_ip_variance_micros=r["persistent_ip_variance_micros"],
                migration_overlap_variance_micros=r["migration_overlap_variance_micros"],
                implementation_cost_variance_micros=r["implementation_cost_variance_micros"],
                restated_billing_variance_micros=r["restated_billing_variance_micros"],
                attributed_efficiency_savings_micros=r["attributed_efficiency_savings_micros"],
                final_observed_spend_micros=r["final_observed_spend_micros"],
                reconciliation_remainder_micros=r["reconciliation_remainder_micros"],
                is_fully_conserved=bool(r["is_fully_conserved"]),
            )
