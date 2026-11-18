"""Domain Models, Enums, and Data Transfer Objects for MS-09 Scientific Savings Verification.

Enforces strict separation between Simulated, Estimated, Verified, and Realized savings,
preserves micro-USD integer monetary precision, and specifies cryptographic ledger structures.
"""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class VerificationStatus(StrEnum):
    """Authoritative decision status for econometric savings verification."""

    VERIFIED = "VERIFIED"
    VERIFIED_WITH_LIMITATIONS = "VERIFIED_WITH_LIMITATIONS"
    PROVISIONAL = "PROVISIONAL"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    FAILED = "FAILED"
    NEGATIVE_OUTCOME = "NEGATIVE_OUTCOME"


class EvidenceGrade(StrEnum):
    """Hierarchical evidence grades (G-01 to G-06) reflecting statistical rigor."""

    G_01 = "G-01"  # Gold Standard: J >= 19 SCM or fully identified DiD, all guardrails, zero drift
    G_02 = "G-02"  # Robust: M* >= 1.0, 10 <= J < 19 or DiD with full parallel trends
    G_03 = "G-03"  # Limited: 0 < M* < 1.0 or small donor pool sample limit
    G_04 = "G-04"  # Provisional: Insufficient pre-window observation power
    G_05 = "G-05"  # Insufficient: J < 10 or missing in-guest memory telemetry
    G_06 = "G-06"  # Rejected: Parallel trends violated, placebo failed, or negative outcome


class SavingsClassification(StrEnum):
    """Definitive classification of savings claims to prevent conflation."""

    SIMULATED = "SIMULATED"  # Projected under controlled counterfactual assumptions (MS-08)
    ESTIMATED = "ESTIMATED"  # Calculated from observed data using estimation heuristics
    VERIFIED = "VERIFIED"  # Certified by causal econometric method, guardrails, and audit trail
    REALIZED = "REALIZED"  # Supported by reconciled provider invoice liability reductions


class CostBasis(StrEnum):
    """Cost basis categorization preventing incompatible financial aggregations."""

    EFFECTIVE_COST = "EFFECTIVE_COST"  # Amortized commitment and unblended rate
    BILLED_COST = "BILLED_COST"  # Cash liability on monthly provider invoice


class AttributionMethod(StrEnum):
    """Supported econometric and accounting attribution methodologies."""

    SYNTHETIC_CONTROL = "SYNTHETIC_CONTROL"
    CALLAWAY_SANTANNA_DID = "CALLAWAY_SANTANNA_DID"
    DID_TWFE = "DID_TWFE"
    ITS = "ITS"
    SIMPLE_RECON = "SIMPLE_RECON"


class BaselineStatus(StrEnum):
    """Lifecycle states of an observation baseline."""

    ACCUMULATING = "ACCUMULATING"
    FROZEN = "FROZEN"
    SUPERSEDED = "SUPERSEDED"


class ImplementationState(StrEnum):
    """States of an optimization implementation audit event."""

    DETECTED = "DETECTED"
    CONFIRMED = "CONFIRMED"
    ABORTED = "ABORTED"
    ROLLED_BACK = "ROLLED_BACK"


class LedgerEventType(StrEnum):
    """Event types committed into the append-only cryptographic ledger."""

    SAVINGS_VERIFIED = "SAVINGS_VERIFIED"
    SAVINGS_RESTATED = "SAVINGS_RESTATED"
    SAVINGS_REVERSED = "SAVINGS_REVERSED"
    CHECKPOINT = "CHECKPOINT"


# --- SCM & Econometric Models ---


