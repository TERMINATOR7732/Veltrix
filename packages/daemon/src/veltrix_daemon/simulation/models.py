"""Domain models, Enums, and DTOs for Counterfactual Simulation and Optimization.

Implements MS-08 specifications:
- 12 canonical simulation scenarios (SIM-01 to SIM-12, Bin-Packing, Scheduling).
- BFD-Lex container bin-packing workload and worker node models.
- Counterfactual projection results with EVT saturation probability and SHA-256 manifests.
- Recommendation lifecycle state machine and dry-run execution actions.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SimulationScenarioType(StrEnum):
    """The twelve canonical simulation scenarios and specialized models."""

    SIM_01_DOWNSIZE_INSTANCE = "SIM-01"
    SIM_02_UPSIZE_INSTANCE = "SIM-02"
    SIM_03_REPLACE_FAMILY = "SIM-03"
    SIM_04_REMOVE_IDLE = "SIM-04"
    SIM_05_REDUCE_STORAGE = "SIM-05"
    SIM_06_CHANGE_STORAGE_TIER = "SIM-06"
    SIM_07_INCREASE_WORKER_CAPACITY = "SIM-07"
    SIM_08_REDUCE_WORKER_CAPACITY = "SIM-08"
    SIM_09_ADJUST_CONTAINER_REQUESTS = "SIM-09"
    SIM_10_REDISTRIBUTE_WORKLOADS = "SIM-10"
    SIM_11_SCHEDULED_SHUTDOWN = "SIM-11"
    SIM_12_DEMAND_SURGE = "SIM-12"
    BINPACKING = "BINPACKING"
    CUSTOM = "CUSTOM"


class SimulationStatus(StrEnum):
    """Lifecycle states of a simulation scenario run."""

    DRAFT = "DRAFT"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class RecommendationState(StrEnum):
    """Recommendation lifecycle state machine (WP-08.4)."""

    GENERATED = "GENERATED"
    APPROVED = "APPROVED"
    EXECUTING = "EXECUTING"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    ROLLED_BACK = "ROLLED_BACK"


class PodRequest(BaseModel):
    """Container / Pod workload demand for bin-packing."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    namespace: str = "default"
    cpu_mcpu: int = Field(gt=0, description="CPU request in millicores (e.g. 1000m = 1 core)")
    memory_bytes: int = Field(gt=0, description="Memory request in bytes")
    node_selector: dict[str, str] = Field(default_factory=dict)
    anti_affinity_keys: list[str] = Field(
        default_factory=list, description="Keys prohibiting co-location on same node"
    )
    topology_spread_key: str | None = None  # e.g. "topology.kubernetes.io/zone"
    max_skew: int = 1
    pv_zone: str | None = None  # Persistent volume availability zone affinity
    deployment_name: str | None = None


class WorkerNode(BaseModel):
    """Kubernetes / OpenShift worker node representation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    zone: str
    architecture: str = "amd64"
    raw_cpu_cores: float
    raw_memory_gib: float
    allocatable_cpu_mcpu: int
    allocatable_memory_bytes: int
    monthly_cost_usd: Decimal = Decimal("0.00")
    used_cpu_mcpu: int = 0
    used_memory_bytes: int = 0
    allocated_pod_ids: list[str] = Field(default_factory=list)


class BinPackingPlan(BaseModel):
    """Container placement plan and worker node consolidation outcome."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    cluster_id: str
    status: str = "OPTIMIZED"
    initial_nodes_count: int
    optimized_nodes_count: int
    removable_node_ids: list[str] = Field(default_factory=list)
    placements: dict[str, str] = Field(
        default_factory=dict, description="Mapping of pod_id -> node_id"
    )
    unplaced_pod_ids: list[str] = Field(default_factory=list)
    monthly_savings_usd: str = "0.00"
    created_at: str


class CounterfactualResult(BaseModel):
    """Simulated utilization projection, violation metrics, and manifest."""

    model_config = ConfigDict(from_attributes=True)

    scenario_code: str
    resource_id: str
    baseline_peak: float
    simulated_peak: float
    simulated_p99: float
    simulated_p95: float
    simulated_p50: float
    projected_headroom: float
    violation_interval_count: int
    oom_violation: bool
    saturation_probability: float | str  # Number or "SATURATION_PROBABILITY_UNAVAILABLE"
    is_safe: bool
    financial_impact_monthly_usd: str
    sha256_manifest: str


class SimulationScenario(BaseModel):
    """Simulation scenario entity tracking definition, inputs, and results."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    name: str
    scenario_type: SimulationScenarioType
    status: SimulationStatus = SimulationStatus.DRAFT
    target_resource_ids: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)
    baseline_snapshot: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    sha256_digest: str = ""
    created_at: str
    completed_at: str | None = None


class OptimizationAction(BaseModel):
    """Action tracking the execution, dry-run, and rollback of a recommendation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    recommendation_id: str
    resource_id: str
    state: RecommendationState = RecommendationState.GENERATED
    dry_run: bool = True
    execution_lock: str | None = None
    intervention_timestamp: str | None = None
    post_intervention_window_days: int = 14
    rollback_reason: str | None = None
    rollback_triggered: bool = False
    manifest: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str


class ParetoCandidate(BaseModel):
    """Candidate profile evaluated on Cost vs Risk / Headroom Pareto frontier."""

    model_config = ConfigDict(from_attributes=True)

    profile_name: str
    vcpus: int
    memory_gib: int
    monthly_cost_usd: Decimal
    headroom: float
    risk_tier: str
    is_dominated: bool = False
