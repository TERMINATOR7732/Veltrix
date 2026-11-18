"""Organization Management and Membership Endpoints for Veltrix Daemon."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from veltrix_daemon.api.dependencies import (
    OrgRepoDep,
    OrgServiceDep,
    TenantContextDep,
    TenantMembershipRepoDep,
    TenantOrgServiceDep,
    extract_session_token,
    require_permission,
)
from veltrix_daemon.security.crypto import hash_session_token
from veltrix_daemon.security.models import (
    AddMemberRequest,
    CreateOrgRequest,
    MembershipResponse,
    OrganizationResponse,
    Permission,
    TenantContext,
    UpdateMemberRoleRequest,
)
from veltrix_daemon.security.services import (
    DuplicateEntityError,
    PrivilegeEscalationError,
    SecurityServiceError,
)

logger = logging.getLogger("veltrix_daemon.routes.organizations")

router = APIRouter(prefix="/api/v1/organizations", tags=["Organizations"])

OrgAdminContextDep = Annotated[TenantContext, Depends(require_permission(Permission.ORG_ADMIN))]


@router.get("", response_model=list[OrganizationResponse])
async def list_user_organizations(
    request: Request,
    context: TenantContextDep,
    org_repo: OrgRepoDep,
) -> list[OrganizationResponse]:
    """List all active organizations that the authenticated user belongs to."""
    raw_token = extract_session_token(request)
    token_hash = hash_session_token(raw_token) if raw_token else None
    orgs = org_repo.list_for_user(context.user_id, session_token_hash=token_hash)
    return [
        OrganizationResponse(
            id=o.id,
            name=o.name,
            slug=o.slug,
            default_currency=o.default_currency,
            status=o.status,
            created_at=o.created_at,
        )
        for o in orgs
    ]


@router.post("", response_model=OrganizationResponse, status_code=status.HTTP_201_CREATED)
async def create_organization(
    req: CreateOrgRequest,
    request: Request,
    context: TenantContextDep,
    org_service: OrgServiceDep,
) -> OrganizationResponse:
    """Create a new organization and assign the creator as Organization Owner."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        org = org_service.create_organization(
            creator_user_id=context.user_id,
            name=req.name,
            slug=req.slug,
            default_currency=req.default_currency,
            ip_address=client_ip,
        )
    except DuplicateEntityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return OrganizationResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        default_currency=org.default_currency,
        status=org.status,
        created_at=org.created_at,
    )


@router.get("/{org_id}/members", response_model=list[MembershipResponse])
async def list_members(
    org_id: str,
    context: OrgAdminContextDep,
    membership_repo: TenantMembershipRepoDep,
) -> list[MembershipResponse]:
    """List members belonging to the active organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    members = membership_repo.list_members(context.organization_id)
    return [
        MembershipResponse(
            id=m.id,
            user_id=m.user_id,
            organization_id=m.organization_id,
            role=m.role,
            user_email=u.email,
            user_name=u.full_name,
            created_at=m.created_at,
        )
        for m, u in members
    ]


@router.post(
    "/{org_id}/members",
    response_model=MembershipResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_member(
    org_id: str,
    req: AddMemberRequest,
    request: Request,
    context: OrgAdminContextDep,
    org_service: TenantOrgServiceDep,
) -> MembershipResponse:
    """Add a user as a member to the organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        membership = org_service.add_member(
            actor_context=context,
            target_user_id=req.user_id,
            role=req.role,
            ip_address=client_ip,
        )
    except PrivilegeEscalationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except DuplicateEntityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SecurityServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return MembershipResponse(
        id=membership.id,
        user_id=membership.user_id,
        organization_id=membership.organization_id,
        role=membership.role,
        created_at=membership.created_at,
    )


@router.patch("/{org_id}/members/{user_id}")
@router.put("/{org_id}/members/{user_id}")
async def update_member_role(
    org_id: str,
    user_id: str,
    req: UpdateMemberRoleRequest,
    request: Request,
    context: OrgAdminContextDep,
    org_service: TenantOrgServiceDep,
) -> dict[str, str]:
    """Update a member's role in the organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        org_service.update_member_role(
            actor_context=context,
            target_user_id=user_id,
            new_role=req.role,
            ip_address=client_ip,
        )
    except PrivilegeEscalationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except SecurityServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return {"message": "Member role updated successfully."}


@router.delete("/{org_id}/members/{user_id}")
async def remove_member(
    org_id: str,
    user_id: str,
    request: Request,
    context: OrgAdminContextDep,
    org_service: TenantOrgServiceDep,
) -> dict[str, str]:
    """Remove a member from the organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        removed = org_service.remove_member(
            actor_context=context,
            target_user_id=user_id,
            ip_address=client_ip,
        )
    except SecurityServiceError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Member not found in organization.",
        )

    return {"message": "Member removed successfully."}
