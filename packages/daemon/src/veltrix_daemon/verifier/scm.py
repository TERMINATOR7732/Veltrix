"""Synthetic Control Method (SCM) Econometric Verification Engine (MS-09).

Implements constrained quadratic programming optimization on the probability simplex
(sum w_j = 1.0, w_j >= 0.0), in-space placebo permutation inference, exact p-value
calculation, and strict donor pool sample size gating (J >= 19 for p <= 0.05).
"""

import math
from typing import Final

from veltrix_daemon.verifier.models import (
    EvidenceGrade,
    SCMVerificationInput,
    SCMVerificationResult,
    VerificationStatus,
)

# Minimum donor pool size required to achieve classical p <= 0.05 under rank-1 placement
MIN_DONORS_FOR_VERIFIED: Final[int] = 19
MIN_DONORS_PERMUTATION_FLOOR: Final[int] = 10
DEFAULT_NRMSPE_THRESHOLD: Final[float] = 0.10


def project_onto_simplex(v: list[float]) -> list[float]:
    """Projects an arbitrary real vector v onto the probability simplex.

    Solves: min_w 0.5 * ||w - v||_2^2 subject to w_j >= 0 and sum(w) = 1.0.
    Implements the deterministic O(J log J) algorithm by Duchi et al. (2008).
    """
    n = len(v)
    if n == 0:
        return []
    if n == 1:
        return [1.0]

    u = sorted(v, reverse=True)
    cumulative_sum = 0.0
    rho = 0
    for i, val in enumerate(u):
        cumulative_sum += val
        if val + (1.0 - cumulative_sum) / (i + 1) > 0:
            rho = i + 1

    if rho == 0:
        return [1.0 / n] * n

    theta = (sum(u[:rho]) - 1.0) / rho
    w = [max(0.0, x - theta) for x in v]
    total = sum(w)
    if total > 0.0:
        return [x / total for x in w]
    return [1.0 / n] * n


def solve_scm_weights(
    y: list[float],
    x_matrix: list[list[float]],
    max_iter: int = 1500,
    tol: float = 1e-8,
) -> list[float]:
    """Solves the constrained SCM quadratic program:

    min_w 0.5 * ||y - X w||_2^2 subject to w_j >= 0, sum(w) = 1.0.

    Args:
        y: Pre-intervention observation vector of treated unit (length T).
        x_matrix: Matrix of donor pre-intervention observations (T rows, J columns).
        max_iter: Maximum projected gradient descent iterations.
        tol: Convergence tolerance for weight vector change.

    Returns:
        Optimal weight vector w of length J strictly satisfying convex constraints.
    """
    t_len = len(y)
    j_len = len(x_matrix[0]) if x_matrix and x_matrix[0] else 0

    if t_len == 0 or j_len == 0:
        return []

    # Transpose x_matrix to columns for fast dot products
    x_cols = [[x_matrix[t][j] for t in range(t_len)] for j in range(j_len)]

    # Precompute X^T X and X^T y
    xtx = [
        [sum(x_cols[j][t] * x_cols[k][t] for t in range(t_len)) for k in range(j_len)]
        for j in range(j_len)
    ]
    xty = [sum(x_cols[j][t] * y[t] for t in range(t_len)) for j in range(j_len)]

    # Lipschitz constant upper bound via Frobenius norm of X^T X
    frob_norm = math.sqrt(sum(xtx[j][k] ** 2 for j in range(j_len) for k in range(j_len)))
    step_size = 1.0 / max(frob_norm, 1e-6)

    # Initialize with uniform weights on the simplex
    w = [1.0 / j_len] * j_len

    for _ in range(max_iter):
        # Compute gradient: grad = X^T X w - X^T y
        grad = [sum(xtx[j][k] * w[k] for k in range(j_len)) - xty[j] for j in range(j_len)]

        # Gradient step
        v = [w[j] - step_size * grad[j] for j in range(j_len)]

        # Simplex projection
        w_next = project_onto_simplex(v)

        # Check convergence
        diff = math.sqrt(sum((w_next[j] - w[j]) ** 2 for j in range(j_len)))
        w = w_next
        if diff < tol:
            break

    # Strict normalization cleanup
    total = sum(w)
    return [max(0.0, x / total) for x in w]


def compute_rmspe(actual: list[float], predicted: list[float]) -> float:
    """Computes Root Mean Squared Prediction Error."""
    if not actual or len(actual) != len(predicted):
        return 0.0
    mse = sum((a - p) ** 2 for a, p in zip(actual, predicted, strict=True)) / len(actual)
    return math.sqrt(mse)


