"""Unit Tests for Orphaned Resource Waste Detection."""

from __future__ import annotations

from decimal import Decimal

from veltrix_daemon.resources.models import (
    CanonicalResourceIdentity,
    OrphanState,
    ResourceType,
)
from veltrix_daemon.resources.orphans import OrphanDetectionEngine, is_retention_protected
from veltrix_daemon.resources.topology import TopologyGraph


def _make_res(
    res_id: str,
    res_type: ResourceType,
    status: str = "available",
    tags: dict[str, str] | None = None,
) -> CanonicalResourceIdentity:
    return CanonicalResourceIdentity(
        id=res_id,
        organization_id="org_orphans",
        crn=f"crn:orphans:{res_id}",
        provider_native_id=f"native_{res_id}",
        name=f"Asset {res_id}",
        resource_type=res_type,
        region="us-south",
        status=status,
        tags=tags or {},
        first_seen_at="2026-11-01T00:00:00Z",
        last_seen_at="2026-11-09T00:00:00Z",
    )


def test_is_retention_protected() -> None:
    """Verify retention tag detection."""
    assert is_retention_protected({"retention": "retain"}) is True
    assert is_retention_protected({"backup": "cold-standby"}) is True
    assert is_retention_protected({"dr": "disaster-recovery"}) is True
    assert is_retention_protected({"env": "development"}) is False
    assert is_retention_protected({}) is False


def test_unattached_volume_confirmed_orphan_fixture01() -> None:
    """Fixture 01: Unattached Block Volume >= 7 days (168h) -> CONFIRMED_ORPHAN."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    vol = _make_res("vol_01", ResourceType.IBM_VPC_VOLUME, status="available")
    graph.add_resource(vol)

    finding = engine.evaluate_resource(
        resource=vol,
        graph=graph,
        observation_window_hours=168.0,
        poll_count=14,
        gross_monthly_cost=Decimal("100.00"),
        recent_iops=0.0,
        has_commitment_lock=False,
    )
    assert finding is not None
    assert finding.orphan_state == OrphanState.CONFIRMED_ORPHAN
    assert finding.net_avoidable_savings_usd == "100.00"
    assert finding.status == "ACTIONABLE"


def test_recently_detached_volume_fixture02() -> None:
    """Fixture 02: Volume detached 2 hours ago -> POTENTIAL_ORPHAN ($0 savings)."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    vol = _make_res("vol_02", ResourceType.IBM_VPC_VOLUME, status="available")
    graph.add_resource(vol)

    finding = engine.evaluate_resource(
        resource=vol,
        graph=graph,
        observation_window_hours=2.0,  # 2h < 168h
        poll_count=1,
        gross_monthly_cost=Decimal("70.00"),
        recent_iops=0.0,
        has_commitment_lock=False,
    )
    assert finding is not None
    assert finding.orphan_state == OrphanState.POTENTIAL_ORPHAN
    assert finding.net_avoidable_savings_usd == "0.00"
    assert finding.status == "OBSERVATION"


def test_active_telemetry_override_protection_fixture03() -> None:
    """Fixture 03: Active I/O (> 5 IOPS) halts orphan classification."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    vol = _make_res("vol_03", ResourceType.IBM_VPC_VOLUME, status="available")
    graph.add_resource(vol)

    finding = engine.evaluate_resource(
        resource=vol,
        graph=graph,
        observation_window_hours=168.0,
        poll_count=14,
        gross_monthly_cost=Decimal("50.00"),
        recent_iops=180.0,  # active I/O!
        has_commitment_lock=False,
    )
    assert finding is not None
    assert finding.orphan_state == OrphanState.NOT_ORPHANED_ACTIVE_TELEMETRY
    assert finding.net_avoidable_savings_usd == "0.00"
    assert finding.status == "PROTECTED_BY_TELEMETRY"
    assert "INVENTORY_RELATIONSHIP_DESYNCHRONIZATION_WARNING" in str(finding.evidence)


def test_commitment_lock_zero_avoidable_savings() -> None:
    """Invariant 8: Active commitment contract forces net avoidable savings to $0.00."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    vol = _make_res("vol_committed", ResourceType.IBM_VPC_VOLUME, status="available")
    graph.add_resource(vol)

    finding = engine.evaluate_resource(
        resource=vol,
        graph=graph,
        observation_window_hours=200.0,
        poll_count=20,
        gross_monthly_cost=Decimal("150.00"),
        recent_iops=0.0,
        has_commitment_lock=True,  # Active 3-year commitment!
    )
    assert finding is not None
    assert finding.orphan_state == OrphanState.CONFIRMED_ORPHAN
    assert finding.gross_run_rate_usd == "150.00"
    assert finding.net_avoidable_savings_usd == "0.00"  # Zero avoidable cash savings


def test_orphan_detection_generic_storage() -> None:
    """Verify generic ResourceType.STORAGE unattached for >= 168h is CONFIRMED_ORPHAN."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    st = _make_res("st_generic", ResourceType.STORAGE, status="available")
    graph.add_resource(st)

    finding = engine.evaluate_resource(
        resource=st,
        graph=graph,
        observation_window_hours=168.0,
        poll_count=14,
        gross_monthly_cost=Decimal("45.00"),
    )
    assert finding is not None
    assert finding.category == "UNATTACHED_STORAGE"
    assert finding.orphan_state == OrphanState.CONFIRMED_ORPHAN
    assert finding.net_avoidable_savings_usd == "45.00"


def test_orphan_detection_unattached_stopped_compute() -> None:
    """Verify stopped compute instance with zero edges is flagged as orphan."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    vm = _make_res("vm_stopped", ResourceType.COMPUTE, status="stopped")
    graph.add_resource(vm)

    finding = engine.evaluate_resource(
        resource=vm,
        graph=graph,
        observation_window_hours=168.0,
        poll_count=14,
        gross_monthly_cost=Decimal("200.00"),
    )
    assert finding is not None
    assert finding.category == "UNATTACHED_STOPPED_COMPUTE"
    assert finding.orphan_state == OrphanState.CONFIRMED_ORPHAN


def test_orphan_detection_missing_parent_reference() -> None:
    """Verify resource referencing non-existent parent resource is flagged as orphan."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    child = _make_res("child_vol", ResourceType.STORAGE, status="in-use")
    child.parent_resource_id = "deleted_parent_instance"
    graph.add_resource(child)

    finding = engine.evaluate_resource(
        resource=child,
        graph=graph,
        observation_window_hours=48.0,
        poll_count=4,
        gross_monthly_cost=Decimal("30.00"),
    )
    assert finding is not None
    assert finding.category == "MISSING_PARENT_REFERENCE"
    assert finding.orphan_state == OrphanState.CONFIRMED_ORPHAN


def test_orphan_detection_missing_required_ownership() -> None:
    """Verify resource with required ownership but missing owner is flagged as orphan."""
    engine = OrphanDetectionEngine()
    graph = TopologyGraph("org_orphans")
    res = _make_res("unowned_db", ResourceType.DATABASE, status="running")
    res.configuration["require_ownership"] = True
    graph.add_resource(res)

    finding = engine.evaluate_resource(
        resource=res,
        graph=graph,
        observation_window_hours=50.0,
        poll_count=5,
        gross_monthly_cost=Decimal("120.00"),
    )
    assert finding is not None
    assert finding.category == "MISSING_REQUIRED_OWNERSHIP"
    assert finding.orphan_state == OrphanState.CONFIRMED_ORPHAN
