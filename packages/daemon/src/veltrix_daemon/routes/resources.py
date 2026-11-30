"""FastAPI Route Handlers for Resource Intelligence, Metrics, Orphans & Rightsizing.

Implements MS-07 API Contracts:
- Inventory Registration and Discovery queries.
- Topological Relationship graph management.
- Metric Ingestion, 15m Rollups, and 90-Day Retention Purge.
- Non-parametric Utilization Profiling and Burstiness Detection.
- Orphaned Resource Waste Detection.
- Headroom-constrained Rightsizing Recommendations.
GET/read-only routes enforce Permission.RESOURCES_READ (all roles including READ_ONLY_VIEWER).
POST/write routes enforce Permission.RESOURCES_WRITE (ORG_OWNER, ORG_ADMIN,
INFRASTRUCTURE_ANALYST only).
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status

from veltrix_daemon.api.dependencies import (
    ResourceServiceDep,
    ResourcesReadDep,
    ResourcesWriteDep,
)
from veltrix_daemon.resources.metrics import (
    InvalidMetricNameError,
    InvalidMetricValueError,
)
from veltrix_daemon.resources.models import (
    CanonicalResourceIdentity,
    IdleResourceFinding,
    MetricSample,
    MetricsIngestionStatus,
    OrphanFinding,
    ResourceCostCorrelation,
    ResourceEvidencePackage,
    ResourceRelationship,
    ResourceType,
    RightsizingRecommendation,
    TopologyGraphSummary,
    UtilizationProfile,
    WorkloadClass,
)
from veltrix_daemon.resources.topology import CrossTenantTopologyError
from veltrix_daemon.security.models import TenantContext
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError

logger = logging.getLogger("veltrix_daemon.routes.resources")

router = APIRouter(tags=["resources"])


def _verify_org_match(org_id: str, context: TenantContext) -> None:
    if context.organization_id != org_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Tenant mismatch: Token org '{context.organization_id}' "
                f"does not match path '{org_id}'."
            ),
        )


# --- 1. Resource Inventory & Registration ---


@router.post(
    "/api/v1/resources",
    response_model=CanonicalResourceIdentity,
    status_code=status.HTTP_201_CREATED,
    summary="Register or update infrastructure asset in inventory",
)
@router.post(
    "/api/v1/organizations/{organization_id}/resources",
    response_model=CanonicalResourceIdentity,
    status_code=status.HTTP_201_CREATED,
    summary="Register infrastructure asset (hierarchical alias)",
)
def register_resource(
    resource: CanonicalResourceIdentity,
    context: ResourcesWriteDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> CanonicalResourceIdentity:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.register_resource(
            organization_id=target_org,
            resource=resource,
            context=context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except CrossTenantTopologyError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/resources",
    response_model=list[CanonicalResourceIdentity],
    summary="List inventoried cloud infrastructure assets",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources",
    response_model=list[CanonicalResourceIdentity],
    summary="List inventoried cloud infrastructure assets (hierarchical alias)",
)
def list_resources(
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
    resource_type: Annotated[
        ResourceType | None, Query(description="Filter by resource type")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=1000, description="Max items to return")] = 100,
    offset: Annotated[int, Query(ge=0, description="Items to skip")] = 0,
) -> list[CanonicalResourceIdentity]:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        all_res = service.list_resources(
            organization_id=target_org,
            context=context,
            resource_type=resource_type,
        )
        return all_res[offset : offset + limit]
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 2. Topological Relationships ---


@router.post(
    "/api/v1/resources/relationships",
    response_model=ResourceRelationship,
    status_code=status.HTTP_201_CREATED,
    summary="Add directed topological relationship edge",
)
@router.post(
    "/api/v1/organizations/{organization_id}/resources/relationships",
    response_model=ResourceRelationship,
    status_code=status.HTTP_201_CREATED,
    summary="Add topological relationship edge (hierarchical alias)",
)
def add_relationship(
    relationship: ResourceRelationship,
    context: ResourcesWriteDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> ResourceRelationship:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.add_relationship(
            organization_id=target_org,
            relationship=relationship,
            context=context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except CrossTenantTopologyError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/resources/relationships",
    response_model=list[ResourceRelationship],
    summary="List active topological relationship edges",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/relationships",
    response_model=list[ResourceRelationship],
    summary="List active topological relationship edges (hierarchical alias)",
)
def list_relationships(
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> list[ResourceRelationship]:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.list_relationships(organization_id=target_org, context=context)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/resources/topology/summary",
    response_model=TopologyGraphSummary,
    summary="Get topology graph structural summary",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/topology/summary",
    response_model=TopologyGraphSummary,
    summary="Get topology graph structural summary (hierarchical alias)",
)
def get_topology_summary(
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> TopologyGraphSummary:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.get_topology_summary(organization_id=target_org, context=context)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 3. Metric Ingestion & Retention ---


@router.post(
    "/api/v1/resources/metrics/ingest",
    response_model=dict[str, Any],
    status_code=status.HTTP_201_CREATED,
    summary="Ingest metric samples with sanitization, out-of-order sorting & 15m rollups",
)
@router.post(
    "/api/v1/organizations/{organization_id}/resources/metrics/ingest",
    response_model=dict[str, Any],
    status_code=status.HTTP_201_CREATED,
    summary="Ingest metric samples (hierarchical alias)",
)
def ingest_metrics(
    samples: list[MetricSample],
    context: ResourcesWriteDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> dict[str, Any]:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        count = service.ingest_metrics(
            organization_id=target_org,
            samples=samples,
            context=context,
        )
        return {"status": "SUCCESS", "ingested_count": count}
    except (InvalidMetricNameError, InvalidMetricValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/resources/metrics/status",
    response_model=MetricsIngestionStatus,
    summary="Get metrics collection, rollup status and freshness",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/metrics/status",
    response_model=MetricsIngestionStatus,
    summary="Get metrics collection status (hierarchical alias)",
)
def get_metrics_status(
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> MetricsIngestionStatus:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.get_metrics_status(organization_id=target_org, context=context)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/resources/metrics/purge",
    response_model=dict[str, Any],
    summary="Execute 90-day metric retention purge",
)
@router.post(
    "/api/v1/organizations/{organization_id}/resources/metrics/purge",
    response_model=dict[str, Any],
    summary="Execute 90-day metric retention purge (hierarchical alias)",
)
def purge_metrics(
    context: ResourcesWriteDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
    retention_days: Annotated[int, Query(description="Retention threshold in days")] = 90,
) -> dict[str, Any]:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        deleted = service.purge_metrics(
            organization_id=target_org,
            retention_days=retention_days,
            context=context,
        )
        return {"status": "SUCCESS", "purged_records": deleted, "retention_days": retention_days}
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 4. Utilization Profiling & Burstiness ---


@router.get(
    "/api/v1/resources/{resource_id}/profile",
    response_model=UtilizationProfile,
    summary="Compute non-parametric utilization percentiles and burstiness profile",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/{resource_id}/profile",
    response_model=UtilizationProfile,
    summary="Compute utilization profile (hierarchical alias)",
)
def get_resource_profile(
    resource_id: str,
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
    min_samples: Annotated[int, Query(description="Minimum sample count")] = 14,
) -> UtilizationProfile:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.get_resource_profile(
            organization_id=target_org,
            resource_id=resource_id,
            context=context,
            min_samples=min_samples,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 5. Waste & Orphan Detection ---


@router.post(
    "/api/v1/resources/orphans/scan",
    response_model=list[OrphanFinding],
    summary="Scan topological graph for orphaned waste",
)
@router.get(
    "/api/v1/resources/orphans",
    response_model=list[OrphanFinding],
    summary="List detected orphaned cloud infrastructure assets",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/orphans",
    response_model=list[OrphanFinding],
    summary="List detected orphaned cloud infrastructure assets (hierarchical alias)",
)
def scan_or_list_orphans(
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> list[OrphanFinding]:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.scan_orphans(organization_id=target_org, context=context)
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/resources/idle",
    response_model=list[IdleResourceFinding],
    summary="Detect and list idle or underutilized resources",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/idle",
    response_model=list[IdleResourceFinding],
    summary="Detect and list idle resources (hierarchical alias)",
)
def get_idle_resources(
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
    min_samples: Annotated[int, Query(description="Minimum required samples", ge=1)] = 14,
) -> list[IdleResourceFinding]:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.get_idle_resources(
            organization_id=target_org, context=context, min_samples=min_samples
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/resources/{resource_id}",
    response_model=CanonicalResourceIdentity,
    summary="Retrieve canonical resource identity by ID",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/{resource_id}",
    response_model=CanonicalResourceIdentity,
    summary="Retrieve canonical resource identity by ID (hierarchical alias)",
)
def get_resource(
    resource_id: str,
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> CanonicalResourceIdentity:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    res = service.get_resource(target_org, resource_id, context)
    if res is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Resource '{resource_id}' not found in organization '{target_org}'.",
        )
    return res


@router.get(
    "/api/v1/resources/{resource_id}/cost",
    response_model=ResourceCostCorrelation,
    summary="Correlate resource identity with actual FOCUS 1.2 billing records",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/{resource_id}/cost",
    response_model=ResourceCostCorrelation,
    summary="Correlate resource identity with billing records (hierarchical alias)",
)
def get_resource_cost(
    resource_id: str,
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
    cost_basis: Annotated[str, Query(description="Cost basis: EFFECTIVE or BILLED")] = "EFFECTIVE",
    currency: Annotated[str, Query(description="Native currency code")] = "USD",
) -> ResourceCostCorrelation:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.get_resource_cost_correlation(
            organization_id=target_org,
            resource_id=resource_id,
            cost_basis=cost_basis,
            currency=currency,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/resources/{resource_id}/evidence",
    response_model=ResourceEvidencePackage,
    summary="Retrieve comprehensive resource evidence package",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/{resource_id}/evidence",
    response_model=ResourceEvidencePackage,
    summary="Retrieve resource evidence package (hierarchical alias)",
)
def get_resource_evidence(
    resource_id: str,
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
) -> ResourceEvidencePackage:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        return service.get_resource_evidence(
            organization_id=target_org,
            resource_id=resource_id,
            context=context,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 6. Rightsizing Recommendations ---


@router.get(
    "/api/v1/resources/{resource_id}/rightsizing",
    response_model=RightsizingRecommendation | None,
    summary="Generate headroom-constrained rightsizing recommendation for compute instance",
)
@router.get(
    "/api/v1/organizations/{organization_id}/resources/{resource_id}/rightsizing",
    response_model=RightsizingRecommendation | None,
    summary="Generate rightsizing recommendation (hierarchical alias)",
)
def get_rightsizing_recommendation(
    resource_id: str,
    context: ResourcesReadDep,
    service: ResourceServiceDep,
    organization_id: str | None = None,
    workload_class: Annotated[WorkloadClass, Query(description="Workload safety class")] = (
        WorkloadClass.STANDARD_PRODUCTION
    ),
) -> RightsizingRecommendation | None:
    target_org = organization_id or context.organization_id
    if organization_id:
        _verify_org_match(organization_id, context)

    try:
        rec = service.get_rightsizing_recommendation(
            organization_id=target_org,
            resource_id=resource_id,
            workload_class=workload_class,
            context=context,
        )
        if rec is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"Resource '{resource_id}' not found or has no valid rightsizing candidates."
                ),
            )
        return rec
    except HTTPException:
        raise
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
