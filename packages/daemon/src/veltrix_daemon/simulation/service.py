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

from veltrix_daemon.resources.models import (
    CanonicalResourceIdentity,
    RightsizingRecommendation,
    RiskTier,
    WorkloadClass,
)
from veltrix_daemon.resources.profiler import profile_utilization
from veltrix_daemon.resources.rightsizing import RightsizingEngine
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
    ConcurrencyMutexLockedError,
    RightsizingOptimizerEngine,
    check_stability_hysteresis,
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

    # --- 3. Recommendation Lifecycle, Execution & Rollback State Machine ---

    def generate_rightsizing_recommendations(
        self,
        organization_id: str,
        workload_class: WorkloadClass = WorkloadClass.STANDARD_PRODUCTION,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[RightsizingRecommendation]:
        """Generate Pareto-optimized, headroom-constrained recommendations for tenant instances."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="optimizer:generate",
            context=context,
            secret_service=self.secret_service,
        )

        recommendations: list[RightsizingRecommendation] = []
        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, crn, provider_native_id, name, resource_type, region,
                       status, configuration_json, first_seen_at, last_seen_at
                FROM resources
                WHERE organization_id = ?
                  AND resource_type IN ('ibm_vpc_instance', 'compute_instance')
                  AND status != 'deleted';
                """,
                (organization_id,),
            )
            resource_rows = cursor.fetchall()

        rightsizing_engine = RightsizingEngine()

        for row in resource_rows:
            res_id = str(row[0])
            config = json.loads(row[7]) if row[7] else {}
            prof_name = config.get("profile", "bx2-4x16")

            # Validate cost metadata (SCN-P07-2-020)
            curr_prof_obj = rightsizing_engine.profile_map.get(prof_name)
            cost = curr_prof_obj.monthly_cost_usd if curr_prof_obj else None
            self.optimizer.validate_cost_metadata(cost)

            res = CanonicalResourceIdentity(
                id=res_id,
                organization_id=organization_id,
                crn=str(row[1]),
                provider_native_id=str(row[2]),
                name=str(row[3]),
                resource_type=row[4],
                region=str(row[5]),
                status=str(row[6]),
                configuration=config,
                first_seen_at=str(row[8]),
                last_seen_at=str(row[9]),
            )

            # Query historical actions for 14-day stability hysteresis (SCN-P08-038)
            with self.db.connection() as conn:
                cur = conn.execute(
                    """
                    SELECT intervention_timestamp, manifest_json, rollback_reason, state, created_at
                    FROM optimization_actions
                    WHERE organization_id = ? AND resource_id = ?
                    ORDER BY created_at ASC;
                    """,
                    (organization_id, res_id),
                )
                action_rows = cur.fetchall()

            historical_actions: list[dict[str, Any]] = []
            for a_row in action_rows:
                ts = str(a_row[0] or a_row[4])
                m = json.loads(a_row[1]) if a_row[1] else {}
                direction = m.get("direction", "DOWNSIZE")
                historical_actions.append({"timestamp": ts, "direction": direction})

            is_stable = check_stability_hysteresis(
                historical_actions=historical_actions,
                current_direction="DOWNSIZE",
                observation_days=14,
            )

            if not is_stable:
                logger.info(
                    "Recommendation for resource %s suppressed by 14-day stability hysteresis",
                    res_id,
                )
                continue

            # Load metrics for utilization profiling
            with self.db.connection() as conn:
                m_cur = conn.execute(
                    """
                    SELECT metric_name, value, timestamp
                    FROM resource_metric_samples
                    WHERE organization_id = ? AND resource_id = ?
                    ORDER BY timestamp ASC;
                    """,
                    (organization_id, res_id),
                )
                metric_rows = m_cur.fetchall()

            cpu_vals: list[float] = []
            mem_vals: list[float] = []
            iops_vals: list[float] = []
            net_vals: list[float] = []
            timestamps: list[str] = []

            for mr in metric_rows:
                m_name = str(mr[0]).lower()
                val = float(mr[1])
                ts = str(mr[2])
                timestamps.append(ts)
                if "cpu" in m_name:
                    cpu_vals.append(val)
                elif "mem" in m_name:
                    mem_vals.append(val)
                elif "iops" in m_name or "disk" in m_name:
                    iops_vals.append(val)
                elif "net" in m_name or "bytes" in m_name:
                    net_vals.append(val)

            start_ts = timestamps[0] if timestamps else ""
            end_ts = timestamps[-1] if timestamps else ""

            profile = profile_utilization(
                resource_id=res_id,
                cpu_series=cpu_vals,
                memory_series=mem_vals if mem_vals else None,
                iops_series=iops_vals if iops_vals else None,
                network_series=net_vals if net_vals else None,
                observation_start=start_ts,
                observation_end=end_ts,
            )

            rec = rightsizing_engine.evaluate_compute_instance(
                resource=res,
                profile=profile,
                workload_class=workload_class,
                current_profile_name=prof_name,
            )

            if rec is not None:
                with self.db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO rightsizing_recommendations (
                            id, organization_id, resource_id, current_profile,
                            recommended_profile, workload_class, risk_tier,
                            current_cost_monthly, projected_cost_monthly,
                            net_monthly_savings, cpu_headroom, ram_headroom,
                            evidence_json, status, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(id) DO UPDATE SET
                            recommended_profile = excluded.recommended_profile,
                            risk_tier = excluded.risk_tier,
                            current_cost_monthly = excluded.current_cost_monthly,
                            projected_cost_monthly = excluded.projected_cost_monthly,
                            net_monthly_savings = excluded.net_monthly_savings,
                            cpu_headroom = excluded.cpu_headroom,
                            ram_headroom = excluded.ram_headroom,
                            evidence_json = excluded.evidence_json,
                            status = excluded.status;
                        """,
                        (
                            rec.id,
                            organization_id,
                            rec.resource_id,
                            rec.current_profile,
                            rec.recommended_profile,
                            rec.workload_class.value,
                            rec.risk_tier.value,
                            rec.current_cost_monthly,
                            rec.projected_cost_monthly,
                            rec.net_monthly_savings,
                            rec.cpu_headroom,
                            rec.ram_headroom,
                            json.dumps(rec.evidence),
                            rec.status,
                            rec.created_at,
                        ),
                    )
                recommendations.append(rec)

        return recommendations

    def list_recommendations(
        self,
        organization_id: str,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[RightsizingRecommendation]:
        """List rightsizing recommendations with bounded pagination."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="recs:list",
            context=context,
            secret_service=self.secret_service,
        )

        query = """
            SELECT r.id, r.organization_id, r.resource_id, COALESCE(res.name, r.resource_id),
                   r.current_profile, r.recommended_profile, r.workload_class, r.risk_tier,
                   r.current_cost_monthly, r.projected_cost_monthly, r.net_monthly_savings,
                   r.cpu_headroom, r.ram_headroom, r.evidence_json, r.status, r.created_at
            FROM rightsizing_recommendations r
            LEFT JOIN resources res ON r.resource_id = res.id
            WHERE r.organization_id = ?
        """
        params: list[Any] = [organization_id]
        if status:
            query += " AND r.status = ?"
            params.append(status)
        query += " ORDER BY r.created_at DESC LIMIT ? OFFSET ?;"
        params.extend([max(1, min(limit, 200)), max(0, offset)])

        with self.db.connection() as conn:
            cursor = conn.execute(query, tuple(params))
            rows = cursor.fetchall()

        results: list[RightsizingRecommendation] = []
        for row in rows:
            results.append(
                RightsizingRecommendation(
                    id=str(row[0]),
                    organization_id=str(row[1]),
                    resource_id=str(row[2]),
                    resource_name=str(row[3]),
                    current_profile=str(row[4]),
                    recommended_profile=str(row[5]),
                    workload_class=WorkloadClass(row[6]),
                    risk_tier=RiskTier(row[7]),
                    current_cost_monthly=str(row[8]),
                    projected_cost_monthly=str(row[9]),
                    net_monthly_savings=str(row[10]),
                    cpu_headroom=float(row[11]),
                    ram_headroom=float(row[12]),
                    evidence=json.loads(row[13]) if row[13] else {},
                    status=str(row[14]),
                    created_at=str(row[15]),
                )
            )
        return results

    def get_recommendation(
        self,
        organization_id: str,
        recommendation_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> RightsizingRecommendation | None:
        """Retrieve single rightsizing recommendation by ID."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="recs:get",
            context=context,
            secret_service=self.secret_service,
        )

        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT r.id, r.organization_id, r.resource_id, COALESCE(res.name, r.resource_id),
                       r.current_profile, r.recommended_profile, r.workload_class, r.risk_tier,
                       r.current_cost_monthly, r.projected_cost_monthly, r.net_monthly_savings,
                       r.cpu_headroom, r.ram_headroom, r.evidence_json, r.status, r.created_at
                FROM rightsizing_recommendations r
                LEFT JOIN resources res ON r.resource_id = res.id
                WHERE r.id = ? AND r.organization_id = ?;
                """,
                (recommendation_id, organization_id),
            )
            row = cursor.fetchone()
            if not row:
                return None

            return RightsizingRecommendation(
                id=str(row[0]),
                organization_id=str(row[1]),
                resource_id=str(row[2]),
                resource_name=str(row[3]),
                current_profile=str(row[4]),
                recommended_profile=str(row[5]),
                workload_class=WorkloadClass(row[6]),
                risk_tier=RiskTier(row[7]),
                current_cost_monthly=str(row[8]),
                projected_cost_monthly=str(row[9]),
                net_monthly_savings=str(row[10]),
                cpu_headroom=float(row[11]),
                ram_headroom=float(row[12]),
                evidence=json.loads(row[13]) if row[13] else {},
                status=str(row[14]),
                created_at=str(row[15]),
            )

    def approve_recommendation(
        self,
        organization_id: str,
        recommendation_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> RightsizingRecommendation:
        """Approve recommendation (GENERATED -> APPROVED)."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.RECS_APPROVE,
            worker_operation="recs:approve",
            context=context,
            secret_service=self.secret_service,
        )

        rec = self.get_recommendation(organization_id, recommendation_id, context)
        if rec is None:
            raise ValueError(f"Recommendation '{recommendation_id}' not found.")

        current_state = RecommendationState(rec.status)
        new_state = self.optimizer.transition_state(current_state, RecommendationState.APPROVED)

        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE rightsizing_recommendations
                SET status = ?
                WHERE id = ? AND organization_id = ?;
                """,
                (new_state.value, recommendation_id, organization_id),
            )
            conn.execute(
                """
                UPDATE optimization_actions
                SET state = ?
                WHERE recommendation_id = ? AND organization_id = ?;
                """,
                (new_state.value, recommendation_id, organization_id),
            )

        rec.status = new_state.value
        return rec

    def reject_recommendation(
        self,
        organization_id: str,
        recommendation_id: str,
        reason: str = "Manual rejection",
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> RightsizingRecommendation:
        """Reject recommendation (GENERATED / APPROVED -> REJECTED)."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.RECS_APPROVE,
            worker_operation="recs:reject",
            context=context,
            secret_service=self.secret_service,
        )

        rec = self.get_recommendation(organization_id, recommendation_id, context)
        if rec is None:
            raise ValueError(f"Recommendation '{recommendation_id}' not found.")

        current_state = RecommendationState(rec.status)
        new_state = self.optimizer.transition_state(current_state, RecommendationState.REJECTED)

        # Release any in-memory lock
        if rec.resource_id in self.optimizer._active_locks:
            del self.optimizer._active_locks[rec.resource_id]

        rec.evidence["rejection_reason"] = reason

        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE rightsizing_recommendations
                SET status = ?, evidence_json = ?
                WHERE id = ? AND organization_id = ?;
                """,
                (new_state.value, json.dumps(rec.evidence), recommendation_id, organization_id),
            )
            conn.execute(
                """
                UPDATE optimization_actions
                SET state = ?, rollback_reason = ?, execution_lock = NULL
                WHERE recommendation_id = ? AND organization_id = ?;
                """,
                (new_state.value, reason, recommendation_id, organization_id),
            )

        rec.status = new_state.value
        return rec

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

        # Validate cost metadata
        curr_cost = Decimal(recommendation.current_cost_monthly)
        self.optimizer.validate_cost_metadata(curr_cost)

        # Check database for active execution lock on this resource (SCN-P07-2-021)
        with self.db.connection() as conn:
            cur = conn.execute(
                """
                SELECT id FROM optimization_actions
                WHERE organization_id = ? AND resource_id = ?
                  AND state = 'EXECUTING' AND execution_lock IS NOT NULL;
                """,
                (organization_id, recommendation.resource_id),
            )
            locked_row = cur.fetchone()
            if locked_row:
                raise ConcurrencyMutexLockedError(
                    f"Resource '{recommendation.resource_id}' is already locked "
                    f"by action '{locked_row[0]}'."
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
            conn.execute(
                """
                UPDATE rightsizing_recommendations
                SET status = 'EXECUTING'
                WHERE id = ? AND organization_id = ?;
                """,
                (recommendation.id, organization_id),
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
            conn.execute(
                """
                UPDATE rightsizing_recommendations
                SET status = 'ROLLED_BACK'
                WHERE id = ? AND organization_id = ?;
                """,
                (action.recommendation_id, organization_id),
            )

        return rolled_back_action

    def verify_action(
        self,
        organization_id: str,
        action_id: str,
        current_time: datetime | None = None,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> OptimizationAction:
        """Verify action completion after 14-day post-intervention observation window."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.RECS_APPROVE,
            worker_operation="actions:verify",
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
                id=str(row[0]),
                organization_id=str(row[1]),
                recommendation_id=str(row[2]),
                resource_id=str(row[3]),
                state=RecommendationState(row[4]),
                dry_run=bool(row[5]),
                execution_lock=row[6],
                intervention_timestamp=str(row[7]) if row[7] else None,
                post_intervention_window_days=int(row[8]),
                rollback_reason=row[9],
                rollback_triggered=bool(row[10]),
                manifest=json.loads(row[11]) if row[11] else {},
                created_at=str(row[12]),
                updated_at=str(row[13]),
            )

        verified_action = self.optimizer.verify_intervention(action, current_time)

        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE optimization_actions
                SET state = ?, execution_lock = NULL, updated_at = ?
                WHERE id = ? AND organization_id = ?;
                """,
                (
                    verified_action.state.value,
                    verified_action.updated_at,
                    action_id,
                    organization_id,
                ),
            )
            conn.execute(
                """
                UPDATE rightsizing_recommendations
                SET status = 'VERIFIED'
                WHERE id = ? AND organization_id = ?;
                """,
                (action.recommendation_id, organization_id),
            )

        return verified_action

    def list_actions(
        self,
        organization_id: str,
        state: str | None = None,
        limit: int = 50,
        offset: int = 0,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[OptimizationAction]:
        """List optimization actions with bounded pagination."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="actions:list",
            context=context,
            secret_service=self.secret_service,
        )

        query = """
            SELECT id, organization_id, recommendation_id, resource_id, state,
                   dry_run, execution_lock, intervention_timestamp,
                   post_intervention_window_days, rollback_reason, rollback_triggered,
                   manifest_json, created_at, updated_at
            FROM optimization_actions
            WHERE organization_id = ?
        """
        params: list[Any] = [organization_id]
        if state:
            query += " AND state = ?"
            params.append(state)
        query += " ORDER BY created_at DESC LIMIT ? OFFSET ?;"
        params.extend([max(1, min(limit, 200)), max(0, offset)])

        with self.db.connection() as conn:
            cursor = conn.execute(query, tuple(params))
            rows = cursor.fetchall()

        results: list[OptimizationAction] = []
        for row in rows:
            results.append(
                OptimizationAction(
                    id=str(row[0]),
                    organization_id=str(row[1]),
                    recommendation_id=str(row[2]),
                    resource_id=str(row[3]),
                    state=RecommendationState(row[4]),
                    dry_run=bool(row[5]),
                    execution_lock=row[6],
                    intervention_timestamp=str(row[7]) if row[7] else None,
                    post_intervention_window_days=int(row[8]),
                    rollback_reason=row[9],
                    rollback_triggered=bool(row[10]),
                    manifest=json.loads(row[11]) if row[11] else {},
                    created_at=str(row[12]),
                    updated_at=str(row[13]),
                )
            )
        return results

    def get_action(
        self,
        organization_id: str,
        action_id: str,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> OptimizationAction | None:
        """Retrieve single optimization action by ID."""
        enforce_simulation_authorization(
            organization_id=organization_id,
            required_permission=Permission.SIMULATIONS_RUN,
            worker_operation="actions:get",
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
                return None

            return OptimizationAction(
                id=str(row[0]),
                organization_id=str(row[1]),
                recommendation_id=str(row[2]),
                resource_id=str(row[3]),
                state=RecommendationState(row[4]),
                dry_run=bool(row[5]),
                execution_lock=row[6],
                intervention_timestamp=str(row[7]) if row[7] else None,
                post_intervention_window_days=int(row[8]),
                rollback_reason=row[9],
                rollback_triggered=bool(row[10]),
                manifest=json.loads(row[11]) if row[11] else {},
                created_at=str(row[12]),
                updated_at=str(row[13]),
            )
