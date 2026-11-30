"""Test suite for MS-08 Scenario Traceability Matrix.

Implements and strictly verifies:
- SCN-P07-037: Sizing Headroom Invariant Maintenance (>= 25% buffer over P99 peak)
- SCN-P08-038: Sizing Recommendation 14-Day Stability Hysteresis
- SCN-P07-039: Cost vs Risk Pareto Frontier Dominated Candidate Pruning
- SCN-P07-040: Safe Recommendation Dry-Run Execution Workflow
- SCN-P07-041: Automatic Rollback Trigger on Post-Intervention Anomaly
- SCN-P07-2-020: Recommendation Generation with Missing Cost Metadata Guard
- SCN-P07-2-021: Rapid Action Execution Concurrency Mutex Lock
- SCN-P07-2-022: Post-Intervention Window Shortening Error Handling
"""

from __future__ import annotations

import datetime
from decimal import Decimal

import pytest

from veltrix_daemon.resources.models import (
    RightsizingRecommendation,
    RiskTier,
    WorkloadClass,
)
from veltrix_daemon.simulation.models import (
    OptimizationAction,
    ParetoCandidate,
    RecommendationState,
)
from veltrix_daemon.simulation.optimizer import (
    ConcurrencyMutexLockedError,
    MissingCostMetadataError,
    OptimizationError,
    PostInterventionWindowShorteningError,
    RightsizingOptimizerEngine,
    check_stability_hysteresis,
    solve_pareto_frontier,
)


def test_scn_p07_037_sizing_headroom_invariant_maintenance() -> None:
    """SCN-P07-037: Sizing Headroom Invariant Maintenance (>= 25% buffer).

    Verifies:
    1. Candidate with headroom >= 25% over P99 peak is accepted.
    2. Candidate with headroom < 25% is strictly rejected with OptimizationError.
    """
    engine = RightsizingOptimizerEngine(mandatory_headroom_buffer=0.25)
    p99_demand = 6.0  # 6 cores peak demand

    # Case A: Proposed capacity = 8.0 cores -> Headroom = 1.0 - (6.0 / 8.0) = 0.25 (25%) -> PASS
    hd = engine.evaluate_candidate_headroom(p99_demand=p99_demand, proposed_capacity=8.0)
    assert hd >= 0.25
    assert hd == 0.25

    # Case B: Proposed capacity = 7.0 cores -> Headroom = 0.1429 (14.3% < 25%) -> REJECT
    with pytest.raises(OptimizationError, match=r"violating mandatory 0\.25 headroom buffer"):
        engine.evaluate_candidate_headroom(p99_demand=p99_demand, proposed_capacity=7.0)


def test_scn_p08_038_sizing_recommendation_14day_stability_hysteresis() -> None:
    """SCN-P08-038: Sizing Recommendation 14-Day Stability Hysteresis.

    Verifies:
    1. A workload with oscillating recommendations within 14 days is suppressed.
    2. A workload with stable recommendations in the same direction is allowed.
    """
    now = datetime.datetime(2026, 11, 9, 12, 0, 0, tzinfo=datetime.UTC)

    # Oscillating history: An upsize occurred 5 days ago, now attempting downsize
    oscillating_history = [
        {
            "timestamp": (now - datetime.timedelta(days=5)).isoformat(),
            "direction": "UPSIZE",
        }
    ]
    is_safe = check_stability_hysteresis(
        historical_actions=oscillating_history,
        current_direction="DOWNSIZE",
        observation_days=14,
        evaluation_time=now,
    )
    assert is_safe is False, "Oscillating workload within 14 days must be suppressed by hysteresis."

    # Stable history: Past actions were also downsize
    stable_history = [
        {
            "timestamp": (now - datetime.timedelta(days=7)).isoformat(),
            "direction": "DOWNSIZE",
        }
    ]
    is_safe_stable = check_stability_hysteresis(
        historical_actions=stable_history,
        current_direction="DOWNSIZE",
        observation_days=14,
        evaluation_time=now,
    )
    assert is_safe_stable is True


