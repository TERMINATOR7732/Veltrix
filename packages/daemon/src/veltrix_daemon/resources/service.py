"""Resource Intelligence Service Layer enforcing Multi-Tenant Authorization and Business Logic.

Implements MS-07 capabilities:
- Canonical resource registry & inventory discovery.
- Directed topological relationship graph management.
- Metric ingestion with sanitization, out-of-order sorting, and 15m rollups.
- Non-parametric utilization profiling with power-law burstiness detection.
- Multi-poll orphaned resource waste scanning.
- Headroom-constrained rightsizing recommendations.
"""

from __future__ import annotations

import contextlib
import glob
import json
import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from veltrix_daemon.resources.metrics import (
    compute_15m_rollups,
    normalize_metric_sample,
    order_metric_stream,
    parse_iso_timestamp,
)
from veltrix_daemon.resources.metrics import (
    purge_stale_metrics as purge_metrics_db,
)
from veltrix_daemon.resources.models import (
    AttachmentState,
    BillingState,
    CanonicalResourceIdentity,
    DiscoveryState,
    IdleResourceFinding,
    MetricSample,
    MetricsIngestionStatus,
    OrphanFinding,
    RelationshipType,
    ResourceCostCorrelation,
    ResourceEvidencePackage,
    ResourceRelationship,
    ResourceType,
    RightsizingRecommendation,
    SizingState,
    TopologyGraphSummary,
    UtilizationProfile,
    UtilizationState,
    WorkloadClass,
)
from veltrix_daemon.resources.orphans import OrphanDetectionEngine
from veltrix_daemon.resources.profiler import profile_utilization
from veltrix_daemon.resources.rightsizing import RightsizingEngine
from veltrix_daemon.resources.topology import CrossTenantTopologyError, TopologyGraph
from veltrix_daemon.security.models import (
    InternalWorkerContext,
    Permission,
    TenantContext,
)
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError
from veltrix_daemon.security.services import SecretService
from veltrix_daemon.storage.db import DatabaseManager

if TYPE_CHECKING:
    from veltrix_daemon.analytics.connection import DuckDBConnectionManager

logger = logging.getLogger("veltrix_daemon.resources.service")


def enforce_resource_authorization(
    organization_id: str,
    required_permission: Permission,
    worker_operation: str,
    context: TenantContext | InternalWorkerContext | None,
    secret_service: SecretService | None = None,
) -> None:
    """Enforce strict tenant authorization across human users and internal workers."""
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


