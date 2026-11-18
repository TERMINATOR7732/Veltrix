"""Resource Intelligence, Inventory, Topology & Rightsizing Models."""

from __future__ import annotations

import enum
from typing import Any

from pydantic import BaseModel, Field


class ResourceType(enum.StrEnum):
    """Supported IBM Cloud Resource Types."""

    IBM_VPC_INSTANCE = "ibm_vpc_instance"
    IBM_BARE_METAL_SERVER = "ibm_bare_metal_server"
    IBM_DEDICATED_HOST = "ibm_dedicated_host"
    IBM_VPC_VOLUME = "ibm_vpc_volume"
    IBM_FILE_SHARE = "ibm_file_share"
    IBM_COS_BUCKET = "ibm_cos_bucket"
    IBM_FLOATING_IP = "ibm_floating_ip"
    IBM_PUBLIC_GATEWAY = "ibm_public_gateway"
    IBM_LOAD_BALANCER = "ibm_load_balancer"
    IBM_K8S_CLUSTER = "ibm_k8s_cluster"
    IBM_K8S_WORKER_NODE = "ibm_k8s_worker_node"
    IBM_NETWORK_INTERFACE = "ibm_network_interface"
    IBM_STORAGE_SNAPSHOT = "ibm_storage_snapshot"


class RelationshipType(enum.StrEnum):
    """Topological Relationship Edge Types."""

    ATTACHED_TO = "ATTACHED_TO"
    CONTAINS = "CONTAINS"
    ROUTES_TO = "ROUTES_TO"
    PROTECTS = "PROTECTS"
    REPLACED_BY = "REPLACED_BY"


class DiscoveryState(enum.StrEnum):
    """Dimension 1: Inventory Discovery State."""

    DISCOVERED = "DISCOVERED"
    ACTIVE = "ACTIVE"
    DELETED_FROM_PROVIDER = "DELETED_FROM_PROVIDER"
    STALE_OBSERVATION = "STALE_OBSERVATION"


class AttachmentState(enum.StrEnum):
    """Dimension 2: Topology Attachment State."""

    ATTACHED = "ATTACHED"
    UNATTACHED = "UNATTACHED"
    PARTIALLY_ATTACHED = "PARTIALLY_ATTACHED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class UtilizationState(enum.StrEnum):
    """Dimension 3: Utilization State."""

    COMPLETELY_IDLE = "COMPLETELY_IDLE"
    MOSTLY_IDLE = "MOSTLY_IDLE"
    UNDERUTILIZED = "UNDERUTILIZED"
    BURSTY_LOW_AVERAGE = "BURSTY_LOW_AVERAGE"
    SEASONALLY_ACTIVE = "SEASONALLY_ACTIVE"
    NORMAL_UTILIZATION = "NORMAL_UTILIZATION"
    UNKNOWN_UTILIZATION = "UNKNOWN_UTILIZATION"
    INSUFFICIENT_TELEMETRY = "INSUFFICIENT_TELEMETRY"


class SizingState(enum.StrEnum):
    """Dimension 4: Optimization Sizing State."""

    OVERSIZED = "OVERSIZED"
    OPTIMAL = "OPTIMAL"
    UNDERPROVISIONED = "UNDERPROVISIONED"
    UNVERIFIED = "UNVERIFIED"


class BillingState(enum.StrEnum):
    """Dimension 5: Billing Reconciliation State."""

    BILLED_AND_DISCOVERED = "BILLED_AND_DISCOVERED"
    BILLED_UNINVENTORIED = "BILLED_UNINVENTORIED"
    INVENTORIED_UNBILLED = "INVENTORIED_UNBILLED"
    INACTIVE_HISTORICAL = "INACTIVE_HISTORICAL"


class TelemetryProvenance(enum.StrEnum):
    """Telemetry Origin & In-Guest Boundary Classification."""

    PROVIDER_NATIVE = "PROVIDER_NATIVE"
    IN_GUEST_AGENT = "IN_GUEST_AGENT"
    IMPORTED_MONITORING = "IMPORTED_MONITORING"
    USER_SUPPLIED = "USER_SUPPLIED"
    UNAVAILABLE = "UNAVAILABLE"


class WorkloadClass(enum.StrEnum):
    """Workload Safety Headroom Classes."""

    LATENCY_SENSITIVE = "LATENCY_SENSITIVE"  # 40-50% Headroom
    STANDARD_PRODUCTION = "STANDARD_PRODUCTION"  # 25% Headroom
    NON_PRODUCTION_DEV = "NON_PRODUCTION_DEV"  # 15% Headroom
    BATCH = "BATCH"  # 10% Headroom


