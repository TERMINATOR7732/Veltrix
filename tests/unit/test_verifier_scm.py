"""Unit tests for MS-09 Synthetic Control Method (SCM) Econometric Engine."""

from veltrix_daemon.verifier.models import (
    EvidenceGrade,
    SCMVerificationInput,
    VerificationStatus,
)
from veltrix_daemon.verifier.scm import (
    MIN_DONORS_FOR_VERIFIED,
    compute_rmspe,
    project_onto_simplex,
    run_synthetic_control_verification,
    solve_scm_weights,
)


def test_simplex_projection() -> None:
    """Verifies that vector projection onto simplex strictly preserves convex constraints."""
    test_vectors = [
        [0.5, 0.5],
        [1.2, -0.4, 0.8],
        [-1.0, -2.0, -3.0],
        [0.0, 0.0, 0.0, 0.0],
        [100.0, 200.0, 300.0],
    ]
    for v in test_vectors:
        w = project_onto_simplex(v)
        assert len(w) == len(v)
        assert all(x >= 0.0 for x in w)
        assert abs(sum(w) - 1.0) < 1e-9


def test_scm_convex_weights_solver() -> None:
    """Verifies SCN-P07-042: Synthetic Control Convex Weight Constraint (sum w = 1, w >= 0)."""
    # Treated unit is an exact 70/30 mixture of donor 0 and donor 1
    t_pre = 14
    donor_0 = [50.0 + (t * 2.5) for t in range(t_pre)]
    donor_1 = [30.0 + (10.0 if t % 2 == 0 else 0.0) for t in range(t_pre)]
    donor_2 = [120.0 + (t * 1.2) for t in range(t_pre)]  # Noise donor

    treated = [0.7 * donor_0[t] + 0.3 * donor_1[t] for t in range(t_pre)]

    x_matrix = [[donor_0[t], donor_1[t], donor_2[t]] for t in range(t_pre)]

    w = solve_scm_weights(treated, x_matrix)
    assert len(w) == 3
    assert all(x >= 0.0 for x in w)
    assert abs(sum(w) - 1.0) < 1e-6

    # Verify weights align closely with true convex mixture (0.7, 0.3, 0.0)
    assert abs(w[0] - 0.7) < 0.05
    assert abs(w[1] - 0.3) < 0.05
    assert w[2] < 0.05


def test_scm_donor_pool_sufficiency_rejection() -> None:
    """Verifies SCN-P07-043: Donor Pool Sufficiency Check Rejection (J < 19)."""
    # Create input with J = 12 donors (< 19)
    j_donors = 12
    t_pre = 14
    t_post = 7

    treated_pre = [100.0] * t_pre
    treated_post = [80.0] * t_post
    donor_pre = [[100.0] * j_donors for _ in range(t_pre)]
    donor_post = [[100.0] * j_donors for _ in range(t_post)]
    donor_crns = [
        f"crn:v1:bluemix:public:is:us-south:a/test::instance:inst-{i}" for i in range(j_donors)
    ]

    input_data = SCMVerificationInput(
        treated_crn="crn:v1:bluemix:public:is:us-south:a/test::instance:inst-target",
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
    assert result.donor_count == 12


def test_scm_in_space_placebo_permutation_exact_p_value() -> None:
    """Verifies SCN-P07-044: In-Space Placebo Permutation Exact P-Value Calculation."""
    # J = 19 donors -> total J + 1 = 20 units
    # Rank 1 placement gives exact p_min = 1/20 = 0.05
    j_donors = MIN_DONORS_FOR_VERIFIED
    t_pre = 14
    t_post = 7

    # Stable baseline for all units
    treated_pre = [100.0] * t_pre
    # Treated drops significantly post-intervention (e.g. 50.0) -> high RMSPE ratio
    treated_post = [50.0] * t_post

    # Donors remain unchanged pre and post
    donor_pre = [[100.0 + (col * 2.0) for col in range(j_donors)] for _ in range(t_pre)]
    donor_post = [[100.0 + (col * 2.0) for col in range(j_donors)] for _ in range(t_post)]
    donor_crns = [
        f"crn:v1:bluemix:public:is:us-south:a/test::instance:donor-{j}" for j in range(j_donors)
    ]

    input_data = SCMVerificationInput(
        treated_crn="crn:v1:bluemix:public:is:us-south:a/test::instance:target",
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
    assert result.p_min == 1.0 / 20.0
    assert result.p_exact == 0.05  # Rank 1 out of 20
    assert result.gross_savings_amount > 0.0


def test_compute_rmspe() -> None:
    """Verifies RMSE metric calculation."""
    actual = [10.0, 20.0, 30.0]
    predicted = [10.0, 20.0, 30.0]
    assert compute_rmspe(actual, predicted) == 0.0

    predicted_off = [13.0, 24.0, 30.0]
    # diffs: 3, 4, 0 -> squares: 9, 16, 0 = 25 -> mean = 25/3 -> sqrt(8.3333)
    assert abs(compute_rmspe(actual, predicted_off) - (25.0 / 3.0) ** 0.5) < 1e-9
