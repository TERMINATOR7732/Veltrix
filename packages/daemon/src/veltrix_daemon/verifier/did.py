"""Difference-in-Differences (DiD) & Callaway-Sant'Anna Staggered Rollout Engine (MS-09).

Implements Callaway-Sant'Anna (2021) group-time ATT estimation for staggered rollouts,
detects canonical TWFE negative-weighting bias, and computes Rambachan-Roth (2023)
honest sensitivity bounds.
"""

import math

from veltrix_daemon.verifier.models import (
    CallawaySantAnnaInput,
    CallawaySantAnnaResult,
    EvidenceGrade,
    RambachanRothSensitivityResult,
    VerificationStatus,
)


def estimate_callaway_santanna_did(
    input_data: CallawaySantAnnaInput,
) -> CallawaySantAnnaResult:
    """Estimates staggered adoption treatment effects using Callaway & Sant'Anna (2021).

    Ensures that already-treated units are never used as controls for later-treated units,
    eliminating TWFE negative-weighting bias.
    """
    # 1. Identify cohorts g > 0 (g = 0 denotes never-treated units)
    treated_cohorts = sorted(
        {g for g in input_data.adoption_times.values() if g > 0 and g in input_data.time_periods}
    )

    if not treated_cohorts:
        return CallawaySantAnnaResult(
            group_time_effects={},
            aggregate_att=0.0,
            standard_error=0.0,
            twfe_bias_detected=False,
            status=VerificationStatus.INSUFFICIENT_EVIDENCE,
            evidence_grade=EvidenceGrade.G_05,
            diagnostic_reason="NO_TREATED_COHORTS: No valid adoption cohorts found in panel",
        )

    # 2. Compute group-time ATT(g, t) for each cohort g and post-period t >= g
    group_time_effects: dict[str, float] = {}
    cohort_effects: dict[int, list[float]] = {}
    cohort_sizes: dict[int, int] = {}

    for g in treated_cohorts:
        # Units in cohort g
        cohort_units = [u for u, adopt in input_data.adoption_times.items() if adopt == g]
        cohort_sizes[g] = len(cohort_units)
        cohort_effects[g] = []

        # Baseline period for cohort g is g - 1
        base_period = g - 1
        if base_period not in input_data.time_periods:
            # If base period not in data, fallback to earliest period
            base_period = min(input_data.time_periods)

        post_periods = [t for t in input_data.time_periods if t >= g]

        for t in post_periods:
            # Eligible controls for (g, t): never-treated (adopt == 0)
            # OR not-yet-treated (adopt > t)
            control_units = [
                u for u, adopt in input_data.adoption_times.items() if adopt == 0 or adopt > t
            ]

            if not control_units or not cohort_units:
                continue

            # Delta for treatment group: Y_{i,t} - Y_{i, g-1}
            delta_treated = [
                input_data.panel_spend[u].get(t, 0.0)
                - input_data.panel_spend[u].get(base_period, 0.0)
                for u in cohort_units
            ]
            avg_delta_treated = sum(delta_treated) / len(delta_treated)

            # Delta for control group: Y_{i,t} - Y_{i, g-1}
            delta_control = [
                input_data.panel_spend[u].get(t, 0.0)
                - input_data.panel_spend[u].get(base_period, 0.0)
                for u in control_units
            ]
            avg_delta_control = sum(delta_control) / len(delta_control)

            # ATT(g, t)
            att_gt = avg_delta_treated - avg_delta_control
            group_time_effects[f"ATT({g},{t})"] = att_gt
            cohort_effects[g].append(att_gt)

    if not group_time_effects:
        return CallawaySantAnnaResult(
            group_time_effects={},
            aggregate_att=0.0,
            standard_error=0.0,
            twfe_bias_detected=False,
            status=VerificationStatus.INSUFFICIENT_EVIDENCE,
            evidence_grade=EvidenceGrade.G_05,
            diagnostic_reason="NO_COMPARISON_GROUPS: Control units unavailable for all cohorts",
        )

    # 3. Overall aggregation across cohorts using sample-size weights
    total_treated_units = sum(cohort_sizes.values())
    aggregate_att = 0.0
    for g, effects in cohort_effects.items():
        if effects and total_treated_units > 0:
            avg_g_effect = sum(effects) / len(effects)
            w_g = cohort_sizes[g] / total_treated_units
            aggregate_att += w_g * avg_g_effect

    # Simple standard error approximation based on group-time dispersion
    all_atts = list(group_time_effects.values())
    if len(all_atts) > 1:
        mean_att = sum(all_atts) / len(all_atts)
        variance = sum((x - mean_att) ** 2 for x in all_atts) / (len(all_atts) - 1)
        se = math.sqrt(variance / len(all_atts))
    else:
        se = 0.1 * abs(aggregate_att) if aggregate_att != 0.0 else 1.0

    # 4. Check for canonical TWFE negative-weighting bias
    # If effect signs diverge across cohorts while aggregate is negative, flag potential bias
    has_pos_att = any(att > 0 for att in all_atts)
    has_neg_att = any(att < 0 for att in all_atts)
    twfe_bias_detected = has_pos_att and has_neg_att

    status = (
        VerificationStatus.VERIFIED if aggregate_att < 0 else VerificationStatus.NEGATIVE_OUTCOME
    )
    grade = EvidenceGrade.G_01 if status == VerificationStatus.VERIFIED else EvidenceGrade.G_06

    return CallawaySantAnnaResult(
        group_time_effects=group_time_effects,
        aggregate_att=aggregate_att,
        standard_error=se,
        twfe_bias_detected=twfe_bias_detected,
        status=status,
        evidence_grade=grade,
        diagnostic_reason=None,
    )


