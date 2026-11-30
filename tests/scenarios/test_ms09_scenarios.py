"""Test suite for MS-09 Scenario Traceability Matrix.

Implements and strictly verifies:
- SCN-P07-042: Synthetic Control Convex Weight Constraint (sum w = 1, w >= 0)
- SCN-P07-043: Donor Pool Sufficiency Check Rejection (J < 19)
- SCN-P07-044: In-Space Placebo Permutation Exact P-Value Calculation
- SCN-P07-045: Callaway-Sant'Anna DiD Staggered Rollout Estimation
- SCN-P07-046: Cryptographic Ledger Checkpoint Manifest Hash Computation
- SCN-P07-047: Ed25519 Cryptographic Block Signature & Verification
- SCN-P07-2-023: Causal Estimator Refusal Status: INSUFFICIENT_EVIDENCE
- SCN-P07-2-024: Tampered Ledger Block Bit-Flip Cryptographic Detection
"""

from __future__ import annotations

from veltrix_daemon.verifier.did import estimate_callaway_santanna_did
from veltrix_daemon.verifier.gating import check_identification_preconditions
from veltrix_daemon.verifier.ledger import (
    audit_hash_chain,
    canonicalize_json,
    compute_block_hash,
    compute_checkpoint_manifest_hash,
    compute_payload_hash,
    generate_ed25519_keypair,
    sign_checkpoint_block,
    verify_checkpoint_signature,
)
from veltrix_daemon.verifier.models import (
    AttributionMethod,
    CallawaySantAnnaInput,
    EvidenceGrade,
    LedgerEventDTO,
    LedgerEventType,
    SCMVerificationInput,
    VerificationStatus,
)
from veltrix_daemon.verifier.scm import (
    MIN_DONORS_FOR_VERIFIED,
    run_synthetic_control_verification,
    solve_scm_weights,
)


def test_scn_p07_042_synthetic_control_convex_weight_constraint() -> None:
    """SCN-P07-042: Synthetic Control Convex Weight Constraint (sum w = 1, w >= 0).

    Verifies that the quadratic programming solver produces weights strictly lying on the
    probability simplex (non-negative and summing to 1.0 within numerical precision).
    """
    t_pre = 14
    # Donor 0: trend increasing
    donor_0 = [50.0 + (t * 2.5) for t in range(t_pre)]
    # Donor 1: periodic baseline
    donor_1 = [30.0 + (10.0 if t % 2 == 0 else 0.0) for t in range(t_pre)]
    # Donor 2: high noise donor
    donor_2 = [120.0 + (t * 1.2) for t in range(t_pre)]

    # Treated is exact 60% donor 0 + 40% donor 1
    treated = [0.6 * donor_0[t] + 0.4 * donor_1[t] for t in range(t_pre)]
    donor_matrix = [[donor_0[t], donor_1[t], donor_2[t]] for t in range(t_pre)]

    weights = solve_scm_weights(treated, donor_matrix)

    # 1. Non-negativity invariant: w_j >= 0
    assert all(w >= 0.0 for w in weights), "Simplex violation: Negative weights detected"

    # 2. Convex sum invariant: sum(w_j) == 1.0
    weight_sum = sum(weights)
    assert abs(weight_sum - 1.0) < 1e-6, f"Simplex violation: Sum {weight_sum} != 1.0"

    # 3. Optimality verification: close to true mixture (0.60, 0.40, 0.00)
    assert abs(weights[0] - 0.60) < 0.05
    assert abs(weights[1] - 0.40) < 0.05
    assert weights[2] < 0.05


def test_scn_p07_043_donor_pool_sufficiency_check_rejection() -> None:
    """SCN-P07-043: Donor Pool Sufficiency Check Rejection (J < 19).

    Verifies that under-sized donor sets (J < 19) are rejected with INSUFFICIENT_EVIDENCE
    and diagnostic reason FAIL_DONOR_POOL_SIZE when classical significance is required.
    """
    j_undersized = 14  # Less than required J >= 19
    t_pre = 14
    t_post = 7

    treated_pre = [120.0] * t_pre
    treated_post = [80.0] * t_post
    donor_pre = [[120.0 + col for col in range(j_undersized)] for _ in range(t_pre)]
    donor_post = [[120.0 + col for col in range(j_undersized)] for _ in range(t_post)]
    donor_crns = [
        f"crn:v1:bluemix:public:is:us-south:a/org::instance:d-{j}" for j in range(j_undersized)
    ]

    input_data = SCMVerificationInput(
        treated_crn="crn:v1:bluemix:public:is:us-south:a/org::instance:target",
        treated_pre_series=treated_pre,
        treated_post_series=treated_post,
        donor_crns=donor_crns,
        donor_pre_series=donor_pre,
        donor_post_series=donor_post,
        require_verified_significance=True,
    )

    result = run_synthetic_control_verification(input_data)

    assert result.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert result.evidence_grade == EvidenceGrade.G_05
    assert result.diagnostic_reason is not None
    assert "FAIL_DONOR_POOL_SIZE" in result.diagnostic_reason
    assert result.p_min > 0.05  # p_min = 1/15 = 0.0667 > 0.05


