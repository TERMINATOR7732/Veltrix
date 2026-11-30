"""Authentication and Identity Routes for Veltrix Daemon."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from veltrix_daemon.api.dependencies import (
    AuthServiceDep,
    TenantContextDep,
    extract_session_token,
    get_org_repo,
    get_user_repo,
)
from veltrix_daemon.config import Settings, get_settings
from veltrix_daemon.security.crypto import PasswordComplexityError
from veltrix_daemon.security.models import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    OrganizationResponse,
    SwitchOrgRequest,
    UserResponse,
)
from veltrix_daemon.security.rate_limiter import (
    RateLimitExceededError,
    default_auth_rate_limiter,
)
from veltrix_daemon.security.repositories import OrganizationRepository, UserRepository
from veltrix_daemon.security.services import (
    AccountInactiveError,
    AuthenticationRequiredError,
    CrossTenantAccessDeniedError,
    InvalidCredentialsError,
    OrganizationInactiveError,
)

logger = logging.getLogger("veltrix_daemon.routes.auth")

router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])

SettingsDep = Annotated[Settings, Depends(get_settings)]
UserRepoDep = Annotated[UserRepository, Depends(get_user_repo)]
OrgRepoDep = Annotated[OrganizationRepository, Depends(get_org_repo)]


@router.post("/login", response_model=LoginResponse)
async def login(
    req: LoginRequest,
    request: Request,
    response: Response,
    auth_service: AuthServiceDep,
    settings: SettingsDep,
) -> LoginResponse:
    """Authenticate user credentials and establish a secure server-managed session."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    user_agent = request.headers.get("User-Agent", "unknown")

    # Local authentication rate limiting before Argon2id processing (FIND-MS02-06)
    try:
        default_auth_rate_limiter.check_and_record(ip_address=client_ip, email=req.email)
    except RateLimitExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc

    try:
        raw_token, user, org, role, permissions = auth_service.login(
            email=req.email,
            password=req.password,
            ip_address=client_ip,
            user_agent=user_agent,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except AccountInactiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive. Contact platform administrator.",
        ) from exc
    except CrossTenantAccessDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    # Set secure HttpOnly session cookie aligned with session idle timeout (FIND-MS02-11)
    is_secure = settings.env == "production"
    cookie_max_age = settings.session_idle_hours * 3600
    response.set_cookie(
        key="veltrix_session",
        value=raw_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        max_age=cookie_max_age,
        path="/",
    )

    user_resp = UserResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        is_platform_admin=user.is_platform_admin,
        is_active=user.is_active,
        created_at=user.created_at,
    )
    org_resp = OrganizationResponse(
        id=org.id,
        name=org.name,
        slug=org.slug,
        default_currency=org.default_currency,
        status=org.status,
        created_at=org.created_at,
    )

    return LoginResponse(
        user=user_resp,
        active_organization=org_resp,
        role=role,
        permissions=permissions,
        session_token=raw_token,
    )


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    auth_service: AuthServiceDep,
) -> dict[str, str]:
    """Revoke session token and clear authentication cookie."""
    token = extract_session_token(request)
    client_ip = request.client.host if request.client else "127.0.0.1"
    if token:
        auth_service.logout(token, ip_address=client_ip)

    response.delete_cookie(key="veltrix_session", path="/")
    return {"message": "Logged out successfully."}


@router.get("/me")
async def get_current_user_profile(
    context: TenantContextDep,
    user_repo: UserRepoDep,
    org_repo: OrgRepoDep,
) -> dict[str, object]:
    """Retrieve authenticated user identity and active tenant context."""
    user = user_repo.get_by_id(context.user_id)
    org = org_repo.get_by_id(context.organization_id)

    if not user or not org:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Identity context not found.",
        )

    return {
        "user": UserResponse(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            is_platform_admin=user.is_platform_admin,
            is_active=user.is_active,
            created_at=user.created_at,
        ),
        "active_organization": OrganizationResponse(
            id=org.id,
            name=org.name,
            slug=org.slug,
            default_currency=org.default_currency,
            status=org.status,
            created_at=org.created_at,
        ),
        "role": context.role.value,
        "permissions": sorted(p.value for p in context.permissions),
    }


@router.post("/switch-org")
async def switch_organization(
    req: SwitchOrgRequest,
    request: Request,
    response: Response,
    auth_service: AuthServiceDep,
    settings: SettingsDep,
) -> dict[str, object]:
    """Switch active tenant context with session token rotation against fixation."""
    token = extract_session_token(request)
    client_ip = request.client.host if request.client else "127.0.0.1"

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    try:
        new_token, new_context, target_org = auth_service.switch_organization(
            raw_token=token,
            target_org_id=req.organization_id,
            ip_address=client_ip,
        )
    except AuthenticationRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except AccountInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except CrossTenantAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except OrganizationInactiveError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    # Set rotated session cookie aligned with session idle timeout (FIND-MS02-11)
    is_secure = settings.env == "production"
    cookie_max_age = settings.session_idle_hours * 3600
    response.set_cookie(
        key="veltrix_session",
        value=new_token,
        httponly=True,
        secure=is_secure,
        samesite="lax",
        max_age=cookie_max_age,
        path="/",
    )

    return {
        "message": f"Successfully switched to organization '{target_org.name}'.",
        "active_organization_id": target_org.id,
        "role": new_context.role.value,
        "permissions": sorted(p.value for p in new_context.permissions),
        "session_token": new_token,
    }


@router.post("/change-password")
async def change_password(
    req: ChangePasswordRequest,
    request: Request,
    response: Response,
    context: TenantContextDep,
    auth_service: AuthServiceDep,
) -> dict[str, str]:
    """Change user password and invalidate existing sessions."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    try:
        auth_service.change_password(
            user_id=context.user_id,
            current_password=req.current_password,
            new_password=req.new_password,
            revoke_other_sessions=True,
            ip_address=client_ip,
        )
    except InvalidCredentialsError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PasswordComplexityError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    response.delete_cookie(key="veltrix_session", path="/")
    return {"message": "Password changed successfully. Existing sessions have been revoked."}