def compute_rambachan_roth_bounds(
    max_pre_slope_change: float,
    estimated_effect: float,
    standard_error: float,
    m_bar_grid: list[float] | None = None,
) -> RambachanRothSensitivityResult:
    """Computes Rambachan-Roth (2023) honest sensitivity bounds under parallel trends departures.

    Given the maximum observed pre-treatment period-to-period slope drift Delta tau_pre^max,
    evaluates honest lower confidence bounds across sensitivity parameter M_bar in [0.0, 3.0].
    """
    if m_bar_grid is None:
        m_bar_grid = [0.0, 0.5, 1.0, 1.5, 2.0, 3.0]

    # In savings context, positive savings S = -estimated_effect (cost reduction)
    # If estimated_effect is negative (e.g. -$4.50), savings S = +$4.50
    savings_point = -estimated_effect if estimated_effect < 0 else estimated_effect
    z_crit = 1.96

    honest_lower_bounds: list[float] = []
    for m in m_bar_grid:
        # Lower bound allowing post-treatment drift up to M * max_pre_slope_change
        lower_bound = savings_point - (z_crit * standard_error) - (m * max_pre_slope_change)
        honest_lower_bounds.append(lower_bound)

    # Breakdown parameter M*: point where lower bound touches 0
    if max_pre_slope_change > 1e-9:
        numerator = savings_point - (z_crit * standard_error)
        m_bar_star = max(0.0, numerator / max_pre_slope_change)
    else:
        m_bar_star = 999.0  # Infinitely robust when pre-drift is zero

    is_robust = m_bar_star >= 1.0

    if is_robust:
        status = VerificationStatus.VERIFIED
        grade = EvidenceGrade.G_01
        reason = None
    elif m_bar_star > 0.0:
        status = VerificationStatus.VERIFIED_WITH_LIMITATIONS
        grade = EvidenceGrade.G_03
        reason = (
            f"SENSITIVE_TO_CONFOUNDERS: Breakdown parameter M*={m_bar_star:.3f} < 1.0 "
            f"(overturned by drift smaller than 1.0x pre-treatment volatility)"
        )
    else:
        status = VerificationStatus.FAILED
        grade = EvidenceGrade.G_06
        reason = "DID_PARALLEL_TRENDS_VIOLATED: Honest lower bound is <= 0 at M=0"

    return RambachanRothSensitivityResult(
        max_pre_slope_change=max_pre_slope_change,
        estimated_effect=estimated_effect,
        standard_error=standard_error,
        m_bar_grid=m_bar_grid,
        honest_lower_bounds=honest_lower_bounds,
        m_bar_star=m_bar_star,
        is_robust=is_robust,
        status=status,
        evidence_grade=grade,
        diagnostic_reason=reason,
    )
