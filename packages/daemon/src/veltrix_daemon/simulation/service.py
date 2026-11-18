"""Simulation & Optimization Service Layer enforcing multi-tenant authorization.

Coordinates:
- In-memory DuckDB sandbox lifecycle.
- Deterministic counterfactual simulation scenarios (SIM-01 to SIM-12).
- BFD-Lex container bin-packing sandbox.
- Rightsizing Pareto optimization, dry-run execution, and automated rollback triggers.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from veltrix_daemon.resources.models import RightsizingRecommendation
from veltrix_daemon.security.models import (
    InternalWorkerContext,
    Permission,
    TenantContext,
)
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError
from veltrix_daemon.security.services import SecretService
from veltrix_daemon.simulation.binpacking import BinPackingEngine
from veltrix_daemon.simulation.counterfactual import CounterfactualSimulator
from veltrix_daemon.simulation.models import (
    BinPackingPlan,
    CounterfactualResult,
    OptimizationAction,
    PodRequest,
    RecommendationState,
    SimulationScenario,
    SimulationScenarioType,
    SimulationStatus,
    WorkerNode,
)
from veltrix_daemon.simulation.optimizer import (
    RightsizingOptimizerEngine,
)
from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.simulation.service")


def enforce_simulation_authorization(
    organization_id: str,
    required_permission: Permission,
    worker_operation: str,
    context: TenantContext | InternalWorkerContext | None,
    secret_service: SecretService | None = None,
) -> None:
    """Enforce tenant context authorization and check permissions for simulation."""
    if context is None:
        raise AuthorizationError(
            f"Tenant authorization failed: No security context for org '{organization_id}'."
        )

    if isinstance(context, TenantContext):
        if context.organization_id != organization_id:
            raise AuthorizationError(
                f"Tenant isolation violation: context organization '{context.organization_id}' "
                f"does not match requested organization '{organization_id}'."
            )
        if required_permission not in context.permissions:
            raise AccessDeniedError(context.role, required_permission)
        return

    if isinstance(context, InternalWorkerContext):
        if context.organization_id != organization_id:
            raise AuthorizationError(
                f"Worker cross-tenant violation: worker org '{context.organization_id}' "
                f"does not match requested org '{organization_id}'."
            )
        if secret_service is not None:
            secret_service.verify_worker_context(
                context=context,
                organization_id=organization_id,
                operation=worker_operation,
            )
        elif worker_operation not in context.allowed_operations:
            raise AuthorizationError(
                f"Worker operation '{worker_operation}' not in permitted capabilities."
            )
        return

    raise AuthorizationError("Unknown security context type.")


class SimulationService:
    """Coordinates counterfactual simulations, container bin-packing, and execution."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        secret_service: SecretService | None = None,
    ) -> None:
        self.db = db_manager
        self.secret_service = secret_service
        self.optimizer = RightsizingOptimizerEngine()

    # --- 1. Scenario Lifecycle & Counterfactual Simulation ---

    def create_scenario(
        self,
        organization_id: str,
        name: str,
        scenario_type: SimulationScenarioType,
        target_resource_ids: list[str],
        parameters: dict[str, Any],
        context: TenantContext | InternalWorkerContext | None,
    ) -> SimulationScenario:
        """Create a what-if simulation scenario."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="simulations:create",
            context=context,
            secret_service=self.secret_service,
        )

        scenario_id = f"sim_{uuid.uuid4().hex[:12]}"
        now_str = datetime.now(UTC).isoformat()

        scenario = SimulationScenario(
            id=scenario_id,
            organization_id=organization_id,
            name=name,
            scenario_type=scenario_type,
            status=SimulationStatus.DRAFT,
            target_resource_ids=target_resource_ids,
            parameters=parameters,
            baseline_snapshot={},
            result={},
            sha256_digest="",
            created_at=now_str,
            completed_at=None,
        )

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO simulation_scenarios (
                    id, organization_id, name, scenario_type, status,
                    target_resource_ids, parameters_json, baseline_snapshot_json,
                    result_json, sha256_digest, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    scenario.id,
                    scenario.organization_id,
                    scenario.name,
                    scenario.scenario_type.value,
                    scenario.status.value,
                    json.dumps(scenario.target_resource_ids),
                    json.dumps(scenario.parameters),
                    json.dumps(scenario.baseline_snapshot),
                    json.dumps(scenario.result),
                    scenario.sha256_digest,
                    scenario.created_at,
                    scenario.completed_at,
                ),
            )

        return scenario

    def run_counterfactual_compute(
        self,
        organization_id: str,
        scenario_id: str,
        resource_id: str,
        current_vcpus: float,
        current_ram_gib: float,
        proposed_vcpus: float,
        proposed_ram_gib: float,
        observed_cpu_utilization: list[float],
        observed_ram_utilization: list[float],
        context: TenantContext | InternalWorkerContext | None,
        surge_multiplier: float = 1.0,
        current_monthly_cost: Decimal = Decimal("0.00"),
        proposed_monthly_cost: Decimal = Decimal("0.00"),
    ) -> CounterfactualResult:
        """Run compute downsize/upsize simulation in memory and record outcome."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="simulations:run",
            context=context,
            secret_service=self.secret_service,
        )

        result = CounterfactualSimulator.simulate_compute_instance(
            resource_id=resource_id,
            current_vcpus=current_vcpus,
            current_ram_gib=current_ram_gib,
            proposed_vcpus=proposed_vcpus,
            proposed_ram_gib=proposed_ram_gib,
            observed_cpu_utilization=observed_cpu_utilization,
            observed_ram_utilization=observed_ram_utilization,
            surge_multiplier=surge_multiplier,
            current_monthly_cost=current_monthly_cost,
            proposed_monthly_cost=proposed_monthly_cost,
        )

        now_str = datetime.now(UTC).isoformat()
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE simulation_scenarios
                SET status = 'COMPLETED',
                    result_json = ?,
                    sha256_digest = ?,
                    completed_at = ?
                WHERE id = ? AND organization_id = ?;
                """,
                (
                    json.dumps(result.model_dump()),
                    result.sha256_manifest,
                    now_str,
                    scenario_id,
                    organization_id,
                ),
            )

        return result

    def get_scenario(
        self,
        organization_id: str,
        scenario_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> SimulationScenario | None:
        """Retrieve simulation scenario by ID."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="simulations:get",
            context=context,
            secret_service=self.secret_service,
        )

        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, organization_id, name, scenario_type, status,
                       target_resource_ids, parameters_json, baseline_snapshot_json,
                       result_json, sha256_digest, created_at, completed_at
                FROM simulation_scenarios
                WHERE id = ? AND organization_id = ?;
                """,
                (scenario_id, organization_id),
            )
            row = cursor.fetchone()
            if not row:
                return None

            return SimulationScenario(
                id=row[0],
                organization_id=row[1],
                name=row[2],
                scenario_type=SimulationScenarioType(row[3]),
                status=SimulationStatus(row[4]),
                target_resource_ids=json.loads(row[5]),
                parameters=json.loads(row[6]),
                baseline_snapshot=json.loads(row[7]),
                result=json.loads(row[8]),
                sha256_digest=row[9],
                created_at=str(row[10]),
                completed_at=str(row[11]) if row[11] else None,
            )

    # --- 2. Container Bin-Packing Sandbox ---

    def run_binpacking(
        self,
        organization_id: str,
        cluster_id: str,
        nodes: list[WorkerNode],
        pods: list[PodRequest],
        context: TenantContext | InternalWorkerContext | None,
    ) -> BinPackingPlan:
        """Execute container bin-packing and persist plan."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="binpacking:run",
            context=context,
            secret_service=self.secret_service,
        )

        engine = BinPackingEngine(nodes)
        plan = engine.pack(pods=pods, cluster_id=cluster_id, organization_id=organization_id)

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO binpacking_placement_plans (
                    id, organization_id, cluster_id, status, initial_nodes_count,
                    optimized_nodes_count, removable_node_ids, placements_json,
                    unplaced_pods_json, monthly_savings_usd, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    plan.id,
                    organization_id,
                    cluster_id,
                    plan.status,
                    plan.initial_nodes_count,
                    plan.optimized_nodes_count,
                    json.dumps(plan.removable_node_ids),
                    json.dumps(plan.placements),
                    json.dumps(plan.unplaced_pod_ids),
                    plan.monthly_savings_usd,
                    plan.created_at,
                ),
            )

        return plan

    # --- 3. Recommendation Execution & Rollback State Machine ---

    def execute_dry_run_action(
        self,
        organization_id: str,
        recommendation: RightsizingRecommendation,
        context: TenantContext | InternalWorkerContext | None,
    ) -> OptimizationAction:
        """Initiate dry-run execution with mutex lock and zero cloud mutation."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.RECS_APPROVE,
            worker_operation="actions:dry_run",
            context=context,
            secret_service=self.secret_service,
        )

        action = self.optimizer.execute_dry_run(recommendation)

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO optimization_actions (
                    id, organization_id, recommendation_id, resource_id, state,
                    dry_run, execution_lock, intervention_timestamp,
                    post_intervention_window_days, rollback_reason, rollback_triggered,
                    manifest_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    state = excluded.state,
                    execution_lock = excluded.execution_lock,
                    updated_at = excluded.updated_at;
                """,
                (
                    action.id,
                    organization_id,
                    action.recommendation_id,
                    action.resource_id,
                    action.state.value,
                    1 if action.dry_run else 0,
                    action.execution_lock,
                    action.intervention_timestamp,
                    action.post_intervention_window_days,
                    action.rollback_reason,
                    1 if action.rollback_triggered else 0,
                    json.dumps(action.manifest),
                    action.created_at,
                    action.updated_at,
                ),
            )

        return action

    def rollback_action(
        self,
        organization_id: str,
        action_id: str,
        anomaly_reason: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> OptimizationAction:
        """Trigger automated or manual rollback on an active action."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.RECS_APPROVE,
            worker_operation="actions:rollback",
            context=context,
            secret_service=self.secret_service,
        )

        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, organization_id, recommendation_id, resource_id, state,
                       dry_run, execution_lock, intervention_timestamp,
                       post_intervention_window_days, rollback_reason, rollback_triggered,
                       manifest_json, created_at, updated_at
                FROM optimization_actions
                WHERE id = ? AND organization_id = ?;
                """,
                (action_id, organization_id),
            )
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Action '{action_id}' not found.")

            action = OptimizationAction(
                id=row[0],
                organization_id=row[1],
                recommendation_id=row[2],
                resource_id=row[3],
                state=RecommendationState(row[4]),
                dry_run=bool(row[5]),
                execution_lock=row[6],
                intervention_timestamp=str(row[7]) if row[7] else None,
                post_intervention_window_days=row[8],
                rollback_reason=row[9],
                rollback_triggered=bool(row[10]),
                manifest=json.loads(row[11]),
                created_at=str(row[12]),
                updated_at=str(row[13]),
            )

        rolled_back_action = self.optimizer.trigger_rollback(action, anomaly_reason)

        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE optimization_actions
                SET state = ?,
                    rollback_triggered = ?,
                    rollback_reason = ?,
                    execution_lock = NULL,
                    updated_at = ?
                WHERE id = ? AND organization_id = ?;
                """,
                (
                    rolled_back_action.state.value,
                    1 if rolled_back_action.rollback_triggered else 0,
                    rolled_back_action.rollback_reason,
                    rolled_back_action.updated_at,
                    action_id,
                    organization_id,
                ),
            )

        return rolled_back_action