class RiskTier(enum.StrEnum):
    """Rightsizing Capacity Risk Tiers."""

    SAFE = "SAFE"
    LOW_RISK = "LOW_RISK"
    MODERATE_RISK = "MODERATE_RISK"
    HIGH_RISK = "HIGH_RISK"
    UNSAFE = "UNSAFE"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class OrphanState(enum.StrEnum):
    """Multi-Poll Orphan Stage Classification."""

    POTENTIAL_ORPHAN = "POTENTIAL_ORPHAN"  # < 48 hours
    PROBABLE_ORPHAN = "PROBABLE_ORPHAN"  # 48h to 7d
    CONFIRMED_ORPHAN = "CONFIRMED_ORPHAN"  # >= 7 days continuous
    PENDING_REVALIDATION = "PENDING_REVALIDATION"
    NOT_ORPHANED_ACTIVE_TELEMETRY = "NOT_ORPHANED_ACTIVE_TELEMETRY"


class CanonicalResourceIdentity(BaseModel):
    """Canonical representation of an infrastructure asset."""

    id: str = Field(description="Internal Veltrix UUID")
    organization_id: str
    cloud_account_id: str | None = None
    crn: str = Field(description="IBM Cloud Resource Name (CRN)")
    provider_native_id: str
    name: str
    resource_type: ResourceType
    region: str
    zone: str | None = None
    status: str
    discovery_state: DiscoveryState = DiscoveryState.ACTIVE
    attachment_state: AttachmentState = AttachmentState.NOT_APPLICABLE
    utilization_state: UtilizationState = UtilizationState.UNKNOWN_UTILIZATION
    sizing_state: SizingState = SizingState.UNVERIFIED
    billing_state: BillingState = BillingState.BILLED_AND_DISCOVERED
    configuration: dict[str, Any] = Field(default_factory=dict)
    tags: dict[str, str] = Field(default_factory=dict)
    first_seen_at: str
    last_seen_at: str
    is_deleted_from_provider: bool = False


class ResourceRelationship(BaseModel):
    """Directed topological dependency edge."""

    id: str
    organization_id: str
    source_resource_id: str
    target_resource_id: str
    relationship_type: RelationshipType
    is_active: bool = True
    observed_at: str


class MetricSample(BaseModel):
    """Raw high-frequency metric point."""

    id: str | None = None
    organization_id: str
    resource_id: str
    metric_name: str
    timestamp: str  # ISO 8601
    value: float
    unit: str
    provenance: TelemetryProvenance = TelemetryProvenance.PROVIDER_NATIVE


class MetricRollup15m(BaseModel):
    """15-minute aggregated metric bucket."""

    id: str | None = None
    organization_id: str
    resource_id: str
    metric_name: str
    bucket_start: str  # ISO 8601
    min_value: float
    max_value: float
    avg_value: float
    sample_count: int
    sum_value: float


class UtilizationProfile(BaseModel):
    """Non-parametric utilization statistics and burstiness profile."""

    resource_id: str
    observation_start: str
    observation_end: str
    sample_count: int
    p50_cpu: float
    p95_cpu: float
    p99_cpu: float
    peak_cpu: float
    p50_memory: float | None = None
    p95_memory: float | None = None
    p99_memory: float | None = None
    peak_memory: float | None = None
    p99_iops: float | None = None
    peak_iops: float | None = None
    p99_network_bytes: float | None = None
    burstiness_beta: float = Field(description="Ratio of P99 to P50 utilization")
    is_bursty: bool = False
    is_downsize_protected: bool = False
    utilization_state: UtilizationState
    limiting_dimension: str
    warnings: list[str] = Field(default_factory=list)


class OrphanFinding(BaseModel):
    """Evidence package for an orphaned cloud asset."""

    id: str
    organization_id: str
    resource_id: str
    resource_name: str
    resource_type: ResourceType
    category: str
    orphan_state: OrphanState
    observation_window_hours: float
    polls_observed: int
    gross_run_rate_usd: str
    net_avoidable_savings_usd: str
    has_commitment_lock: bool = False
    evidence: dict[str, Any] = Field(default_factory=dict)
    detected_at: str
    status: str = "NEW"


class RightsizingRecommendation(BaseModel):
    """Rightsizing candidate configuration and evidence."""

    id: str
    organization_id: str
    resource_id: str
    resource_name: str
    current_profile: str
    recommended_profile: str
    workload_class: WorkloadClass
    risk_tier: RiskTier
    current_cost_monthly: str
    projected_cost_monthly: str
    net_monthly_savings: str
    cpu_headroom: float
    ram_headroom: float
    evidence: dict[str, Any] = Field(default_factory=dict)
    status: str = "GENERATED"
    created_at: str
