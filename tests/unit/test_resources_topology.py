"""Unit Tests for Resource Topology Graph & Tenant Isolation."""

from __future__ import annotations

import pytest

from veltrix_daemon.resources.models import (
    AttachmentState,
    CanonicalResourceIdentity,
    RelationshipType,
    ResourceRelationship,
    ResourceType,
)
from veltrix_daemon.resources.topology import CrossTenantTopologyError, TopologyGraph


def _make_resource(
    res_id: str, org_id: str, res_type: ResourceType = ResourceType.IBM_VPC_INSTANCE
) -> CanonicalResourceIdentity:
    return CanonicalResourceIdentity(
        id=res_id,
        organization_id=org_id,
        crn=f"crn:veltrix:test:{res_id}",
        provider_native_id=f"native_{res_id}",
        name=f"Resource {res_id}",
        resource_type=res_type,
        region="us-south",
        status="running",
        first_seen_at="2026-11-09T00:00:00Z",
        last_seen_at="2026-11-09T10:00:00Z",
    )


def test_topology_graph_add_resource_and_lookup() -> None:
    """Verify adding nodes and retrieving them from graph."""
    graph = TopologyGraph(organization_id="org_topo_01")
    res1 = _make_resource("r1", "org_topo_01")
    graph.add_resource(res1)

    assert graph.node_count == 1
    assert graph.get_resource("r1") == res1
    assert graph.get_resource("nonexistent") is None


def test_topology_graph_cross_tenant_resource_rejection() -> None:
    """Verify cross-tenant resource node addition is rejected."""
    graph = TopologyGraph(organization_id="org_alpha")
    foreign_res = _make_resource("r_beta", "org_beta")

    with pytest.raises(CrossTenantTopologyError):
        graph.add_resource(foreign_res)


def test_topology_graph_cross_tenant_relationship_rejection() -> None:
    """Verify relationship edge between cross-tenant nodes is rejected."""
    graph = TopologyGraph(organization_id="org_alpha")
    res1 = _make_resource("r1", "org_alpha")
    graph.add_resource(res1)

    rel = ResourceRelationship(
        id="rel_cross",
        organization_id="org_beta",  # mismatched org
        source_resource_id="r1",
        target_resource_id="r2",
        relationship_type=RelationshipType.ATTACHED_TO,
        observed_at="2026-11-09T10:00:00Z",
    )
    with pytest.raises(CrossTenantTopologyError):
        graph.add_relationship(rel)


def test_topology_graph_unattached_status_reconciliation() -> None:
    """Verify unattached volume detection and attachment state updates."""
    graph = TopologyGraph(organization_id="org_unattached")
    vm = _make_resource("vm1", "org_unattached", ResourceType.IBM_VPC_INSTANCE)
    vol_attached = _make_resource("vol_att", "org_unattached", ResourceType.IBM_VPC_VOLUME)
    vol_orphaned = _make_resource("vol_orph", "org_unattached", ResourceType.IBM_VPC_VOLUME)

    graph.add_resource(vm)
    graph.add_resource(vol_attached)
    graph.add_resource(vol_orphaned)

    # Attach vol_attached to vm
    rel = ResourceRelationship(
        id="rel_att",
        organization_id="org_unattached",
        source_resource_id="vol_att",
        target_resource_id="vm1",
        relationship_type=RelationshipType.ATTACHED_TO,
        observed_at="2026-11-09T10:00:00Z",
    )
    graph.add_relationship(rel)

    graph.update_attachment_states()

    assert graph.is_unattached("vol_att") is False
    assert vol_attached.attachment_state == AttachmentState.ATTACHED

    assert graph.is_unattached("vol_orph") is True
    assert vol_orphaned.attachment_state == AttachmentState.UNATTACHED


def test_topology_graph_self_referential_relationship_rejected() -> None:
    """Verify self-referential dependency relationship is rejected."""
    graph = TopologyGraph(organization_id="org_self")
    res1 = _make_resource("r1", "org_self")
    graph.add_resource(res1)

    rel = ResourceRelationship(
        id="rel_self",
        organization_id="org_self",
        source_resource_id="r1",
        target_resource_id="r1",
        relationship_type=RelationshipType.DEPENDS_ON,
        observed_at="2026-11-09T10:00:00Z",
    )
    with pytest.raises(ValueError, match="Self-referential"):
        graph.add_relationship(rel)


def test_topology_graph_summary() -> None:
    """Verify structural topology summary returns exact node, edge, and unattached counts."""
    graph = TopologyGraph(organization_id="org_summary")
    vm = _make_resource("vm1", "org_summary", ResourceType.COMPUTE)
    storage = _make_resource("st1", "org_summary", ResourceType.STORAGE)
    db = _make_resource("db1", "org_summary", ResourceType.DATABASE)

    graph.add_resource(vm)
    graph.add_resource(storage)
    graph.add_resource(db)

    rel = ResourceRelationship(
        id="rel_1",
        organization_id="org_summary",
        source_resource_id="st1",
        target_resource_id="vm1",
        relationship_type=RelationshipType.ATTACHED_TO,
        observed_at="2026-11-09T10:00:00Z",
    )
    graph.add_relationship(rel)

    summary = graph.get_summary()
    assert summary.organization_id == "org_summary"
    assert summary.node_count == 3
    assert summary.edge_count == 1
    assert summary.resource_types["compute"] == 1
    assert summary.resource_types["storage"] == 1
    assert summary.resource_types["database"] == 1
    assert summary.relationships_by_type["ATTACHED_TO"] == 1


def test_canonical_resource_identity_multi_cloud_metadata() -> None:
    """Verify multi-cloud metadata fields and defaults on CanonicalResourceIdentity."""
    res = CanonicalResourceIdentity(
        id="res_aws_01",
        organization_id="org_cloud",
        name="api-gateway-service",
        resource_type=ResourceType.SERVERLESS,
        provider="aws",
        provider_resource_type="aws_lambda_function",
        environment="production",
        owner="core-infra",
        first_seen_at="2026-11-09T00:00:00Z",
        last_seen_at="2026-11-09T12:00:00Z",
    )
    assert res.provider == "aws"
    assert res.provider_resource_type == "aws_lambda_function"
    assert res.environment == "production"
    assert res.owner == "core-infra"
    assert res.crn == ""
    assert res.region == "global"