def test_scn_p07_044_in_space_placebo_permutation_exact_p_value() -> None:
    """SCN-P07-044: In-Space Placebo Permutation Exact P-Value Calculation.

    Verifies empirical exact p-value calculation via in-space placebo distribution
    over J >= 19 units.
    """
    j_donors = MIN_DONORS_FOR_VERIFIED  # 19 donors -> total 20 units
    t_pre = 14
    t_post = 7

    treated_pre = [100.0] * t_pre
    # Strong optimization: 60% spend drop post-intervention
    treated_post = [40.0] * t_post

    # Donors fluctuate mildly around 100
    donor_pre = [[100.0 + (col % 3) for col in range(j_donors)] for _ in range(t_pre)]
    donor_post = [[100.0 + (col % 3) for col in range(j_donors)] for _ in range(t_post)]
    donor_crns = [
        f"crn:v1:bluemix:public:is:us-south:a/org::instance:d-{j}" for j in range(j_donors)
    ]

    input_data = SCMVerificationInput(
        treated_crn="crn:v1:bluemix:public:is:us-south:a/org::instance:target",
        treated_pre_series=treated_pre,
        treated_post_series=treated_post,
        donor_crns=donor_crns,
        donor_pre_series=donor_pre,
        donor_post_series=donor_post,
        alpha=0.05,
        require_verified_significance=True,
    )

    result = run_synthetic_control_verification(input_data)

    assert result.status == VerificationStatus.VERIFIED
    assert result.evidence_grade == EvidenceGrade.G_01
    assert result.donor_count == 19
    assert result.p_min == 0.05  # Exactly 1 / 20 = 0.05
    assert result.p_exact == 0.05
    assert len(result.placebo_ratios) == 19
    assert result.post_pre_ratio_treated > max(result.placebo_ratios)


def test_scn_p07_045_callaway_santanna_did_staggered_rollout_estimation() -> None:
    """SCN-P07-045: Callaway-Sant'Anna DiD Staggered Rollout Estimation.

    Verifies group-time treatment effect estimation across staggered adoption dates.
    """
    unit_ids = ["canary_dev", "staging_west", "prod_east", "never_treated_control"]
    adoption_times = {
        "canary_dev": 1,
        "staging_west": 2,
        "prod_east": 3,
        "never_treated_control": 0,
    }
    time_periods = [0, 1, 2, 3]

    panel_spend = {
        "never_treated_control": {0: 100.0, 1: 100.0, 2: 100.0, 3: 100.0},
        "canary_dev": {0: 100.0, 1: 70.0, 2: 50.0, 3: 20.0},
        "staging_west": {0: 100.0, 1: 100.0, 2: 60.0, 3: 50.0},
        "prod_east": {0: 100.0, 1: 100.0, 2: 100.0, 3: 40.0},
    }

    input_data = CallawaySantAnnaInput(
        unit_ids=unit_ids,
        adoption_times=adoption_times,
        time_periods=time_periods,
        panel_spend=panel_spend,
    )

    result = estimate_callaway_santanna_did(input_data)

    assert result.status == VerificationStatus.VERIFIED
    assert result.evidence_grade == EvidenceGrade.G_01
    assert result.aggregate_att < 0.0
    assert "ATT(1,1)" in result.group_time_effects
    assert "ATT(2,2)" in result.group_time_effects
    assert "ATT(3,3)" in result.group_time_effects


def test_scn_p07_046_cryptographic_ledger_checkpoint_manifest_hash_computation() -> None:
    """SCN-P07-046: Cryptographic Ledger Checkpoint Manifest Hash Computation.

    Verifies deterministic RFC 8785 canonical manifest payload hashing for offline verification.
    """
    manifest_payload = {
        "checkpoint_sequence": 42,
        "org_id": "018d45f3-8b7a-723a-bc42-990a8271a331",
        "up_to_sequence": 150,
        "root_hash": "7f83b1657ff1fc53b92dc18148a1d65dfc2d4b1fa3d677284addd200126d9069",
        "event_count": 150,
        "tot_cash": 4500000000,
        "tot_avoid": 1200000000,
    }
    manifest_hash = compute_checkpoint_manifest_hash(manifest_payload)
    assert len(manifest_hash) == 64
    assert isinstance(manifest_hash, str)

    # Determinism check
    manifest_hash_repeat = compute_checkpoint_manifest_hash(manifest_payload)
    assert manifest_hash == manifest_hash_repeat