class SCMVerificationInput(BaseModel):
    """Input parameters and time-series for Synthetic Control Method verification."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    treated_crn: str
    treated_pre_series: list[float] = Field(
        description="Pre-intervention hourly costs of treated unit"
    )
    treated_post_series: list[float] = Field(
        description="Post-intervention hourly costs of treated unit"
    )
    donor_crns: list[str] = Field(description="CRNs of peer units in donor pool")
    donor_pre_series: list[list[float]] = Field(description="Pre-series for donors [T_pre x J]")
    donor_post_series: list[list[float]] = Field(description="Post-series for donors [T_post x J]")
    alpha: float = Field(default=0.05, description="Significance level floor")
    require_verified_significance: bool = Field(
        default=True, description="Enforce J >= 19 donor pool floor for VERIFIED status"
    )


class SCMVerificationResult(BaseModel):
    """Output metrics from Synthetic Control Method optimization and placebo tests."""

    weights: list[float]
    rmspe_pre: float
    nrmspe_pre: float
    rmspe_post: float
    post_pre_ratio_treated: float
    placebo_ratios: list[float]
    p_exact: float
    p_min: float
    donor_count: int
    counterfactual_post_spend: float
    observed_post_spend: float
    gross_savings_amount: float
    status: VerificationStatus
    evidence_grade: EvidenceGrade
    diagnostic_reason: str | None = None


class CallawaySantAnnaInput(BaseModel):
    """Input panel for Callaway-Sant'Anna staggered adoption DiD estimation."""

    unit_ids: list[str]
    adoption_times: dict[str, int]  # unit_id -> first treatment period (or 0 for never-treated)
    time_periods: list[int]
    panel_spend: dict[str, dict[int, float]]  # unit_id -> (period -> spend)


class CallawaySantAnnaResult(BaseModel):
    """Estimates from Callaway-Sant'Anna group-time ATT decomposition."""

    group_time_effects: dict[str, float]  # "ATT(g,t)" -> estimate
    aggregate_att: float
    standard_error: float
    twfe_bias_detected: bool
    status: VerificationStatus
    evidence_grade: EvidenceGrade
    diagnostic_reason: str | None = None


class RambachanRothSensitivityResult(BaseModel):
    """Honest sensitivity bounds under parallel trends departures (Rambachan & Roth 2023)."""

    max_pre_slope_change: float
    estimated_effect: float
    standard_error: float
    m_bar_grid: list[float]
    honest_lower_bounds: list[float]
    m_bar_star: float
    is_robust: bool
    status: VerificationStatus
    evidence_grade: EvidenceGrade
    diagnostic_reason: str | None = None


# --- Financial Reconciliation Bridge ---


class FinancialBridgeDTO(BaseModel):
    """16-component financial reconciliation bridge with micro-USD conservation check."""

    baseline_spend_micros: int
    workload_volume_variance_micros: int = 0
    workload_mix_variance_micros: int = 0
    vendor_rate_variance_micros: int = 0
    fx_variance_micros: int = 0
    commitment_lock_variance_micros: int = 0
    vendor_credits_variance_micros: int = 0
    statutory_taxes_variance_micros: int = 0
    support_charges_variance_micros: int = 0
    shared_transit_variance_micros: int = 0
    persistent_storage_variance_micros: int = 0
    persistent_ip_variance_micros: int = 0
    migration_overlap_variance_micros: int = 0
    implementation_cost_variance_micros: int = 0
    restated_billing_variance_micros: int = 0
    attributed_efficiency_savings_micros: int
    final_observed_spend_micros: int
    reconciliation_remainder_micros: int = 0
    is_fully_conserved: bool = True
    payback_period_months: float | None = None
    economic_roi_12m_percent: float | None = None
    roi_status_text: str = "COMPUTED"


# --- Cryptographic Ledger & Audit Manifest ---


class LedgerEventDTO(BaseModel):
    """Canonical representation of an append-only cryptographic ledger event."""

    ledger_sequence: int
    organization_id: str
    event_id: str
    event_type: LedgerEventType
    related_verification_id: str | None = None
    related_recommendation_id: str | None = None
    occurred_at_utc: str
    canonical_payload_json: str
    canonical_payload_hash: str
    previous_event_hash: str
    current_event_hash: str
    hash_algorithm: str = "SHA-256"
    canonicalization_version: str = "VELTRIX-JCS-1.0"
    is_synthetic: bool = False