class ResourceService:
    """Coordinates resource intelligence, topology, metrics, orphans, and rightsizing."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        secret_service: SecretService | None = None,
        duckdb_manager: DuckDBConnectionManager | None = None,
    ) -> None:
        self.db = db_manager
        self.secret_service = secret_service
        self.duckdb_manager = duckdb_manager
        self.orphan_engine = OrphanDetectionEngine()
        self.rightsizing_engine = RightsizingEngine()
        # In-memory graph cache per tenant
        self._graphs: dict[str, TopologyGraph] = {}

    def get_topology_graph(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> TopologyGraph:
        """Retrieve or build in-memory topology DAG for an organization."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:graph",
            context=context,
            secret_service=self.secret_service,
        )

        graph = self._graphs.get(organization_id)
        if graph is None:
            graph = TopologyGraph(organization_id=organization_id)
            # Hydrate from DB
            resources = self.list_resources(organization_id, context)
            for r in resources:
                graph.add_resource(r)
            relationships = self.list_relationships(organization_id, context)
            for rel in relationships:
                with contextlib.suppress(CrossTenantTopologyError):
                    graph.add_relationship(rel)
            self._graphs[organization_id] = graph

        return graph

    def get_topology_summary(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> TopologyGraphSummary:
        """Compute structural summary of topological DAG for an organization."""
        graph = self.get_topology_graph(organization_id, context)
        return graph.get_summary()

    def register_resource(
        self,
        organization_id: str,
        resource: CanonicalResourceIdentity,
        context: TenantContext | InternalWorkerContext | None,
    ) -> CanonicalResourceIdentity:
        """Register or update an infrastructure asset in the tenant inventory."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_WRITE,
            worker_operation="resources:register",
            context=context,
            secret_service=self.secret_service,
        )

        if not resource.id or not resource.id.strip():
            raise ValueError("Resource ID cannot be empty.")
        if not resource.name or not resource.name.strip():
            raise ValueError("Resource name cannot be empty.")
        if resource.organization_id != organization_id:
            raise CrossTenantTopologyError(
                f"Resource '{resource.id}' org '{resource.organization_id}' "
                f"does not match requested org '{organization_id}'."
            )

        # Detect conflicting observations for existing resource
        with self.db.connection() as conn:
            cur = conn.execute(
                "SELECT organization_id, resource_type FROM resources WHERE id = ?",
                (resource.id,),
            )
            existing = cur.fetchone()
            if existing is not None:
                existing_org = str(existing[0])
                existing_type = str(existing[1])
                if existing_org != organization_id:
                    raise CrossTenantTopologyError(
                        f"Resource '{resource.id}' already belongs to org '{existing_org}'."
                    )
                if existing_type != resource.resource_type.value:
                    raise ValueError(
                        f"Conflicting resource observation: resource_type cannot be changed "
                        f"from '{existing_type}' to '{resource.resource_type.value}' "
                        f"for resource '{resource.id}'."
                    )

        # Pack full multi-cloud metadata into configuration_json
        config_payload = dict(resource.configuration)
        config_payload["_extra_metadata"] = {
            "provider": resource.provider,
            "provider_resource_type": resource.provider_resource_type,
            "project_id": resource.project_id,
            "environment": resource.environment,
            "owner": resource.owner,
            "lifecycle_state": resource.lifecycle_state,
            "parent_resource_id": resource.parent_resource_id,
            "dependency_ids": resource.dependency_ids,
            "source_provenance": resource.source_provenance,
        }

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO resources (
                    id, organization_id, cloud_account_id, crn, provider_native_id,
                    name, resource_type, region, zone, status,
                    discovery_state, attachment_state, utilization_state,
                    sizing_state, billing_state, configuration_json, tags_json,
                    first_seen_at, last_seen_at, is_deleted_from_provider
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    status = excluded.status,
                    discovery_state = excluded.discovery_state,
                    attachment_state = excluded.attachment_state,
                    utilization_state = excluded.utilization_state,
                    sizing_state = excluded.sizing_state,
                    billing_state = excluded.billing_state,
                    configuration_json = excluded.configuration_json,
                    tags_json = excluded.tags_json,
                    last_seen_at = excluded.last_seen_at,
                    is_deleted_from_provider = excluded.is_deleted_from_provider,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    resource.id,
                    organization_id,
                    resource.cloud_account_id,
                    resource.crn,
                    resource.provider_native_id,
                    resource.name,
                    resource.resource_type.value,
                    resource.region,
                    resource.zone,
                    resource.status,
                    resource.discovery_state.value,
                    resource.attachment_state.value,
                    resource.utilization_state.value,
                    resource.sizing_state.value,
                    resource.billing_state.value,
                    json.dumps(config_payload),
                    json.dumps(resource.tags),
                    resource.first_seen_at,
                    resource.last_seen_at,
                    1 if resource.is_deleted_from_provider else 0,
                ),
            )

        # Update cache
        if organization_id in self._graphs:
            self._graphs[organization_id].add_resource(resource)

        return resource

    def list_resources(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
        resource_type: ResourceType | None = None,
    ) -> list[CanonicalResourceIdentity]:
        """List inventoried assets for an organization."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:list",
            context=context,
            secret_service=self.secret_service,
        )

        query = (
            "SELECT id, organization_id, cloud_account_id, crn, provider_native_id, "
            "name, resource_type, region, zone, status, discovery_state, "
            "attachment_state, utilization_state, sizing_state, billing_state, "
            "configuration_json, tags_json, first_seen_at, last_seen_at, is_deleted_from_provider "
            "FROM resources WHERE organization_id = ?"
        )
        params: list[Any] = [organization_id]
        if resource_type is not None:
            query += " AND resource_type = ?"
            params.append(resource_type.value)
        query += " ORDER BY created_at DESC;"

        with self.db.connection() as conn:
            cursor = conn.execute(query, params)
            rows = cursor.fetchall()
            results: list[CanonicalResourceIdentity] = []
            for r in rows:
                raw_config = json.loads(r[15])
                extra = raw_config.pop("_extra_metadata", {})
                results.append(
                    CanonicalResourceIdentity(
                        id=str(r[0]),
                        organization_id=str(r[1]),
                        cloud_account_id=str(r[2]) if r[2] else None,
                        project_id=extra.get("project_id"),
                        crn=str(r[3]),
                        provider=extra.get("provider", "ibm_cloud"),
                        provider_resource_type=extra.get("provider_resource_type"),
                        provider_native_id=str(r[4]),
                        name=str(r[5]),
                        resource_type=ResourceType(str(r[6])),
                        region=str(r[7]),
                        zone=str(r[8]) if r[8] else None,
                        environment=extra.get("environment"),
                        owner=extra.get("owner"),
                        status=str(r[9]),
                        lifecycle_state=extra.get("lifecycle_state"),
                        discovery_state=DiscoveryState(str(r[10])),
                        attachment_state=AttachmentState(str(r[11])),
                        utilization_state=UtilizationState(str(r[12])),
                        sizing_state=SizingState(str(r[13])),
                        billing_state=BillingState(str(r[14])),
                        configuration=raw_config,
                        tags=json.loads(r[16]),
                        parent_resource_id=extra.get("parent_resource_id"),
                        dependency_ids=extra.get("dependency_ids", []),
                        source_provenance=extra.get("source_provenance", "PROVIDER_API"),
                        first_seen_at=str(r[17]),
                        last_seen_at=str(r[18]),
                        is_deleted_from_provider=bool(r[19]),
                    )
                )
            return results

    def get_resource(
        self,
        organization_id: str,
        resource_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> CanonicalResourceIdentity | None:
        """Fetch single resource identity."""
        resources = self.list_resources(organization_id, context)
        return next((r for r in resources if r.id == resource_id), None)

    def add_relationship(
        self,
        organization_id: str,
        relationship: ResourceRelationship,
        context: TenantContext | InternalWorkerContext | None,
    ) -> ResourceRelationship:
        """Register a topological relationship edge."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_WRITE,
            worker_operation="resources:relationship:add",
            context=context,
            secret_service=self.secret_service,
        )

        if relationship.source_resource_id == relationship.target_resource_id:
            raise ValueError("Self-referential relationships are not permitted.")

        if relationship.organization_id != organization_id:
            raise CrossTenantTopologyError(
                f"Relationship org '{relationship.organization_id}' "
                f"does not match '{organization_id}'."
            )

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO resource_relationships (
                    id, organization_id, source_resource_id, target_resource_id,
                    relationship_type, is_active, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    relationship.id,
                    organization_id,
                    relationship.source_resource_id,
                    relationship.target_resource_id,
                    relationship.relationship_type.value,
                    1 if relationship.is_active else 0,
                    relationship.observed_at,
                ),
            )

        if organization_id in self._graphs:
            self._graphs[organization_id].add_relationship(relationship)

        return relationship

    def list_relationships(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> list[ResourceRelationship]:
        """List active topology edges."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:relationships:list",
            context=context,
            secret_service=self.secret_service,
        )

        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT id, organization_id, source_resource_id, target_resource_id,
                       relationship_type, is_active, observed_at
                FROM resource_relationships
                WHERE organization_id = ? AND is_active = 1;
                """,
                (organization_id,),
            )
            rows = cursor.fetchall()
            return [
                ResourceRelationship(
                    id=str(r[0]),
                    organization_id=str(r[1]),
                    source_resource_id=str(r[2]),
                    target_resource_id=str(r[3]),
                    relationship_type=RelationshipType(str(r[4])),
                    is_active=bool(r[5]),
                    observed_at=str(r[6]),
                )
                for r in rows
            ]

    def ingest_metrics(
        self,
        organization_id: str,
        samples: list[MetricSample],
        context: TenantContext | InternalWorkerContext | None,
    ) -> int:
        """Ingest, normalize, deduplicate, order, and rollup metric samples (WP-07.1 & WP-07.2)."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_WRITE,
            worker_operation="resources:metrics:ingest",
            context=context,
            secret_service=self.secret_service,
        )

        if not samples:
            return 0

        # 1. Normalize, Validate, and Deduplicate Samples (SCN-P07-2-018)
        normalized_samples: list[MetricSample] = []
        seen_keys: set[tuple[str, str, str]] = set()

        for s in samples:
            if s.organization_id != organization_id:
                raise AuthorizationError(
                    f"Metric sample org '{s.organization_id}' does not match '{organization_id}'."
                )
            norm_sample = normalize_metric_sample(s)
            key = (norm_sample.resource_id, norm_sample.metric_name, norm_sample.timestamp)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            normalized_samples.append(norm_sample)

        # 2. Sort Stream to Handle Clock Skew (SCN-P07-2-019)
        ordered_samples = order_metric_stream(normalized_samples)

        # 3. Compute 15m Rollups (SCN-P07-032)
        rollups = compute_15m_rollups(ordered_samples)

        # 4. Persist Samples & Rollups
        with self.db.transaction() as conn:
            for s in ordered_samples:
                sample_id = s.id or f"samp_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO resource_metric_samples (
                        id, organization_id, resource_id, metric_name,
                        timestamp, value, unit, provenance
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        sample_id,
                        organization_id,
                        s.resource_id,
                        s.metric_name,
                        s.timestamp,
                        s.value,
                        s.unit,
                        s.provenance.value,
                    ),
                )

            for r in rollups:
                r_id = r.id or f"rollup_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO resource_metric_rollups_15m (
                        id, organization_id, resource_id, metric_name, bucket_start,
                        min_value, max_value, avg_value, sample_count, sum_value
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        min_value = excluded.min_value,
                        max_value = excluded.max_value,
                        avg_value = excluded.avg_value,
                        sample_count = excluded.sample_count,
                        sum_value = excluded.sum_value;
                    """,
                    (
                        r_id,
                        organization_id,
                        r.resource_id,
                        r.metric_name,
                        r.bucket_start,
                        r.min_value,
                        r.max_value,
                        r.avg_value,
                        r.sample_count,
                        r.sum_value,
                    ),
                )

        logger.info(
            "Ingested %d samples and generated %d 15m rollups for org %s",
            len(ordered_samples),
            len(rollups),
            organization_id,
        )
        return len(ordered_samples)

    def get_resource_profile(
        self,
        organization_id: str,
        resource_id: str,
        context: TenantContext | InternalWorkerContext | None,
        min_samples: int = 14,
    ) -> UtilizationProfile:
        """Compute utilization profile from historical metric samples (WP-07.3, WP-07.4)."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:profile",
            context=context,
            secret_service=self.secret_service,
        )

        # Query metrics from DB
        with self.db.connection() as conn:
            cursor = conn.execute(
                """
                SELECT metric_name, value, timestamp
                FROM resource_metric_samples
                WHERE organization_id = ? AND resource_id = ?
                ORDER BY timestamp ASC;
                """,
                (organization_id, resource_id),
            )
            rows = cursor.fetchall()

        cpu_vals: list[float] = []
        mem_vals: list[float] = []
        iops_vals: list[float] = []
        net_vals: list[float] = []
        timestamps: list[str] = []

        for r in rows:
            m_name = str(r[0]).lower()
            val = float(r[1])
            ts = str(r[2])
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

        return profile_utilization(
            resource_id=resource_id,
            cpu_series=cpu_vals,
            memory_series=mem_vals if mem_vals else None,
            iops_series=iops_vals if iops_vals else None,
            network_series=net_vals if net_vals else None,
            observation_start=start_ts,
            observation_end=end_ts,
            min_samples=min_samples,
        )

    def scan_orphans(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
        observation_windows: dict[str, float] | None = None,
        poll_counts: dict[str, int] | None = None,
        monthly_costs: dict[str, Decimal] | None = None,
        iops_map: dict[str, float] | None = None,
        commitment_map: dict[str, bool] | None = None,
    ) -> list[OrphanFinding]:
        """Scan organization topology graph for abandoned resources."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:orphans:scan",
            context=context,
            secret_service=self.secret_service,
        )

        graph = self.get_topology_graph(organization_id, context)
        findings = self.orphan_engine.scan_graph(
            graph=graph,
            observation_windows=observation_windows,
            poll_counts=poll_counts,
            monthly_costs=monthly_costs,
            iops_map=iops_map,
            commitment_map=commitment_map,
        )

        # Persist findings to database
        with self.db.transaction() as conn:
            for f in findings:
                conn.execute(
                    """
                    INSERT INTO orphaned_resources (
                        id, organization_id, resource_id, category, orphan_state,
                        observation_window_hours, polls_observed, gross_run_rate_usd,
                        net_avoidable_savings_usd, has_commitment_lock, evidence_json,
                        detected_at, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        orphan_state = excluded.orphan_state,
                        observation_window_hours = excluded.observation_window_hours,
                        polls_observed = excluded.polls_observed,
                        gross_run_rate_usd = excluded.gross_run_rate_usd,
                        net_avoidable_savings_usd = excluded.net_avoidable_savings_usd,
                        evidence_json = excluded.evidence_json,
                        status = excluded.status;
                    """,
                    (
                        f.id,
                        organization_id,
                        f.resource_id,
                        f.category,
                        f.orphan_state.value,
                        f.observation_window_hours,
                        f.polls_observed,
                        f.gross_run_rate_usd,
                        f.net_avoidable_savings_usd,
                        1 if f.has_commitment_lock else 0,
                        json.dumps(f.evidence),
                        f.detected_at,
                        f.status,
                    ),
                )

        return findings

    def get_rightsizing_recommendation(
        self,
        organization_id: str,
        resource_id: str,
        workload_class: WorkloadClass = WorkloadClass.STANDARD_PRODUCTION,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> RightsizingRecommendation | None:
        """Evaluate compute instance and generate rightsizing recommendation."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:rightsizing",
            context=context,
            secret_service=self.secret_service,
        )

        resource = self.get_resource(organization_id, resource_id, context)
        if resource is None:
            return None

        profile = self.get_resource_profile(organization_id, resource_id, context)
        rec = self.rightsizing_engine.evaluate_compute_instance(
            resource=resource,
            profile=profile,
            workload_class=workload_class,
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

        return rec

    def purge_metrics(
        self,
        organization_id: str,
        retention_days: int = 90,
        now: datetime | None = None,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> int:
        """Purge metric records older than retention threshold (SCN-P07-033)."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_WRITE,
            worker_operation="resources:metrics:purge",
            context=context,
            secret_service=self.secret_service,
        )

        return purge_metrics_db(
            db=self.db,
            organization_id=organization_id,
            retention_days=retention_days,
            now=now,
        )

    def get_metrics_status(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> MetricsIngestionStatus:
        """Report metric samples and rollup counts, timestamps, and freshness."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:metrics:status",
            context=context,
            secret_service=self.secret_service,
        )

        with self.db.connection() as conn:
            cur1 = conn.execute(
                """
                SELECT COUNT(*), MIN(timestamp), MAX(timestamp)
                FROM resource_metric_samples
                WHERE organization_id = ?;
                """,
                (organization_id,),
            )
            sample_row = cur1.fetchone()
            total_samples = int(sample_row[0]) if sample_row else 0
            oldest_ts = str(sample_row[1]) if sample_row and sample_row[1] else None
            newest_ts = str(sample_row[2]) if sample_row and sample_row[2] else None

            cur2 = conn.execute(
                """
                SELECT COUNT(*)
                FROM resource_metric_rollups_15m
                WHERE organization_id = ?;
                """,
                (organization_id,),
            )
            rollup_row = cur2.fetchone()
            total_rollups = int(rollup_row[0]) if rollup_row else 0

        freshness: float | None = None
        if newest_ts:
            try:
                dt = parse_iso_timestamp(newest_ts)
                freshness = round(max(0.0, (datetime.now(UTC) - dt).total_seconds()), 1)
            except Exception:
                freshness = None

        return MetricsIngestionStatus(
            organization_id=organization_id,
            total_samples=total_samples,
            total_rollups_15m=total_rollups,
            oldest_sample_ts=oldest_ts,
            newest_sample_ts=newest_ts,
            freshness_seconds=freshness,
            quarantined_samples=0,
        )

    def get_idle_resources(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
        min_samples: int = 14,
    ) -> list[IdleResourceFinding]:
        """Detect and return idle or underutilized resources."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:idle:scan",
            context=context,
            secret_service=self.secret_service,
        )

        resources = self.list_resources(organization_id, context)
        findings: list[IdleResourceFinding] = []

        for res in resources:
            profile = self.get_resource_profile(
                organization_id=organization_id,
                resource_id=res.id,
                context=context,
                min_samples=min_samples,
            )

            if profile.sample_count >= min_samples and profile.utilization_state in (
                UtilizationState.COMPLETELY_IDLE,
                UtilizationState.MOSTLY_IDLE,
                UtilizationState.UNDERUTILIZED,
            ):
                evidence = {
                    "utilization_state": profile.utilization_state.value,
                    "p50_cpu": profile.p50_cpu,
                    "p95_cpu": profile.p95_cpu,
                    "peak_cpu": profile.peak_cpu,
                    "p95_memory": profile.p95_memory,
                    "peak_memory": profile.peak_memory,
                    "sample_count": profile.sample_count,
                    "observation_start": profile.observation_start,
                    "observation_end": profile.observation_end,
                    "limiting_dimension": profile.limiting_dimension,
                    "is_bursty": profile.is_bursty,
                    "is_downsize_protected": profile.is_downsize_protected,
                }
                findings.append(
                    IdleResourceFinding(
                        id=f"idle_{uuid.uuid4().hex[:12]}",
                        organization_id=organization_id,
                        resource_id=res.id,
                        resource_name=res.name,
                        resource_type=res.resource_type,
                        utilization_state=profile.utilization_state,
                        observation_window_hours=24.0,
                        sample_count=profile.sample_count,
                        p95_cpu=profile.p95_cpu,
                        peak_cpu=profile.peak_cpu,
                        mean_cpu=profile.mean_cpu,
                        p95_memory=profile.p95_memory,
                        peak_memory=profile.peak_memory,
                        mean_memory=profile.mean_memory,
                        evidence=evidence,
                        detected_at=res.last_seen_at or datetime.now(UTC).isoformat(),
                        status="ADVISORY_REVIEW",
                    )
                )

        return findings

    def get_resource_cost_correlation(
        self,
        organization_id: str,
        resource_id: str,
        cost_basis: str = "EFFECTIVE",
        currency: str = "USD",
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> ResourceCostCorrelation:
        """Correlate resource identity with actual FOCUS 1.2 billing records without guessing."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:cost:correlate",
            context=context,
            secret_service=self.secret_service,
        )

        res = self.get_resource(organization_id, resource_id, context)
        if res is None:
            return ResourceCostCorrelation(
                resource_id=resource_id,
                organization_id=organization_id,
                correlation_status="RESOURCE_NOT_FOUND",
                cost_basis=cost_basis.upper(),
                currency=currency,
                total_cost="0.000000",
                evidence={"reason": f"Resource '{resource_id}' does not exist in inventory."},
            )

        candidate_ids = [res.id]
        if res.provider_native_id:
            candidate_ids.append(res.provider_native_id)
        if res.crn:
            candidate_ids.append(res.crn)

        # Check DuckDB analytical engine if available
        if self.duckdb_manager is not None:
            try:
                parquet_dir = (
                    self.duckdb_manager.data_root / "organizations" / organization_id / "lakehouse"
                )
                matching_files = glob.glob(str(parquet_dir / "**" / "*.parquet"), recursive=True)
                if matching_files:
                    parquet_glob = str(parquet_dir / "**" / "*.parquet").replace("\\", "/")
                    cost_col = (
                        "EffectiveCost" if cost_basis.upper() == "EFFECTIVE" else "BilledCost"
                    )
                    placeholders = ", ".join(["?"] * len(candidate_ids))
                    query = f"""
                        SELECT
                            COUNT(*) as record_count,
                            COALESCE(SUM({cost_col}), 0.0) as total_cost,
                            MIN(BillingPeriodStart) as start_ts,
                            MAX(BillingPeriodEnd) as end_ts,
                            COALESCE(MIN(BilledCurrency), ?) as curr
                        FROM read_parquet(?)
                        WHERE ResourceId IN ({placeholders});
                    """
                    with self.duckdb_manager.read_connection(organization_id) as conn:
                        row = conn.execute(
                            query, [currency, parquet_glob, *candidate_ids]
                        ).fetchone()
                    if row and row[0] > 0:
                        rec_count = int(row[0])
                        tot_cost = Decimal(str(row[1])).quantize(Decimal("0.000001"))
                        row_curr = str(row[4])
                        return ResourceCostCorrelation(
                            resource_id=resource_id,
                            organization_id=organization_id,
                            correlation_status="CORRELATED",
                            cost_basis=cost_basis.upper(),
                            currency=row_curr,
                            total_cost=f"{tot_cost:.6f}",
                            observation_start=str(row[2]) if row[2] else None,
                            observation_end=str(row[3]) if row[3] else None,
                            billing_record_count=rec_count,
                            evidence={
                                "matched_candidate_ids": candidate_ids,
                                "cost_column": cost_col,
                                "source_lakehouse_files": len(matching_files),
                            },
                        )
            except Exception as exc:
                logger.warning("Cost correlation query failed: %s", exc)

        return ResourceCostCorrelation(
            resource_id=resource_id,
            organization_id=organization_id,
            correlation_status="UNBILLED_OR_UNMATCHED",
            cost_basis=cost_basis.upper(),
            currency=currency,
            total_cost="0.000000",
            billing_record_count=0,
            evidence={
                "reason": (
                    "No FOCUS 1.2 billing records match resource identifier "
                    "in analytical lakehouse."
                ),
                "searched_identifiers": candidate_ids,
            },
        )

    def get_resource_evidence(
        self,
        organization_id: str,
        resource_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> ResourceEvidencePackage:
        """Produce comprehensive evidence package uniting inventory, topology, and metrics."""
        enforce_resource_authorization(
            organization_id=organization_id,
            required_permission=Permission.RESOURCES_READ,
            worker_operation="resources:evidence",
            context=context,
            secret_service=self.secret_service,
        )

        res = self.get_resource(organization_id, resource_id, context)
        if res is None:
            raise ValueError(
                f"Resource '{resource_id}' not found in organization '{organization_id}'."
            )

        graph = self.get_topology_graph(organization_id, context)
        in_edges = len(graph.get_incoming_edges(resource_id))
        out_edges = len(graph.get_outgoing_edges(resource_id))

        profile = self.get_resource_profile(organization_id, resource_id, context)
        cost_corr = self.get_resource_cost_correlation(
            organization_id=organization_id,
            resource_id=resource_id,
            context=context,
        )

        # Check if idle
        idle_finding: IdleResourceFinding | None = None
        if profile.sample_count >= 14 and profile.utilization_state in (
            UtilizationState.COMPLETELY_IDLE,
            UtilizationState.MOSTLY_IDLE,
            UtilizationState.UNDERUTILIZED,
        ):
            idle_finding = IdleResourceFinding(
                id=f"idle_{uuid.uuid4().hex[:12]}",
                organization_id=organization_id,
                resource_id=res.id,
                resource_name=res.name,
                resource_type=res.resource_type,
                utilization_state=profile.utilization_state,
                observation_window_hours=24.0,
                sample_count=profile.sample_count,
                p95_cpu=profile.p95_cpu,
                peak_cpu=profile.peak_cpu,
                mean_cpu=profile.mean_cpu,
                p95_memory=profile.p95_memory,
                peak_memory=profile.peak_memory,
                mean_memory=profile.mean_memory,
                detected_at=res.last_seen_at or datetime.now(UTC).isoformat(),
            )

        # Check if orphan
        orphans = self.scan_orphans(organization_id, context)
        matching_orphan = next((o for o in orphans if o.resource_id == resource_id), None)

        return ResourceEvidencePackage(
            resource=res,
            topology_incoming_count=in_edges,
            topology_outgoing_count=out_edges,
            attachment_state=res.attachment_state,
            utilization_profile=profile if profile.sample_count > 0 else None,
            idle_finding=idle_finding,
            orphan_finding=matching_orphan,
            cost_correlation=cost_corr,
        )
