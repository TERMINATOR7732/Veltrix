"""Orphaned Cloud Infrastructure Waste Detection Engine.

Implements Section 6 of Prompt, VELTRIX-ENG-09-ORPHANS, and Fixtures 01-04:
- Deterministic edge traversal across the infrastructure topology graph.
- 10 Orphan Detection Categories (unattached volumes, floating IPs, gateways, ALBs, etc.).
- Multi-poll observation window continuity:
  POTENTIAL_ORPHAN -> PROBABLE_ORPHAN -> CONFIRMED_ORPHAN.
- Active telemetry override protection (halts orphan classification on active I/O).
- Commitment-aware avoidable savings calculation ($0.00 on active commitment lock).
- Tag-based retention exemptions (retention: retain, backup: cold-standby, dr: disaster-recovery).
"""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal

from veltrix_daemon.resources.models import (
    CanonicalResourceIdentity,
    OrphanFinding,
    OrphanState,
    ResourceType,
)
from veltrix_daemon.resources.topology import TopologyGraph

logger = logging.getLogger("veltrix_daemon.resources.orphans")

# Standard Retention & Protection Tag Keys and Values
EXEMPTION_TAG_VALUES = {"retain", "cold-standby", "disaster-recovery", "protected"}
EXEMPTION_TAG_KEYS = {"retention", "backup", "dr", "protection"}


def is_retention_protected(tags: dict[str, str]) -> bool:
    """Check if resource carries explicit retention exemption tags."""
    for k, v in tags.items():
        k_lower = k.lower().strip()
        v_lower = str(v).lower().strip()
        if k_lower in EXEMPTION_TAG_KEYS and any(ex in v_lower for ex in EXEMPTION_TAG_VALUES):
            return True
        if "retain" in v_lower or "standby" in v_lower:
            return True
    return False