class LedgerCheckpointDTO(BaseModel):
    """Detached cryptographic anchor checkpoint for external offline verification."""

    id: str
    organization_id: str
    checkpoint_sequence: int
    up_to_ledger_sequence: int
    root_ledger_hash: str
    event_count: int
    cumulative_verified_cash_micros: int
    cumulative_cost_avoidance_micros: int
    checkpoint_manifest_sha256: str
    detached_signature_b64: str | None = None
    public_key_b64: str | None = None


class MerkleAuditProof(BaseModel):
    """RFC 6962 audit proof for resource-level inclusion verification."""

    leaf_index: int
    leaf_hash: str
    audit_path: list[tuple[str, str]]  # (direction 'L'/'R', sibling_hash_hex)
    root_hash: str
    is_valid: bool = True


# --- API Request & Response Contracts ---


class BaselineCreateRequest(BaseModel):
    """Request payload to register a savings baseline."""

    target_resource_crn: str = Field(min_length=5, max_length=512)
    workload_class: str = Field(default="STANDARD_PRODUCTION")
    recommendation_id: str | None = None


class BaselineFreezeRequest(BaseModel):
    """Request to freeze an accumulating baseline into an immutable version."""

    window_start_utc: str
    window_end_utc: str
    total_observation_hours: int = Field(ge=1)
    cost_basis: CostBasis = CostBasis.EFFECTIVE_COST
    native_currency: str = "USD"
    mean_hourly_cost_micros: int
    peak_hourly_cost_micros: int


class ImplementationEventRequest(BaseModel):
    """Request payload to register an optimization implementation proof."""

    target_resource_crn: str
    recommendation_id: str | None = None
    pre_change_config: dict[str, Any] = Field(default_factory=dict)
    post_change_config: dict[str, Any] = Field(default_factory=dict)
    change_ticket_ref: str | None = None


class SavingsVerificationRequest(BaseModel):
    """Request payload to initiate a savings verification evaluation."""

    recommendation_id: str | None = None
    target_resource_crn: str
    method: AttributionMethod = AttributionMethod.SYNTHETIC_CONTROL
    observation_period_start: str
    observation_period_end: str
    observation_hours: int = Field(ge=1)
    cost_basis: CostBasis = CostBasis.EFFECTIVE_COST
    currency: str = "USD"
    treated_pre_series: list[float]
    treated_post_series: list[float]
    donor_crns: list[str] = Field(default_factory=list)
    donor_pre_series: list[list[float]] = Field(default_factory=list)
    donor_post_series: list[list[float]] = Field(default_factory=list)
    active_commitment_hourly_micros: int = 0
    implementation_cost_micros: int = 0
    in_guest_memory_available: bool = True
    workload_variance_pct: float = 0.0
    is_synthetic: bool = False


class SavingsVerificationResponse(BaseModel):
    """Authoritative response structure for completed savings verification."""

    verification_id: str
    organization_id: str
    recommendation_id: str | None
    target_resource_crn: str = ""
    verification_status: VerificationStatus
    evidence_grade: EvidenceGrade
    savings_classification: SavingsClassification
    primary_attribution_method: AttributionMethod
    currency: str
    counterfactual_spend_micros: int
    observed_spend_micros: int
    gross_efficiency_savings_micros: int
    verified_cash_savings_micros: int
    cost_avoidance_micros: int
    commitment_protected_savings_micros: int
    implementation_cost_micros: int
    payback_period_months: float | None
    economic_roi_12m_percent: float | None
    all_guardrails_passed: bool
    econometric_diagnostics: dict[str, Any]
    manifest_sha256: str
    is_synthetic: bool = False
    created_at: str


class LedgerReplayAuditResult(BaseModel):
    """Summary output of independent cryptographic hash chain replay audit."""

    organization_id: str
    events_audited: int
    is_continuous: bool
    head_sequence: int
    head_event_hash: str
    tamper_detected: bool = False
    error_code: str | None = None
    error_message: str | None = None
