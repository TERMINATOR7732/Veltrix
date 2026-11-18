"""Cloud Provider Billing Sources API Routes."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status

from veltrix_daemon.api.dependencies import (
    CloudSourceServiceDep,
    require_permission,
)
from veltrix_daemon.ingestion.models import (
    CloudAccountCreateRequest,
    CloudAccountResponse,
)
from veltrix_daemon.security.models import Permission, TenantContext

logger = logging.getLogger("veltrix_daemon.routes.sources")

router = APIRouter(prefix="/api/v1/organizations", tags=["Cloud Sources"])

SourcesManageDep = Annotated[TenantContext, Depends(require_permission(Permission.SOURCES_MANAGE))]


@router.get("/{org_id}/sources", response_model=list[CloudAccountResponse])
async def list_cloud_sources(
    org_id: str,
    context: SourcesManageDep,
    source_service: CloudSourceServiceDep,
) -> list[CloudAccountResponse]:
    """List registered cloud billing sources for an organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return source_service.list_sources(org_id, context=context)


@router.post(
    "/{org_id}/sources",
    response_model=CloudAccountResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_cloud_source(
    org_id: str,
    req: CloudAccountCreateRequest,
    context: SourcesManageDep,
    source_service: CloudSourceServiceDep,
) -> CloudAccountResponse:
    """Register a new cloud provider billing account with optional encrypted API key."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return source_service.create_source(org_id, req, context=context)


@router.get("/{org_id}/sources/{source_id}", response_model=CloudAccountResponse)
async def get_cloud_source(
    org_id: str,
    source_id: str,
    context: SourcesManageDep,
    source_service: CloudSourceServiceDep,
) -> CloudAccountResponse:
    """Retrieve details of a single cloud billing source."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    source = source_service.get_source(org_id, source_id, context=context)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cloud source '{source_id}' not found.",
        )
    return source


@router.delete("/{org_id}/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_cloud_source(
    org_id: str,
    source_id: str,
    context: SourcesManageDep,
    source_service: CloudSourceServiceDep,
) -> None:
    """Delete a cloud source connection and its encrypted credentials."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    deleted = source_service.delete_source(org_id, source_id, context=context)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cloud source '{source_id}' not found.",
        )
