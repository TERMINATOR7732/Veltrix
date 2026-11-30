"""Unit tests for MS-09 Difference-in-Differences (DiD) & Callaway-Sant'Anna Staggered Engine."""

from veltrix_daemon.verifier.did import (
    compute_rambachan_roth_bounds,
    estimate_callaway_santanna_did,
)
from veltrix_daemon.verifier.models import (
    CallawaySantAnnaInput,
    EvidenceGrade,
    VerificationStatus,
)


def test_callaway_santanna_staggered_estimation() -> None:
    """Verifies SCN-P07-045 & Fixture 43: Callaway-Sant'Anna DiD Staggered Rollout Estimation."""
    # 3 treated units adopting at t=1, 2, 3 and 1 never-treated control unit (adopt=0)
    # Target effects:
    # Cohort 1 adopts at t=1: post periods t=1, 2, 3
    # Cohort 2 adopts at t=2: post periods t=2, 3
    # Cohort 3 adopts at t=3: post periods t=3
    unit_ids = ["u1", "u2", "u3", "control"]
    adoption_times = {"u1": 1, "u2": 2, "u3": 3, "control": 0}
    time_periods = [0, 1, 2, 3]

    # Spend panel:
    # Baseline period 0: all units spend 100.0
    # Control unit stays at 100.0 across all periods
    # u1: drops by 40 at t=1, by 60 at t=2, by 100 at t=3
    # u2: stays 100 at t=1, drops by 50 at t=2 and t=3
    # u3: stays 100 at t=1, 2, drops by 70 at t=3
    panel_spend = {
        "control": {0: 100.0, 1: 100.0, 2: 100.0, 3: 100.0},
        "u1": {0: 100.0, 1: 60.0, 2: 40.0, 3: 0.0},
        "u2": {0: 100.0, 1: 100.0, 2: 50.0, 3: 50.0},
        "u3": {0: 100.0, 1: 100.0, 2: 100.0, 3: 30.0},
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
    assert result.aggregate_att < 0.0  # Demonstrates spend reduction
    assert len(result.group_time_effects) > 0


def test_rambachan_roth_sensitivity_bounds_fixture_41() -> None:
    """Verifies Fixture 41: Rambachan-Roth Sensitivity Parameter Scaling."""
    # Inputs from Fixture 41:
    # max_pre_slope_change = $1.20 / hr
    # estimated_effect = -$4.50 / hr (savings point = +$4.50 / hr)
    # SE = 0.80
    res = compute_rambachan_roth_bounds(
        max_pre_slope_change=1.20,
        estimated_effect=-4.50,
        standard_error=0.80,
    )

    # Expected:
    # 1.96 * 0.80 = 1.568
    # Lower bound at M = 1.0: 4.50 - 1.568 - 1.20 = +1.732 > 0
    # Breakdown M* = (4.50 - 1.568) / 1.20 = 2.443 >= 1.0
    assert abs(res.m_bar_star - 2.4433) < 0.01
    assert res.is_robust is True
    assert res.status == VerificationStatus.VERIFIED
    assert res.evidence_grade == EvidenceGrade.G_01


def test_rambachan_roth_sensitivity_weak_evidence() -> None:
    """Verifies that when M* < 1.0, evidence grade is capped at VERIFIED_WITH_LIMITATIONS."""
    res = compute_rambachan_roth_bounds(
        max_pre_slope_change=5.00,
        estimated_effect=-2.00,
        standard_error=0.80,
    )
    # Numerator = 2.00 - 1.568 = 0.432 -> M* = 0.432 / 5.00 = 0.0864 < 1.0
    assert res.m_bar_star < 1.0
    assert res.is_robust is False
    assert res.status == VerificationStatus.VERIFIED_WITH_LIMITATIONS
    assert res.evidence_grade == EvidenceGrade.G_03
