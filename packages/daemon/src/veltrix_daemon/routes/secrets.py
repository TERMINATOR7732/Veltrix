"""Organization Encrypted Secrets Management Routes (Envelope Encryption Foundation)."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from veltrix_daemon.api.dependencies import (
    SecretServiceDep,
    require_permission,
)
from veltrix_daemon.security.crypto import DecryptionError
from veltrix_daemon.security.models import (
    Permission,
    TenantContext,
)
from veltrix_daemon.security.services import (
    SecurityServiceError,
)

logger = logging.getLogger("veltrix_daemon.routes.secrets")

router = APIRouter(prefix="/api/v1/organizations", tags=["Secrets"])

SourcesManageContextDep = Annotated[
    TenantContext, Depends(require_permission(Permission.SOURCES_MANAGE))
]


class StoreSecretRequest(BaseModel):
    """Payload to store an encrypted secret."""

    secret_name: str = Field(min_length=2, max_length=100, pattern=r"^[a-zA-Z0-9_\-\.]+$")
    plaintext_value: str = Field(min_length=1)
    aad: str = ""


class RevealSecretRequest(BaseModel):
    """Payload to decrypt and retrieve a secret."""

    aad: str = ""


class RotateSecretsRequest(BaseModel):
    """Payload to trigger key version rotation and secret re-encryption."""

    new_key_version: int = Field(ge=1, description="Target key version for re-encryption")


@router.get("/{org_id}/secrets", response_model=list[str])
async def list_organization_secrets(
    org_id: str,
    context: SourcesManageContextDep,
    secret_service: SecretServiceDep,
) -> list[str]:
    """List secret identifiers belonging to the active organization."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )
    return secret_service.list_secrets(organization_id=context.organization_id, context=context)


@router.post("/{org_id}/secrets", status_code=status.HTTP_201_CREATED)
async def store_organization_secret(
    org_id: str,
    req: StoreSecretRequest,
    context: SourcesManageContextDep,
    secret_service: SecretServiceDep,
) -> dict[str, str]:
    """Encrypt and store an organization credential using envelope encryption."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    aad_bytes = req.aad.encode("utf-8") if req.aad else f"org:{org_id}".encode()
    plaintext_bytes = req.plaintext_value.encode("utf-8")

    secret_service.store_secret(
        organization_id=context.organization_id,
        secret_name=req.secret_name,
        plaintext=plaintext_bytes,
        aad=aad_bytes,
        context=context,
    )

    return {"message": f"Secret '{req.secret_name}' encrypted and stored successfully."}


@router.post("/{org_id}/secrets/{secret_name}/reveal")
async def reveal_organization_secret(
    org_id: str,
    secret_name: str,
    req: RevealSecretRequest,
    context: SourcesManageContextDep,
    secret_service: SecretServiceDep,
) -> dict[str, str]:
    """Decrypt and retrieve an organization credential."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    aad_bytes = req.aad.encode("utf-8") if req.aad else f"org:{org_id}".encode()
    try:
        decrypted = secret_service.get_secret(
            organization_id=context.organization_id,
            secret_name=secret_name,
            aad=aad_bytes,
            context=context,
        )
    except DecryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Decryption failed: {exc}",
        ) from exc
    except SecurityServiceError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return {"secret_name": secret_name, "decrypted_value": decrypted.decode("utf-8")}


@router.post("/{org_id}/secrets/rotate")
async def rotate_organization_secrets(
    org_id: str,
    req: RotateSecretsRequest,
    context: SourcesManageContextDep,
    secret_service: SecretServiceDep,
) -> dict[str, object]:
    """Rotate organization KEK and re-encrypt all stored secrets under the new key version."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    try:
        rotated_count = secret_service.rotate_organization_secrets(
            organization_id=context.organization_id,
            new_key_version=req.new_key_version,
            context=context,
        )
    except Exception as exc:
        logger.error("Secret rotation failed for organization %s: %s", org_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Secret rotation failed due to an internal error.",
        ) from exc

    msg = f"Successfully rotated {rotated_count} secret(s) to key version {req.new_key_version}."
    return {
        "message": msg,
        "rotated_count": rotated_count,
        "new_key_version": req.new_key_version,
    }


@router.delete("/{org_id}/secrets/{secret_name}")
async def delete_organization_secret(
    org_id: str,
    secret_name: str,
    context: SourcesManageContextDep,
    secret_service: SecretServiceDep,
) -> dict[str, str]:
    """Delete an encrypted organization credential."""
    if org_id != context.organization_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found in current context.",
        )

    deleted = secret_service.delete_secret(
        organization_id=context.organization_id,
        secret_name=secret_name,
        context=context,
    )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Secret not found.")

    return {"message": f"Secret '{secret_name}' deleted successfully."}