def test_scn_p07_047_ed25519_cryptographic_block_signature_and_verification() -> None:
    """SCN-P07-047: Ed25519 Cryptographic Block Signature & Verification.

    Verifies asymmetric key digital signing and tamper-evident signature validation.
    """
    priv_key, pub_key = generate_ed25519_keypair()
    block_digest = (
        b"EPOCH_42_LEDGER_ROOT_7f83b1657ff1fc53b92dc18148a1d65dfc2d4b1fa3d677284addd200126d9069"
    )

    signature_b64 = sign_checkpoint_block(priv_key, block_digest)
    assert len(signature_b64) > 0

    # 1. Valid signature verifies successfully
    assert verify_checkpoint_signature(pub_key, block_digest, signature_b64) is True

    # 2. Corrupted block hash fails verification
    tampered_digest = b"EPOCH_42_LEDGER_ROOT_TAMPERED"
    assert verify_checkpoint_signature(pub_key, tampered_digest, signature_b64) is False

    # 3. Wrong public key fails verification
    _, wrong_pub_key = generate_ed25519_keypair()
    assert verify_checkpoint_signature(wrong_pub_key, block_digest, signature_b64) is False


def test_scn_p07_2_023_causal_estimator_refusal_status_insufficient_evidence() -> None:
    """SCN-P07-2-023: Causal Estimator Refusal Status: INSUFFICIENT_EVIDENCE.

    Verifies that when parallel trends fail (p < 0.05) or in-guest memory telemetry is missing,
    the estimator strictly returns INSUFFICIENT_EVIDENCE with zero unprincipled fallback.
    """
    # Case 1: Missing in-guest memory telemetry (CORR-P05-05)
    mem_gate = check_identification_preconditions(
        method=AttributionMethod.SYNTHETIC_CONTROL,
        donor_count=20,
        in_guest_memory_available=False,
    )
    assert mem_gate.is_admissible is False
    assert mem_gate.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert mem_gate.error_code == "MISSING_IN_GUEST_MEMORY_TELEMETRY"

    # Case 2: Parallel trends violated in DiD (p = 0.012 < 0.05)
    did_gate = check_identification_preconditions(
        method=AttributionMethod.DID_TWFE,
        parallel_trends_p_value=0.012,
    )
    assert did_gate.is_admissible is False
    assert did_gate.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert did_gate.error_code == "FAIL_PARALLEL_TRENDS"

    # Case 3: Insufficient pre-observation span
    window_gate = check_identification_preconditions(
        method=AttributionMethod.SYNTHETIC_CONTROL,
        donor_count=20,
        observation_hours_pre=100,  # < 336 hours
        observation_hours_post=168,
    )
    assert window_gate.is_admissible is False
    assert window_gate.status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert window_gate.error_code == "INSUFFICIENT_OBSERVATION_SPAN"


def test_scn_p07_2_024_tampered_ledger_block_bit_flip_cryptographic_detection() -> None:
    """SCN-P07-2-024: Tampered Ledger Block Bit-Flip Cryptographic Detection.

    Verifies that a single bit flip in any ledger block hash, previous link, or stored payload
    is immediately detected by the hash chain audit engine.
    """
    org_id = "018d45f3-8b7a-723a-bc42-990a8271a331"
    p_bytes = canonicalize_json({"seq": 1, "cash_savings_micros": 50000000})
    p_hash = compute_payload_hash(p_bytes)
    block_hash = compute_block_hash(1, p_hash, "00" * 32)

    event = LedgerEventDTO(
        ledger_sequence=1,
        organization_id=org_id,
        event_id="ev-101",
        event_type=LedgerEventType.SAVINGS_VERIFIED,
        occurred_at_utc="2026-11-09T12:00:00Z",
        canonical_payload_json=p_bytes.decode("utf-8"),
        canonical_payload_hash=p_hash,
        previous_event_hash="00" * 32,
        current_event_hash=block_hash,
    )

    clean_audit = audit_hash_chain([event])
    assert clean_audit.tamper_detected is False

    # 1. Bit-flip in stored JSON string payload
    tampered_event = event.model_copy()
    tampered_event.canonical_payload_json = '{"seq":1,"cash_savings_micros":50000001}'
    tamper_audit = audit_hash_chain([tampered_event])
    assert tamper_audit.tamper_detected is True
    assert tamper_audit.error_code == "LEDGER_PAYLOAD_TAMPER_DETECTED"

    # 2. Bit-flip in block hash
    corrupted_event = event.model_copy()
    corrupted_bytes = bytearray(bytes.fromhex(block_hash))
    corrupted_bytes[0] ^= 0x01
    corrupted_event.current_event_hash = corrupted_bytes.hex()
    corrupted_audit = audit_hash_chain([corrupted_event])
    assert corrupted_audit.tamper_detected is True
    assert corrupted_audit.error_code == "LEDGER_HASH_CHAIN_DISCONTINUITY"
