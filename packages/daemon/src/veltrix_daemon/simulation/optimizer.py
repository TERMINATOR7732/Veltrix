"""Rightsizing Recommendation Engine & Execution Framework.

Implements MS-08 specifications and assigned scenarios:
- WP-08.1 / SCN-P07-037: Sizing rule engine with mandatory >= 25% headroom buffer over P99 peak.
- WP-08.2 / SCN-P08-038: 14-day stability hysteresis filter suppressing oscillating recommendations.
- WP-08.3 / SCN-P07-039: Cost vs Risk Pareto frontier solver eliminating dominated candidates.
- WP-08.4: Recommendation lifecycle state machine
  (GENERATED, APPROVED, EXECUTING, VERIFIED, REJECTED, ROLLED_BACK).
- WP-08.5: Execution framework:
  - SCN-P07-040: Safe dry-run execution workflow with zero cloud mutation.
  - SCN-P07-041: Automatic rollback trigger upon post-intervention anomaly.
  - SCN-P07-2-020: Missing cost metadata guard on unpriced resource SKUs.
  - SCN-P07-2-021: Rapid action execution concurrency mutex lock.
  - SCN-P07-2-022: Post-intervention window shortening error handling.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar

from veltrix_daemon.resources.models import RightsizingRecommendation
from veltrix_daemon.simulation.models import (
    OptimizationAction,
    ParetoCandidate,
    RecommendationState,
)

logger = logging.getLogger("veltrix_daemon.simulation.optimizer")


class OptimizationError(Exception):
    """Base exception for rightsizing optimization failures."""


class InvalidStateTransitionError(OptimizationError):
    """Raised when an illegal lifecycle transition is attempted."""


class ConcurrencyMutexLockedError(OptimizationError):
    """Raised when concurrent execution is attempted on a locked recommendation."""


class MissingCostMetadataError(OptimizationError):
    """Raised when target resource SKU lacks cost pricing metadata."""


class PostInterventionWindowShorteningError(OptimizationError):
    """Raised when verification is attempted before post-intervention observation window elapses."""


class HysteresisSuppressionError(OptimizationError):
    """Raised when recommendation is suppressed due to oscillating workload metrics."""


def solve_pareto_frontier(candidates: list[ParetoCandidate]) -> list[ParetoCandidate]:
    """Prune dominated candidates on Cost vs Risk/Headroom Pareto frontier (WP-08.3, SCN-P07-039).

    Objectives:
    1. Minimize Monthly Cost (USD)
    2. Maximize Headroom Fraction (lower risk)

    Candidate A is dominated by Candidate B if:
    Cost(B) <= Cost(A) and Headroom(B) >= Headroom(A) with at least one strict inequality.
    """
    n = len(candidates)
    if n <= 1:
        return candidates

    # Initialize all as not dominated
    for c in candidates:
        c.is_dominated = False

    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            cand_a = candidates[i]
            cand_b = candidates[j]

            # Does B dominate A?
            b_costs_less_or_equal = cand_b.monthly_cost_usd <= cand_a.monthly_cost_usd
            b_has_more_or_equal_hd = cand_b.headroom >= cand_a.headroom
            b_is_strictly_better = (
                cand_b.monthly_cost_usd < cand_a.monthly_cost_usd
                or cand_b.headroom > cand_a.headroom
            )

            if b_costs_less_or_equal and b_has_more_or_equal_hd and b_is_strictly_better:
                cand_a.is_dominated = True
                break

    return [c for c in candidates if not c.is_dominated]


def check_stability_hysteresis(
    historical_actions: list[dict[str, Any]],
    current_direction: str,  # "DOWNSIZE" or "UPSIZE"
    observation_days: int = 14,
    evaluation_time: datetime | None = None,
) -> bool:
    """Evaluate 14-day stability hysteresis filter (WP-08.2, SCN-P08-038).

    Returns True if recommendation is safe to generate, or False if suppressed by hysteresis.
    """
    now = evaluation_time or datetime.now(UTC)
    cutoff = now - timedelta(days=observation_days)

    recent_actions = [
        act for act in historical_actions if datetime.fromisoformat(act["timestamp"]) >= cutoff
    ]

    for act in recent_actions:
        past_direction = act.get("direction")
        # If the workload oscillated between upsize and downsize within the window
        if past_direction and past_direction != current_direction:
            logger.info(
                "Workload oscillation detected: past %s vs current %s within %d days",
                past_direction,
                current_direction,
                observation_days,
            )
            return False

    return True


class RightsizingOptimizerEngine:
    """Coordinates Pareto rightsizing, headroom enforcement, and safe execution."""

    _shared_locks: ClassVar[dict[str, str]] = {}

    def __init__(self, mandatory_headroom_buffer: float = 0.25) -> None:
        self.mandatory_headroom_buffer = mandatory_headroom_buffer
        # In-memory execution mutex locks: resource_id -> action_id
        self._active_locks = self._shared_locks

    @classmethod
    def clear_locks(cls) -> None:
        """Clear all active execution mutex locks."""
        cls._shared_locks.clear()

    def validate_cost_metadata(self, sku_pricing: Decimal | None) -> None:
        """Enforce guard against missing or zero cost metadata (SCN-P07-2-020)."""
        if sku_pricing is None or sku_pricing <= Decimal("0.00"):
            raise MissingCostMetadataError(
                "Recommendation generation prohibited: Missing or zero cost metadata."
            )

    def evaluate_candidate_headroom(
        self,
        p99_demand: float,
        proposed_capacity: float,
    ) -> float:
        """Enforce mandatory >= 25% peak headroom invariant (WP-08.1, SCN-P07-037)."""
        if proposed_capacity <= 0:
            raise OptimizationError("Proposed capacity must be strictly greater than 0.")

        headroom = 1.0 - (p99_demand / proposed_capacity)
        if headroom < self.mandatory_headroom_buffer:
            raise OptimizationError(
                f"Proposed capacity {proposed_capacity} yields headroom {headroom:.4f}, "
                f"violating mandatory {self.mandatory_headroom_buffer:.2f} headroom buffer."
            )
        return round(headroom, 4)

    def transition_state(
        self,
        current_state: RecommendationState,
        target_state: RecommendationState,
    ) -> RecommendationState:
        """Validate state transition according to recommendation state machine (WP-08.4)."""
        allowed_transitions = {
            RecommendationState.GENERATED: {
                RecommendationState.APPROVED,
                RecommendationState.REJECTED,
            },
            RecommendationState.APPROVED: {
                RecommendationState.EXECUTING,
                RecommendationState.REJECTED,
            },
            RecommendationState.EXECUTING: {
                RecommendationState.VERIFIED,
                RecommendationState.ROLLED_BACK,
            },
            RecommendationState.VERIFIED: set(),
            RecommendationState.REJECTED: set(),
            RecommendationState.ROLLED_BACK: set(),
        }

        if target_state not in allowed_transitions.get(current_state, set()):
            raise InvalidStateTransitionError(
                f"Illegal state transition from '{current_state.value}' to '{target_state.value}'."
            )
        return target_state

    def execute_dry_run(
        self,
        recommendation: RightsizingRecommendation,
        action_id: str | None = None,
    ) -> OptimizationAction:
        """Execute safe recommendation dry-run workflow with zero cloud mutation (SCN-P07-040)."""
        res_id = recommendation.resource_id
        action_uuid = action_id or f"act_{uuid.uuid4().hex[:12]}"

        # Concurrency mutex lock check (SCN-P07-2-021)
        if res_id in self._active_locks and self._active_locks[res_id] != action_uuid:
            raise ConcurrencyMutexLockedError(
                f"Resource '{res_id}' is already locked by action '{self._active_locks[res_id]}'."
            )

        # Acquire lock
        self._active_locks[res_id] = action_uuid

        now_str = datetime.now(UTC).isoformat()
        manifest = {
            "dry_run": True,
            "target_resource_id": res_id,
            "current_profile": recommendation.current_profile,
            "recommended_profile": recommendation.recommended_profile,
            "projected_monthly_savings_usd": recommendation.net_monthly_savings,
            "execution_plan_hcl": (
                f'# Dry-Run Execution Plan\nresource "ibm_is_instance" "{res_id}" {{\n'
                f'  profile = "{recommendation.recommended_profile}"\n}}'
            ),
            "cloud_mutation_status": "ZERO_MUTATION_DRY_RUN_VERIFIED",
        }

        return OptimizationAction(
            id=action_uuid,
            organization_id=recommendation.organization_id,
            recommendation_id=recommendation.id,
            resource_id=res_id,
            state=RecommendationState.EXECUTING,
            dry_run=True,
            execution_lock=action_uuid,
            intervention_timestamp=now_str,
            post_intervention_window_days=14,
            rollback_reason=None,
            rollback_triggered=False,
            manifest=manifest,
            created_at=now_str,
            updated_at=now_str,
        )

    def trigger_rollback(
        self,
        action: OptimizationAction,
        anomaly_reason: str,
    ) -> OptimizationAction:
        """Trigger automated rollback upon post-intervention anomaly (WP-08.5, SCN-P07-041)."""
        if action.state != RecommendationState.EXECUTING:
            raise InvalidStateTransitionError(
                f"Rollback only allowed from EXECUTING state, current is '{action.state.value}'."
            )

        # Release lock upon rollback
        if action.resource_id in self._active_locks:
            del self._active_locks[action.resource_id]

        action.state = RecommendationState.ROLLED_BACK
        action.rollback_triggered = True
        action.rollback_reason = anomaly_reason
        action.updated_at = datetime.now(UTC).isoformat()
        logger.warning(
            "Automated rollback triggered for action %s on resource %s: %s",
            action.id,
            action.resource_id,
            anomaly_reason,
        )
        return action

    def verify_intervention(
        self,
        action: OptimizationAction,
        current_time: datetime | None = None,
    ) -> OptimizationAction:
        """Verify successful intervention after full observation window elapses (SCN-P07-2-022)."""
        if action.state != RecommendationState.EXECUTING:
            raise InvalidStateTransitionError(
                f"Verification requires EXECUTING state, current is '{action.state.value}'."
            )

        now = current_time or datetime.now(UTC)
        if action.intervention_timestamp is None:
            raise PostInterventionWindowShorteningError("Intervention timestamp is missing.")

        intervention_dt = datetime.fromisoformat(action.intervention_timestamp)
        if intervention_dt.tzinfo is None and now.tzinfo is not None:
            intervention_dt = intervention_dt.replace(tzinfo=UTC)
        elif intervention_dt.tzinfo is not None and now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        elapsed_days = (now - intervention_dt).total_seconds() / 86400.0

        if elapsed_days < action.post_intervention_window_days:
            raise PostInterventionWindowShorteningError(
                f"Post-intervention window not satisfied: elapsed {elapsed_days:.1f} days, "
                f"required {action.post_intervention_window_days} days. Verification prohibited."
            )

        # Release lock upon successful verification
        if action.resource_id in self._active_locks:
            del self._active_locks[action.resource_id]

        action.state = RecommendationState.VERIFIED
        action.updated_at = now.isoformat()
        return action
