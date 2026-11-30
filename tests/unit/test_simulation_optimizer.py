"""Unit tests for Rightsizing Optimizer Engine and Lifecycle State Machine."""

from __future__ import annotations

import pytest

from veltrix_daemon.resources.models import (
    RightsizingRecommendation,
    RiskTier,
    WorkloadClass,
)
from veltrix_daemon.simulation.models import (
    RecommendationState,
)
from veltrix_daemon.simulation.optimizer import (
    InvalidStateTransitionError,
    OptimizationError,
    RightsizingOptimizerEngine,
)


def test_optimizer_state_machine_valid_transitions() -> None:
    """Test valid lifecycle transitions (WP-08.4)."""
    engine = RightsizingOptimizerEngine()

    # GENERATED -> APPROVED -> EXECUTING -> VERIFIED
    s1 = engine.transition_state(RecommendationState.GENERATED, RecommendationState.APPROVED)
    assert s1 == RecommendationState.APPROVED

    s2 = engine.transition_state(RecommendationState.APPROVED, RecommendationState.EXECUTING)
    assert s2 == RecommendationState.EXECUTING

    s3 = engine.transition_state(RecommendationState.EXECUTING, RecommendationState.VERIFIED)
    assert s3 == RecommendationState.VERIFIED


def test_optimizer_state_machine_invalid_transitions() -> None:
    """Test illegal lifecycle transitions raising InvalidStateTransitionError."""
    engine = RightsizingOptimizerEngine()

    # GENERATED -> VERIFIED is invalid
    with pytest.raises(InvalidStateTransitionError):
        engine.transition_state(RecommendationState.GENERATED, RecommendationState.VERIFIED)

    # VERIFIED -> EXECUTING is invalid
    with pytest.raises(InvalidStateTransitionError):
        engine.transition_state(RecommendationState.VERIFIED, RecommendationState.EXECUTING)


def test_optimizer_headroom_invariant() -> None:
    """Test evaluation of mandatory headroom buffer."""
    engine = RightsizingOptimizerEngine(mandatory_headroom_buffer=0.25)

    # 4 cores demand on 16 cores capacity = 75% headroom -> PASS
    hd = engine.evaluate_candidate_headroom(4.0, 16.0)
    assert hd == 0.75

    # 15 cores demand on 16 cores capacity = 6.25% headroom < 25% -> REJECT
    with pytest.raises(OptimizationError):
        engine.evaluate_candidate_headroom(15.0, 16.0)


def test_optimizer_dry_run_and_concurrency_lock() -> None:
    """Test dry-run execution, lock acquisition and release on rollback."""
    engine = RightsizingOptimizerEngine()
    rec = RightsizingRecommendation(
        id="rec_opt_01",
        organization_id="org_opt",
        resource_id="res_opt_01",
        resource_name="Opt Server",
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

    action = engine.execute_dry_run(rec, action_id="act_opt_1")
    assert action.state == RecommendationState.EXECUTING
    assert "res_opt_01" in engine._active_locks

    # Rollback releases lock
    rolled_back = engine.trigger_rollback(action, anomaly_reason="Test rollback")
    assert rolled_back.state == RecommendationState.ROLLED_BACK
    assert "res_opt_01" not in engine._active_locks


def test_optimizer_rejection_and_terminal_states() -> None:
    """Test transitions to and from REJECTED and ROLLED_BACK states."""
    engine = RightsizingOptimizerEngine()

    # GENERATED -> REJECTED
    s1 = engine.transition_state(RecommendationState.GENERATED, RecommendationState.REJECTED)
    assert s1 == RecommendationState.REJECTED

    # APPROVED -> REJECTED
    s2 = engine.transition_state(RecommendationState.APPROVED, RecommendationState.REJECTED)
    assert s2 == RecommendationState.REJECTED

    # REJECTED cannot transition anywhere
    with pytest.raises(InvalidStateTransitionError):
        engine.transition_state(RecommendationState.REJECTED, RecommendationState.APPROVED)

    # ROLLED_BACK cannot transition anywhere
    with pytest.raises(InvalidStateTransitionError):
        engine.transition_state(RecommendationState.ROLLED_BACK, RecommendationState.EXECUTING)


def test_optimizer_clear_locks() -> None:
    """Test clear_locks helper method."""
    engine = RightsizingOptimizerEngine()
    engine._active_locks["test_res_01"] = "act_01"
    assert "test_res_01" in engine._active_locks

    RightsizingOptimizerEngine.clear_locks()
    assert len(engine._active_locks) == 0
