"""Unit Tests for Veltrix RBAC Policy Engine (MS-02).

Validates default-deny capability enforcement, role permission mappings,
and AccessDeniedError exception handling across all operational roles.
"""

import pytest

from veltrix_daemon.security.models import Permission, Role
from veltrix_daemon.security.rbac import (
    AccessDeniedError,
    check_permission,
    get_permissions_for_role,
    has_permission,
)


def test_platform_admin_permissions() -> None:
    """Verify PLATFORM_ADMIN has system/org admin, but no tenant financial data access."""
    perms = get_permissions_for_role(Role.PLATFORM_ADMIN)
    expected = {Permission.SYSTEM_ADMIN, Permission.ORG_ADMIN}
    assert perms == expected
    assert has_permission(Role.PLATFORM_ADMIN, Permission.SYSTEM_ADMIN) is True
    assert has_permission(Role.PLATFORM_ADMIN, Permission.ORG_ADMIN) is True

    # Critical: Platform admin has zero access to tenant financial data without explicit membership
    financial_perms = [
        Permission.COSTS_READ,
        Permission.LEDGER_READ,
        Permission.BUDGETS_MANAGE,
        Permission.SOURCES_IMPORT,
        Permission.SOURCES_MANAGE,
    ]
    for perm in financial_perms:
        assert has_permission(Role.PLATFORM_ADMIN, perm) is False
        with pytest.raises(AccessDeniedError):
            check_permission(Role.PLATFORM_ADMIN, perm)


def test_org_owner_and_admin_permissions() -> None:
    """Verify ORG_OWNER and ORG_ADMIN have all organization permissions, excluding system:admin."""
    for role in [Role.ORG_OWNER, Role.ORG_ADMIN]:
        perms = get_permissions_for_role(role)
        assert len(perms) == 14
        assert Permission.SYSTEM_ADMIN not in perms
        assert has_permission(role, Permission.SYSTEM_ADMIN) is False

        # Should have org:admin and costs:read
        assert has_permission(role, Permission.ORG_ADMIN) is True
        assert has_permission(role, Permission.COSTS_READ) is True
        assert has_permission(role, Permission.SOURCES_MANAGE) is True
        assert has_permission(role, Permission.RESOURCES_WRITE) is True


def test_finops_analyst_permissions() -> None:
    """Verify FINOPS_ANALYST capabilities and restrictions."""
    role = Role.FINOPS_ANALYST
    expected_allowed = {
        Permission.COSTS_READ,
        Permission.ANOMALIES_MANAGE,
        Permission.RESOURCES_READ,
        Permission.SIMULATIONS_RUN,
        Permission.LEDGER_READ,
        Permission.AUDIT_EXPORT,
    }
    actual_allowed = get_permissions_for_role(role)
    assert actual_allowed == expected_allowed

    # Verify denied actions raise AccessDeniedError
    forbidden = [
        Permission.ORG_ADMIN,
        Permission.SYSTEM_ADMIN,
        Permission.SOURCES_MANAGE,
        Permission.RECS_APPROVE,
        Permission.BUDGETS_MANAGE,
        Permission.RESOURCES_WRITE,
    ]
    for perm in forbidden:
        assert has_permission(role, perm) is False
        with pytest.raises(AccessDeniedError) as exc_info:
            check_permission(role, perm)
        assert exc_info.value.role == role
        assert exc_info.value.permission == perm


def test_infrastructure_analyst_permissions() -> None:
    """Verify INFRASTRUCTURE_ANALYST capabilities and restrictions."""
    role = Role.INFRASTRUCTURE_ANALYST
    expected_allowed = {
        Permission.COSTS_READ,
        Permission.ANOMALIES_MANAGE,
        Permission.RESOURCES_READ,
        Permission.RESOURCES_WRITE,
        Permission.SIMULATIONS_RUN,
        Permission.EVIDENCE_RECORD,
    }
    actual_allowed = get_permissions_for_role(role)
    assert actual_allowed == expected_allowed

    # Should not have ledger or org admin access
    assert has_permission(role, Permission.LEDGER_READ) is False
    assert has_permission(role, Permission.ORG_ADMIN) is False


def test_auditor_permissions() -> None:
    """Verify AUDITOR capabilities (read-only audit, ledger, and export)."""
    role = Role.AUDITOR
    expected_allowed = {
        Permission.COSTS_READ,
        Permission.RESOURCES_READ,
        Permission.LEDGER_READ,
        Permission.AUDIT_EXPORT,
    }
    assert get_permissions_for_role(role) == expected_allowed
    assert has_permission(role, Permission.SOURCES_IMPORT) is False
    assert has_permission(role, Permission.RECS_APPROVE) is False
    assert has_permission(role, Permission.RESOURCES_WRITE) is False


def test_read_only_viewer_permissions() -> None:
    """Verify READ_ONLY_VIEWER has minimal inspection capabilities."""
    role = Role.READ_ONLY_VIEWER
    expected_allowed = {
        Permission.COSTS_READ,
        Permission.RESOURCES_READ,
    }
    assert get_permissions_for_role(role) == expected_allowed
    assert has_permission(role, Permission.BUDGETS_MANAGE) is False
    assert has_permission(role, Permission.SIMULATIONS_RUN) is False
    assert has_permission(role, Permission.ORG_ADMIN) is False
    assert has_permission(role, Permission.RESOURCES_WRITE) is False


def test_default_deny_on_unmapped_roles() -> None:
    """Verify system defaults to deny for unknown or undefined roles."""

    # Dummy role representation not in matrix
    class DummyRole(str):
        pass

    fake_role = DummyRole("UNKNOWN_ROLE")
    # Cast to Role to simulate unexpected string input
    assert get_permissions_for_role(fake_role) == set()  # type: ignore[arg-type]
    assert has_permission(fake_role, Permission.COSTS_READ) is False  # type: ignore[arg-type]

    with pytest.raises(AccessDeniedError):
        check_permission(fake_role, Permission.COSTS_READ)  # type: ignore[arg-type]