class OrphanDetectionEngine:
    """Evaluates multi-poll evidence across topological graph to detect abandoned assets."""

    def __init__(self) -> None:
        pass

    def evaluate_resource(
        self,
        resource: CanonicalResourceIdentity,
        graph: TopologyGraph,
        observation_window_hours: float,
        poll_count: int,
        gross_monthly_cost: Decimal = Decimal("0.00"),
        recent_iops: float | None = None,
        recent_network_bytes: float | None = None,
        has_commitment_lock: bool = False,
    ) -> OrphanFinding | None:
        """Evaluate a single resource against deterministic orphan rules and multi-poll windows."""
        # 1. Respect Explicit Retention Metadata
        if is_retention_protected(resource.tags):
            logger.info(
                "Resource %s exempted from orphan detection via retention tags", resource.id
            )
            return None

        # 2. Corroborating Telemetry Protection Invariant (Fixture 03)
        # If active telemetry exists (e.g. disk IOPS > 5), halt orphan classification
        if recent_iops is not None and recent_iops > 5.0:
            evidence = {
                "active_iops_observed": recent_iops,
                "warning": "INVENTORY_RELATIONSHIP_DESYNCHRONIZATION_WARNING",
                "reason": (
                    "Active I/O telemetry observed (> 5 IOPS) despite unattached graph state."
                ),
            }
            return OrphanFinding(
                id=f"orph_{uuid.uuid4().hex[:12]}",
                organization_id=resource.organization_id,
                resource_id=resource.id,
                resource_name=resource.name,
                resource_type=resource.resource_type,
                category="ACTIVE_TELEMETRY_PROTECTION",
                orphan_state=OrphanState.NOT_ORPHANED_ACTIVE_TELEMETRY,
                observation_window_hours=observation_window_hours,
                polls_observed=poll_count,
                gross_run_rate_usd=f"{gross_monthly_cost:.2f}",
                net_avoidable_savings_usd="0.00",
                has_commitment_lock=has_commitment_lock,
                evidence=evidence,
                detected_at=resource.last_seen_at,
                status="PROTECTED_BY_TELEMETRY",
            )

        # 3. Rule Evaluation by Resource Type
        is_candidate = False
        category = "UNKNOWN"
        min_hours_confirmed = 168.0  # 7 days default
        min_hours_probable = 48.0

        if resource.resource_type == ResourceType.IBM_VPC_VOLUME:
            # Category 01: Unattached Block Storage Volume
            if resource.status.lower() in ("available", "unattached") and graph.is_unattached(
                resource.id
            ):
                is_candidate = True
                category = "UNATTACHED_VPC_VOLUME"
                min_hours_confirmed = 168.0  # 7 calendar days (168 hours)
                min_hours_probable = 48.0

        elif resource.resource_type == ResourceType.IBM_FLOATING_IP:
            # Category 02: Unassociated Floating Public IP
            target = resource.configuration.get("target")
            if target is None and graph.is_unattached(resource.id):
                is_candidate = True
                category = "UNASSOCIATED_FLOATING_IP"
                min_hours_confirmed = 48.0  # 48 hours for public IPs
                min_hours_probable = 24.0

        elif resource.resource_type == ResourceType.IBM_PUBLIC_GATEWAY:
            # Category 07: Unassociated Public Gateway
            subnets = resource.configuration.get("subnets", [])
            if len(subnets) == 0 and graph.is_unattached(resource.id):
                is_candidate = True
                category = "UNASSOCIATED_PUBLIC_GATEWAY"
                min_hours_confirmed = 168.0
                min_hours_probable = 48.0

        elif resource.resource_type == ResourceType.IBM_LOAD_BALANCER:
            # Category 06: Empty Load Balancer
            pools = resource.configuration.get("pools", [])
            if len(pools) == 0 and graph.is_unattached(resource.id):
                is_candidate = True
                category = "EMPTY_LOAD_BALANCER"
                min_hours_confirmed = 168.0
                min_hours_probable = 48.0

        elif resource.resource_type == ResourceType.IBM_FILE_SHARE:
            # Category 05: Unmounted File Share
            mount_targets = resource.configuration.get("mount_targets", [])
            if len(mount_targets) == 0 and graph.is_unattached(resource.id):
                is_candidate = True
                category = "UNMOUNTED_FILE_SHARE"
                min_hours_confirmed = 336.0  # 14 days
                min_hours_probable = 72.0

        elif resource.resource_type == ResourceType.STORAGE:
            # Multi-Cloud Generic Storage
            if resource.status.lower() in ("available", "unattached") and graph.is_unattached(
                resource.id
            ):
                is_candidate = True
                category = "UNATTACHED_STORAGE"
                min_hours_confirmed = 168.0
                min_hours_probable = 48.0

        elif (
            resource.resource_type in (ResourceType.IBM_VPC_INSTANCE, ResourceType.COMPUTE)
            and resource.status.lower() in ("stopped", "inactive", "suspended", "shutoff")
            and graph.is_unattached(resource.id)
        ):
            # Stopped / Inactive Compute with no edges
            is_candidate = True
            category = "UNATTACHED_STOPPED_COMPUTE"
            min_hours_confirmed = 168.0
            min_hours_probable = 48.0

        # Additional Checks: Missing Parent or Required Ownership
        if not is_candidate and resource.parent_resource_id:
            parent_node = graph.get_resource(resource.parent_resource_id)
            if parent_node is None or parent_node.is_deleted_from_provider:
                is_candidate = True
                category = "MISSING_PARENT_REFERENCE"
                min_hours_confirmed = 48.0
                min_hours_probable = 24.0

        if not is_candidate and resource.configuration.get("require_ownership", False):
            has_owner = bool(
                resource.owner
                or resource.tags.get("owner")
                or resource.tags.get("team")
                or resource.tags.get("project")
            )
            if not has_owner:
                is_candidate = True
                category = "MISSING_REQUIRED_OWNERSHIP"
                min_hours_confirmed = 48.0
                min_hours_probable = 24.0

        if not is_candidate:
            return None

        # 4. Multi-Poll Window & Stage Classification (Section 3 of SPEC-09)
        if observation_window_hours >= min_hours_confirmed:
            stage = OrphanState.CONFIRMED_ORPHAN
        elif observation_window_hours >= min_hours_probable:
            stage = OrphanState.PROBABLE_ORPHAN
        else:
            stage = OrphanState.POTENTIAL_ORPHAN

        # 5. Commitment-Aware Financial Exposure (Invariant 8)
        # If active commitment exists, net avoidable cash savings is strictly $0.00
        if has_commitment_lock or stage != OrphanState.CONFIRMED_ORPHAN:
            net_savings = Decimal("0.00")
        else:
            net_savings = gross_monthly_cost

        evidence = {
            "category": category,
            "observation_window_hours": observation_window_hours,
            "poll_count": poll_count,
            "recent_iops": recent_iops,
            "recent_network_bytes": recent_network_bytes,
            "has_commitment_lock": has_commitment_lock,
            "threshold_hours_confirmed": min_hours_confirmed,
        }

        return OrphanFinding(
            id=f"orph_{uuid.uuid4().hex[:12]}",
            organization_id=resource.organization_id,
            resource_id=resource.id,
            resource_name=resource.name,
            resource_type=resource.resource_type,
            category=category,
            orphan_state=stage,
            observation_window_hours=observation_window_hours,
            polls_observed=poll_count,
            gross_run_rate_usd=f"{gross_monthly_cost:.2f}",
            net_avoidable_savings_usd=f"{net_savings:.2f}",
            has_commitment_lock=has_commitment_lock,
            evidence=evidence,
            detected_at=resource.last_seen_at,
            status="ACTIONABLE" if stage == OrphanState.CONFIRMED_ORPHAN else "OBSERVATION",
        )

    def scan_graph(
        self,
        graph: TopologyGraph,
        observation_windows: dict[str, float] | None = None,
        poll_counts: dict[str, int] | None = None,
        monthly_costs: dict[str, Decimal] | None = None,
        iops_map: dict[str, float] | None = None,
        commitment_map: dict[str, bool] | None = None,
    ) -> list[OrphanFinding]:
        """Scan entire topological graph for orphaned waste."""
        graph.update_attachment_states()
        findings: list[OrphanFinding] = []

        windows = observation_windows or {}
        polls = poll_counts or {}
        costs = monthly_costs or {}
        iops = iops_map or {}
        commits = commitment_map or {}

        for resource in graph.list_resources():
            res_id = resource.id
            w_hours = windows.get(res_id, 168.0)
            p_count = polls.get(res_id, 14)
            cost = costs.get(res_id, Decimal("0.00"))
            res_iops = iops.get(res_id, None)
            is_committed = commits.get(res_id, False)

            finding = self.evaluate_resource(
                resource=resource,
                graph=graph,
                observation_window_hours=w_hours,
                poll_count=p_count,
                gross_monthly_cost=cost,
                recent_iops=res_iops,
                has_commitment_lock=is_committed,
            )
            if finding is not None:
                findings.append(finding)

        return findings
