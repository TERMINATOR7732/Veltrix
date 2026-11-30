"""Centralized Role-Based Access Control (RBAC) Policy Engine.

Enforces explicit permissions across platform roles with a strict fail-closed
default-deny security policy.
"""

import logging

from veltrix_daemon.security.models import Permission, Role

logger = logging.getLogger("veltrix_daemon.security.rbac")


class AuthorizationError(Exception):
    """Base exception for authorization rejections."""


class AccessDeniedError(AuthorizationError):
    """Raised when an active role lacks the required permission."""

    def __init__(self, role: Role, permission: Permission) -> None:
        role_str = getattr(role, "value", str(role))
        perm_str = getattr(permission, "value", str(permission))
        msg = f"Access denied: role '{role_str}' does not possess required permission '{perm_str}'."
        super().__init__(msg)
        self.role = role
        self.permission = permission


# Approved Capability Matrix Mapping Role -> Set of Permissions
ROLE_PERMISSIONS_MATRIX: dict[Role, set[Permission]] = {
    Role.PLATFORM_ADMIN: {
        Permission.ORG_ADMIN,
        Permission.SYSTEM_ADMIN,
    },
    Role.ORG_OWNER: {
        Permission.COSTS_READ,
        Permission.SOURCES_IMPORT,
        Permission.SOURCES_MANAGE,
        Permission.ANOMALIES_MANAGE,
        Permission.BUDGETS_MANAGE,
        Permission.RESOURCES_READ,
        Permission.RESOURCES_WRITE,
        Permission.SIMULATIONS_RUN,
        Permission.RECS_APPROVE,
        Permission.EVIDENCE_RECORD,
        Permission.SAVINGS_CERTIFY,
        Permission.LEDGER_READ,
        Permission.AUDIT_EXPORT,
        Permission.ORG_ADMIN,
    },
    Role.ORG_ADMIN: {
        Permission.COSTS_READ,
        Permission.SOURCES_IMPORT,
        Permission.SOURCES_MANAGE,
        Permission.ANOMALIES_MANAGE,
        Permission.BUDGETS_MANAGE,
        Permission.RESOURCES_READ,
        Permission.RESOURCES_WRITE,
        Permission.SIMULATIONS_RUN,
        Permission.RECS_APPROVE,
        Permission.EVIDENCE_RECORD,
        Permission.SAVINGS_CERTIFY,
        Permission.LEDGER_READ,
        Permission.AUDIT_EXPORT,
        Permission.ORG_ADMIN,
    },
    Role.FINOPS_ANALYST: {
        Permission.COSTS_READ,
        Permission.ANOMALIES_MANAGE,
        Permission.RESOURCES_READ,
        Permission.SIMULATIONS_RUN,
        Permission.LEDGER_READ,
        Permission.AUDIT_EXPORT,
        # FINOPS_ANALYST: read-only on resources; no write/ingest/purge
    },
    Role.INFRASTRUCTURE_ANALYST: {
        Permission.COSTS_READ,
        Permission.ANOMALIES_MANAGE,
        Permission.RESOURCES_READ,
        Permission.RESOURCES_WRITE,  # may register resources and ingest metrics
        Permission.SIMULATIONS_RUN,
        Permission.EVIDENCE_RECORD,
    },
    Role.AUDITOR: {
        Permission.COSTS_READ,
        Permission.RESOURCES_READ,
        Permission.LEDGER_READ,
        Permission.AUDIT_EXPORT,
    },
    Role.READ_ONLY_VIEWER: {
        Permission.COSTS_READ,
        Permission.RESOURCES_READ,
        # READ_ONLY_VIEWER: no write, no ingest, no purge
    },
}


def get_permissions_for_role(role: Role) -> set[Permission]:
    """Retrieve the set of permissions mapped to a role.

    Fails closed to empty set for unknown or unmapped roles.
    """
    return ROLE_PERMISSIONS_MATRIX.get(role, set()).copy()


def has_permission(role: Role, permission: Permission) -> bool:
    """Evaluate whether a role possesses a specific permission under default-deny."""
    allowed = get_permissions_for_role(role)
    return permission in allowed


def check_permission(role: Role, permission: Permission) -> None:
    """Enforce permission check; raises AccessDeniedError if unauthorized."""
    if not has_permission(role, permission):
        role_str = getattr(role, "value", str(role))
        perm_str = getattr(permission, "value", str(permission))
        logger.warning(
            "Authorization failure: Role '%s' attempted to execute action requiring '%s'",
            role_str,
            perm_str,
        )
        raise AccessDeniedError(role, permission)