def run_synthetic_control_verification(
    input_data: SCMVerificationInput,
    nrmspe_threshold: float = DEFAULT_NRMSPE_THRESHOLD,
) -> SCMVerificationResult:
    """Executes full Synthetic Control Method analysis with in-space placebo permutation testing.

    Enforces strict donor pool sample size bounds:
    - J < 10: Inadequate donor pool; outputs INSUFFICIENT_EVIDENCE (Grade G-05).
    - 10 <= J < 19: Small donor pool limit; p_min > 0.05. If verified significance requested,
                    outputs INSUFFICIENT_EVIDENCE with FAIL_DONOR_POOL_SIZE.
    - J >= 19: Full resolution (p_min <= 0.05); eligible for VERIFIED (Grade G-01).
    """
    j_donors = len(input_data.donor_crns)
    t_pre = len(input_data.treated_pre_series)
    t_post = len(input_data.treated_post_series)

    # Calculate p_min = 1 / (J + 1)
    p_min = 1.0 / (j_donors + 1) if j_donors > 0 else 1.0

    # Gate 1: Insufficient donor pool size check
    if j_donors < MIN_DONORS_PERMUTATION_FLOOR:
        return SCMVerificationResult(
            weights=[],
            rmspe_pre=0.0,
            nrmspe_pre=0.0,
            rmspe_post=0.0,
            post_pre_ratio_treated=0.0,
            placebo_ratios=[],
            p_exact=1.0,
            p_min=p_min,
            donor_count=j_donors,
            counterfactual_post_spend=0.0,
            observed_post_spend=sum(input_data.treated_post_series),
            gross_savings_amount=0.0,
            status=VerificationStatus.INSUFFICIENT_EVIDENCE,
            evidence_grade=EvidenceGrade.G_05,
            diagnostic_reason="FAIL_DONOR_POOL_SIZE: Donor pool J < 10 too small for inference",
        )

    if input_data.require_verified_significance and j_donors < MIN_DONORS_FOR_VERIFIED:
        return SCMVerificationResult(
            weights=[],
            rmspe_pre=0.0,
            nrmspe_pre=0.0,
            rmspe_post=0.0,
            post_pre_ratio_treated=0.0,
            placebo_ratios=[],
            p_exact=p_min,
            p_min=p_min,
            donor_count=j_donors,
            counterfactual_post_spend=0.0,
            observed_post_spend=sum(input_data.treated_post_series),
            gross_savings_amount=0.0,
            status=VerificationStatus.INSUFFICIENT_EVIDENCE,
            evidence_grade=EvidenceGrade.G_05,
            diagnostic_reason=(
                f"FAIL_DONOR_POOL_SIZE: Donor pool J={j_donors} < 19 cannot attain p <= 0.05 "
                f"(minimum achievable p_min={p_min:.6f})"
            ),
        )

    # Validate series dimensions
    if len(input_data.donor_pre_series) != t_pre or len(input_data.donor_post_series) != t_post:
        return SCMVerificationResult(
            weights=[],
            rmspe_pre=0.0,
            nrmspe_pre=0.0,
            rmspe_post=0.0,
            post_pre_ratio_treated=0.0,
            placebo_ratios=[],
            p_exact=1.0,
            p_min=p_min,
            donor_count=j_donors,
            counterfactual_post_spend=0.0,
            observed_post_spend=sum(input_data.treated_post_series),
            gross_savings_amount=0.0,
            status=VerificationStatus.FAILED,
            evidence_grade=EvidenceGrade.G_06,
            diagnostic_reason="DIMENSION_MISMATCH: Donor series lengths do not match treated unit",
        )

    # 1. Fit SCM on treated unit
    w_star = solve_scm_weights(input_data.treated_pre_series, input_data.donor_pre_series)

    # Predicted pre-intervention series: y_hat = X * w
    y_hat_pre = [
        sum(input_data.donor_pre_series[t][j] * w_star[j] for j in range(j_donors))
        for t in range(t_pre)
    ]
    rmspe_pre = compute_rmspe(input_data.treated_pre_series, y_hat_pre)
    mean_y_pre = (
        sum(input_data.treated_pre_series) / t_pre if input_data.treated_pre_series else 1.0
    )
    nrmspe_pre = rmspe_pre / mean_y_pre if mean_y_pre > 0.0 else 0.0

    # Predicted post-intervention counterfactual series
    y_hat_post = [
        sum(input_data.donor_post_series[t][j] * w_star[j] for j in range(j_donors))
        for t in range(t_post)
    ]
    rmspe_post = compute_rmspe(input_data.treated_post_series, y_hat_post)
    r_treated = rmspe_post / (rmspe_pre + 1e-9)

    counterfactual_spend = sum(y_hat_post)
    observed_spend = sum(input_data.treated_post_series)
    gross_savings = counterfactual_spend - observed_spend

    # Gate 2: Pre-intervention fit quality check
    if nrmspe_pre > nrmspe_threshold:
        return SCMVerificationResult(
            weights=w_star,
            rmspe_pre=rmspe_pre,
            nrmspe_pre=nrmspe_pre,
            rmspe_post=rmspe_post,
            post_pre_ratio_treated=r_treated,
            placebo_ratios=[],
            p_exact=1.0,
            p_min=p_min,
            donor_count=j_donors,
            counterfactual_post_spend=counterfactual_spend,
            observed_post_spend=observed_spend,
            gross_savings_amount=gross_savings,
            status=VerificationStatus.FAILED,
            evidence_grade=EvidenceGrade.G_06,
            diagnostic_reason=(
                f"SCM_PREFIT_FAILED: Pre-intervention NRMSPE {nrmspe_pre:.4f} > "
                f"threshold {nrmspe_threshold:.4f}"
            ),
        )

    # 2. In-Space Placebo Permutation Inference
    # For each donor j, treat donor j as the pseudo-treated unit using
    # remaining donors + treated unit
    placebo_ratios: list[float] = []

    for j in range(j_donors):
        # Placebo target is donor j
        y_placebo_pre = [input_data.donor_pre_series[t][j] for t in range(t_pre)]
        y_placebo_post = [input_data.donor_post_series[t][j] for t in range(t_post)]

        # Placebo donors: all other donors k != j
        other_donor_indices = [k for k in range(j_donors) if k != j]
        x_placebo_pre = [
            [input_data.donor_pre_series[t][k] for k in other_donor_indices] for t in range(t_pre)
        ]
        x_placebo_post = [
            [input_data.donor_post_series[t][k] for k in other_donor_indices] for t in range(t_post)
        ]

        w_placebo = solve_scm_weights(y_placebo_pre, x_placebo_pre)

        # Placebo pre/post RMSPE
        y_hat_plac_pre = [
            sum(x_placebo_pre[t][idx] * w_placebo[idx] for idx in range(len(other_donor_indices)))
            for t in range(t_pre)
        ]
        y_hat_plac_post = [
            sum(x_placebo_post[t][idx] * w_placebo[idx] for idx in range(len(other_donor_indices)))
            for t in range(t_post)
        ]

        rmspe_plac_pre = compute_rmspe(y_placebo_pre, y_hat_plac_pre)
        rmspe_plac_post = compute_rmspe(y_placebo_post, y_hat_plac_post)
        r_plac = rmspe_plac_post / (rmspe_plac_pre + 1e-9)
        placebo_ratios.append(r_plac)

    # Exact p-value calculation:
    # Proportion of all units (treated + placebos, total J + 1) with ratio >= r_treated
    all_ratios = [r_treated, *placebo_ratios]
    num_exceeding = sum(1 for r in all_ratios if r >= r_treated)
    p_exact = num_exceeding / (j_donors + 1)

    # Status and Grade Assignment
    if p_exact <= input_data.alpha:
        status = VerificationStatus.VERIFIED
        grade = EvidenceGrade.G_01 if j_donors >= MIN_DONORS_FOR_VERIFIED else EvidenceGrade.G_02
        reason = None
    elif j_donors < MIN_DONORS_FOR_VERIFIED and num_exceeding == 1:
        # Best rank but limited by sample size
        status = VerificationStatus.VERIFIED_WITH_LIMITATIONS
        grade = EvidenceGrade.G_03
        reason = (
            f"SMALL_DONOR_POOL_SAMPLE_LIMIT: Ranked #1 among placebos, but resolution "
            f"bounded by p_min={p_min:.6f} > {input_data.alpha}"
        )
    else:
        status = VerificationStatus.FAILED
        grade = EvidenceGrade.G_06
        reason = (
            f"SCM_PLACEBO_TEST_FAILED: In-space placebo p-value {p_exact:.4f} > {input_data.alpha} "
            f"(treated ratio {r_treated:.4f} exceeded by {num_exceeding - 1} placebos)"
        )

    return SCMVerificationResult(
        weights=w_star,
        rmspe_pre=rmspe_pre,
        nrmspe_pre=nrmspe_pre,
        rmspe_post=rmspe_post,
        post_pre_ratio_treated=r_treated,
        placebo_ratios=placebo_ratios,
        p_exact=p_exact,
        p_min=p_min,
        donor_count=j_donors,
        counterfactual_post_spend=counterfactual_spend,
        observed_post_spend=observed_spend,
        gross_savings_amount=gross_savings,
        status=status,
        evidence_grade=grade,
        diagnostic_reason=reason,
    )