def test_scn_p07_039_cost_vs_risk_pareto_frontier_dominated_pruning() -> None:
    """SCN-P07-039: Cost vs Risk Pareto Frontier Dominated Candidate Pruning.

    Verifies:
    Multi-objective solver eliminates candidates that are strictly dominated in both cost and risk.
    """
    candidates = [
        # Candidate 1: Low cost ($100), moderate headroom (30%) -> Non-dominated
        ParetoCandidate(
            profile_name="cx2-4x8",
            vcpus=4,
            memory_gib=8,
            monthly_cost_usd=Decimal("100.00"),
            headroom=0.30,
            risk_tier="LOW_RISK",
        ),
        # Candidate 2: Higher cost ($150), higher headroom (50%) -> Non-dominated tradeoff
        ParetoCandidate(
            profile_name="bx2-8x16",
            vcpus=8,
            memory_gib=16,
            monthly_cost_usd=Decimal("150.00"),
            headroom=0.50,
            risk_tier="SAFE",
        ),
        # Candidate 3: Dominated by Candidate 1! Higher cost and worse headroom
        ParetoCandidate(
            profile_name="old-4x8",
            vcpus=4,
            memory_gib=8,
            monthly_cost_usd=Decimal("120.00"),
            headroom=0.26,
            risk_tier="MODERATE_RISK",
        ),
    ]

    frontier = solve_pareto_frontier(candidates)
    frontier_names = [c.profile_name for c in frontier]

    assert "cx2-4x8" in frontier_names
    assert "bx2-8x16" in frontier_names
    assert "old-4x8" not in frontier_names, "Dominated candidate 'old-4x8' must be pruned."


def test_scn_p07_040_safe_recommendation_dry_run_execution() -> None:
    """SCN-P07-040: Safe Recommendation Dry-Run Execution Workflow.

    Verifies:
    Dry-run transitions recommendation to EXECUTING with dry_run=True, sets execution lock,
    generates Terraform HCL manifest, and makes zero live cloud mutations.
    """
    engine = RightsizingOptimizerEngine()
    rec = RightsizingRecommendation(
        id="rec_dry_01",
        organization_id="org_test",
        resource_id="res_inst_01",
        resource_name="App Instance",
        current_profile="bx2-8x32",
        recommended_profile="bx2-4x16",
        workload_class=WorkloadClass.STANDARD_PRODUCTION,
        risk_tier=RiskTier.LOW_RISK,
        current_cost_monthly="256.96",
        projected_cost_monthly="128.48",
        net_monthly_savings="128.48",
        cpu_headroom=0.35,
        ram_headroom=0.40,
        evidence={"sample_count": 4032},
        status="GENERATED",
        created_at="2026-11-09T12:00:00Z",
    )

    action = engine.execute_dry_run(rec)

    assert action.state == RecommendationState.EXECUTING
    assert action.dry_run is True
    assert action.execution_lock is not None
    assert action.manifest["cloud_mutation_status"] == "ZERO_MUTATION_DRY_RUN_VERIFIED"
    assert "ibm_is_instance" in action.manifest["execution_plan_hcl"]


def test_scn_p07_041_automatic_rollback_trigger_on_post_intervention_anomaly() -> None:
    """SCN-P07-041: Automatic Rollback Trigger on Post-Intervention Anomaly.

    Verifies:
    When an anomaly occurs post-intervention, automated rollback triggers,
    transitioning state to ROLLED_BACK and releasing execution lock.
    """
    engine = RightsizingOptimizerEngine()
    now_str = datetime.datetime.now(datetime.UTC).isoformat()
    action = OptimizationAction(
        id="act_01",
        organization_id="org_test",
        recommendation_id="rec_01",
        resource_id="res_01",
        state=RecommendationState.EXECUTING,
        dry_run=True,
        execution_lock="act_01",
        intervention_timestamp=now_str,
        post_intervention_window_days=14,
        manifest={},
        created_at=now_str,
        updated_at=now_str,
    )
    # Register active lock
    engine._active_locks["res_01"] = "act_01"

    rolled_back = engine.trigger_rollback(
        action=action,
        anomaly_reason="Latency spike: P99 response time jumped from 22ms to 380ms",
    )

    assert rolled_back.state == RecommendationState.ROLLED_BACK
    assert rolled_back.rollback_triggered is True
    assert rolled_back.rollback_reason is not None
    assert "Latency spike" in rolled_back.rollback_reason
    assert "res_01" not in engine._active_locks, "Lock must be released on rollback."


