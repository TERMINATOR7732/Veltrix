"""FastAPI route endpoints for Counterfactual Simulation and Rightsizing Execution.

Implements MS-08 API routes:
- /api/v1/organizations/{org_id}/simulations/scenarios: Scenario lifecycle management.
- /api/v1/organizations/{org_id}/simulations/counterfactual/compute: What-if compute projection.
- /api/v1/organizations/{org_id}/simulations/binpacking: Container bin-packing sandbox.
- /api/v1/organizations/{org_id}/optimizer/actions/dry-run: Safe dry-run execution.
- /api/v1/organizations/{org_id}/optimizer/actions/{action_id}/rollback: Automated/manual rollback.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from veltrix_daemon.api.dependencies import (
    RecsApproveDep,
    SimulationServiceDep,
    SimulationsRunDep,
)
from veltrix_daemon.resources.models import RightsizingRecommendation
from veltrix_daemon.security.models import TenantContext
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError
from veltrix_daemon.simulation.models import (
    BinPackingPlan,
    CounterfactualResult,
    OptimizationAction,
    PodRequest,
    SimulationScenario,
    SimulationScenarioType,
    WorkerNode,
)
from veltrix_daemon.simulation.optimizer import (
    ConcurrencyMutexLockedError,
    InvalidStateTransitionError,
    MissingCostMetadataError,
    OptimizationError,
    PostInterventionWindowShorteningError,
)

logger = logging.getLogger("veltrix_daemon.routes.simulation")

router = APIRouter(tags=["simulation"])


def _verify_org_match(org_id: str, context: TenantContext) -> None:
    if context.organization_id != org_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Tenant mismatch: Token org '{context.organization_id}' "
                f"does not match path '{org_id}'."
            ),
        )


# --- Request DTOs ---


class CreateScenarioRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scenario_type: SimulationScenarioType
    target_resource_ids: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)


class RunComputeSimulationRequest(BaseModel):
    scenario_id: str
    resource_id: str
    current_vcpus: float = Field(gt=0)
    current_ram_gib: float = Field(gt=0)
    proposed_vcpus: float = Field(gt=0)
    proposed_ram_gib: float = Field(gt=0)
    observed_cpu_utilization: list[float] = Field(min_length=1)
    observed_ram_utilization: list[float] = Field(min_length=1)
    surge_multiplier: float = Field(default=1.0, ge=1.0, le=5.0)
    current_monthly_cost: Decimal = Field(default=Decimal("0.00"))
    proposed_monthly_cost: Decimal = Field(default=Decimal("0.00"))


class RunBinPackingRequest(BaseModel):
    cluster_id: str
    nodes: list[WorkerNode] = Field(min_length=1)
    pods: list[PodRequest] = Field(default_factory=list)


class DryRunActionRequest(BaseModel):
    recommendation: RightsizingRecommendation


class RollbackActionRequest(BaseModel):
    anomaly_reason: str = Field(min_length=1, max_length=500)


# --- Endpoints ---


@router.post(
    "/api/v1/organizations/{org_id}/simulations/scenarios",
    response_model=SimulationScenario,
    status_code=status.HTTP_201_CREATED,
)
def create_scenario(
    org_id: str,
    payload: CreateScenarioRequest,
    context: SimulationsRunDep,
    service: SimulationServiceDep,
) -> SimulationScenario:
    _verify_org_match(org_id, context)
    try:
        return service.create_scenario(
            organization_id=org_id,
            name=payload.name,
            scenario_type=payload.scenario_type,
            target_resource_ids=payload.target_resource_ids,
            parameters=payload.parameters,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{org_id}/simulations/scenarios/{scenario_id}",
    response_model=SimulationScenario,
)
def get_scenario(
    org_id: str,
    scenario_id: str,
    context: SimulationsRunDep,
    service: SimulationServiceDep,
) -> SimulationScenario:
    _verify_org_match(org_id, context)
    try:
        scenario = service.get_scenario(org_id, scenario_id, context)
        if scenario is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Simulation scenario '{scenario_id}' not found.",
            )
        return scenario
    except HTTPException:
        raise
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{org_id}/simulations/counterfactual/compute",
    response_model=CounterfactualResult,
)
def run_compute_simulation(
    org_id: str,
    payload: RunComputeSimulationRequest,
    context: SimulationsRunDep,
    service: SimulationServiceDep,
) -> CounterfactualResult:
    _verify_org_match(org_id, context)
    try:
        return service.run_counterfactual_compute(
            organization_id=org_id,
            scenario_id=payload.scenario_id,
            resource_id=payload.resource_id,
            current_vcpus=payload.current_vcpus,
            current_ram_gib=payload.current_ram_gib,
            proposed_vcpus=payload.proposed_vcpus,
            proposed_ram_gib=payload.proposed_ram_gib,
            observed_cpu_utilization=payload.observed_cpu_utilization,
            observed_ram_utilization=payload.observed_ram_utilization,
            context=context,
            surge_multiplier=payload.surge_multiplier,
            current_monthly_cost=payload.current_monthly_cost,
            proposed_monthly_cost=payload.proposed_monthly_cost,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{org_id}/simulations/binpacking",
    response_model=BinPackingPlan,
)
def run_binpacking(
    org_id: str,
    payload: RunBinPackingRequest,
    context: SimulationsRunDep,
    service: SimulationServiceDep,
) -> BinPackingPlan:
    _verify_org_match(org_id, context)
    try:
        return service.run_binpacking(
            organization_id=org_id,
            cluster_id=payload.cluster_id,
            nodes=payload.nodes,
            pods=payload.pods,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{org_id}/optimizer/actions/dry-run",
    response_model=OptimizationAction,
)
def execute_dry_run(
    org_id: str,
    payload: DryRunActionRequest,
    context: RecsApproveDep,
    service: SimulationServiceDep,
) -> OptimizationAction:
    _verify_org_match(org_id, context)
    try:
        return service.execute_dry_run_action(
            organization_id=org_id,
            recommendation=payload.recommendation,
            context=context,
        )
    except ConcurrencyMutexLockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except MissingCostMetadataError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except OptimizationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{org_id}/optimizer/actions/{action_id}/rollback",
    response_model=OptimizationAction,
)
def rollback_action(
    org_id: str,
    action_id: str,
    payload: RollbackActionRequest,
    context: RecsApproveDep,
    service: SimulationServiceDep,
) -> OptimizationAction:
    _verify_org_match(org_id, context)
    try:
        return service.rollback_action(
            organization_id=org_id,
            action_id=action_id,
            anomaly_reason=payload.anomaly_reason,
            context=context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidStateTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PostInterventionWindowShorteningError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