def test_scn_p07_2_020_recommendation_generation_with_missing_cost_metadata_guard() -> None:
    """SCN-P07-2-020: Recommendation Generation with Missing Cost Metadata Guard.

    Verifies:
    Unpriced resource SKU or missing cost metadata raises MissingCostMetadataError.
    """
    engine = RightsizingOptimizerEngine()

    with pytest.raises(MissingCostMetadataError, match="Missing or zero cost metadata"):
        engine.validate_cost_metadata(sku_pricing=None)

    with pytest.raises(MissingCostMetadataError, match="Missing or zero cost metadata"):
        engine.validate_cost_metadata(sku_pricing=Decimal("0.00"))


def test_scn_p07_2_021_rapid_action_execution_concurrency_mutex_lock() -> None:
    """SCN-P07-2-021: Rapid Action Execution Concurrency Mutex Lock.

    Verifies:
    Concurrent execution attempts on an already locked resource raise ConcurrencyMutexLockedError.
    """
    engine = RightsizingOptimizerEngine()
    rec = RightsizingRecommendation(
        id="rec_mutex_01",
        organization_id="org_test",
        resource_id="res_shared_01",
        resource_name="Shared VM",
        current_profile="bx2-8x32",
        recommended_profile="bx2-4x16",
        workload_class=WorkloadClass.STANDARD_PRODUCTION,
        risk_tier=RiskTier.LOW_RISK,
        current_cost_monthly="256.96",
        projected_cost_monthly="128.48",
        net_monthly_savings="128.48",
        cpu_headroom=0.35,
        ram_headroom=0.40,
        evidence={},
        status="GENERATED",
        created_at="2026-11-09T12:00:00Z",
    )

    # First execution succeeds and acquires lock
    action1 = engine.execute_dry_run(rec, action_id="act_first")
    assert action1.state == RecommendationState.EXECUTING

    # Second concurrent execution on the same resource must be rejected
    with pytest.raises(
        ConcurrencyMutexLockedError, match="is already locked by action 'act_first'"
    ):
        engine.execute_dry_run(rec, action_id="act_second")


def test_scn_p07_2_022_post_intervention_window_shortening_error_handling() -> None:
    """SCN-P07-2-022: Post-Intervention Window Shortening Error Handling.

    Verifies:
    Attempting verification before the mandatory 14-day observation window elapses
    raises PostInterventionWindowShorteningError and prevents premature completion.
    """
    engine = RightsizingOptimizerEngine()
    now = datetime.datetime(2026, 11, 9, 12, 0, 0, tzinfo=datetime.UTC)
    # Intervention occurred only 3 days ago
    intervention_time = now - datetime.timedelta(days=3)

    action = OptimizationAction(
        id="act_premature",
        organization_id="org_test",
        recommendation_id="rec_01",
        resource_id="res_01",
        state=RecommendationState.EXECUTING,
        dry_run=True,
        execution_lock="act_premature",
        intervention_timestamp=intervention_time.isoformat(),
        post_intervention_window_days=14,
        manifest={},
        created_at=intervention_time.isoformat(),
        updated_at=intervention_time.isoformat(),
    )

    # Premature verification (3 days < 14 days required)
    with pytest.raises(
        PostInterventionWindowShorteningError,
        match="Post-intervention window not satisfied",
    ):
        engine.verify_intervention(action=action, current_time=now)

    # Mature verification (15 days >= 14 days required)
    mature_time = intervention_time + datetime.timedelta(days=15)
    verified_action = engine.verify_intervention(action=action, current_time=mature_time)
    assert verified_action.state == RecommendationState.VERIFIED
