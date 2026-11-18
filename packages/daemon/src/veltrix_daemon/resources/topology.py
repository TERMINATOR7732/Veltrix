"""Directed Acyclic Graph (DAG) for Cloud Infrastructure Topology.

Implements WP-07.5 and Section 5 of Prompt:
- Resource identity and provider identifier preservation.
- Topological dependency modeling: ATTACHED_TO, CONTAINS, ROUTES_TO, PROTECTS, REPLACED_BY.
- Strict multi-tenant isolation: rejects cross-tenant relationship edges.
- Unattached / orphaned graph node traversal.
"""

from __future__ import annotations

import logging

from veltrix_daemon.resources.models import (
    AttachmentState,
    CanonicalResourceIdentity,
    RelationshipType,
    ResourceRelationship,
)

logger = logging.getLogger("veltrix_daemon.resources.topology")


class CrossTenantTopologyError(PermissionError):
    """Raised when an attempt is made to link resources across tenant boundaries."""


class TopologyGraph:
    """In-memory directed topological graph for a specific organization."""

    def __init__(self, organization_id: str) -> None:
        self.organization_id = organization_id
        self._nodes: dict[str, CanonicalResourceIdentity] = {}
        # Outgoing edges: source_id -> list[ResourceRelationship]
        self._outgoing: dict[str, list[ResourceRelationship]] = {}
        # Incoming edges: target_id -> list[ResourceRelationship]
        self._incoming: dict[str, list[ResourceRelationship]] = {}

    @property
    def node_count(self) -> int:
        return len(self._nodes)

    @property
    def edge_count(self) -> int:
        return sum(len(edges) for edges in self._outgoing.values())

    def add_resource(self, resource: CanonicalResourceIdentity) -> None:
        """Add a canonical resource node to the graph with tenant verification."""
        if resource.organization_id != self.organization_id:
            raise CrossTenantTopologyError(
                f"Resource '{resource.id}' belongs to org '{resource.organization_id}', "
                f"expected '{self.organization_id}'."
            )
        self._nodes[resource.id] = resource
        self._outgoing.setdefault(resource.id, [])
        self._incoming.setdefault(resource.id, [])

    def get_resource(self, resource_id: str) -> CanonicalResourceIdentity | None:
        return self._nodes.get(resource_id)

    def list_resources(self) -> list[CanonicalResourceIdentity]:
        return list(self._nodes.values())

    def add_relationship(self, relationship: ResourceRelationship) -> None:
        """Add a directed edge between two resources in the same tenant."""
        if relationship.organization_id != self.organization_id:
            raise CrossTenantTopologyError(
                f"Relationship '{relationship.id}' belongs to org "
                f"'{relationship.organization_id}', expected '{self.organization_id}'."
            )

        src = self._nodes.get(relationship.source_resource_id)
        tgt = self._nodes.get(relationship.target_resource_id)

        if src is not None and src.organization_id != self.organization_id:
            raise CrossTenantTopologyError("Source resource belongs to a foreign organization.")
        if tgt is not None and tgt.organization_id != self.organization_id:
            raise CrossTenantTopologyError("Target resource belongs to a foreign organization.")

        self._outgoing.setdefault(relationship.source_resource_id, []).append(relationship)
        self._incoming.setdefault(relationship.target_resource_id, []).append(relationship)

    def get_outgoing_edges(
        self, resource_id: str, rel_type: RelationshipType | None = None
    ) -> list[ResourceRelationship]:
        """Get outgoing dependency edges from this resource."""
        edges = self._outgoing.get(resource_id, [])
        if rel_type is not None:
            edges = [e for e in edges if e.relationship_type == rel_type and e.is_active]
        return edges

    def get_incoming_edges(
        self, resource_id: str, rel_type: RelationshipType | None = None
    ) -> list[ResourceRelationship]:
        """Get incoming dependency edges pointing to this resource."""
        edges = self._incoming.get(resource_id, [])
        if rel_type is not None:
            edges = [e for e in edges if e.relationship_type == rel_type and e.is_active]
        return edges

    def is_unattached(self, resource_id: str) -> bool:
        """Verify whether a resource has zero active incoming or outgoing attachment edges."""
        outgoing_attachments = self.get_outgoing_edges(resource_id, RelationshipType.ATTACHED_TO)
        incoming_attachments = self.get_incoming_edges(resource_id, RelationshipType.ATTACHED_TO)
        outgoing_routes = self.get_outgoing_edges(resource_id, RelationshipType.ROUTES_TO)

        return (
            len(outgoing_attachments) == 0
            and len(incoming_attachments) == 0
            and len(outgoing_routes) == 0
        )

    def update_attachment_states(self) -> None:
        """Reconcile attachment state dimension across all resources in the graph."""
        for res_id, res in self._nodes.items():
            if res.resource_type.value in (
                "ibm_vpc_volume",
                "ibm_floating_ip",
                "ibm_file_share",
                "ibm_public_gateway",
            ):
                if self.is_unattached(res_id):
                    res.attachment_state = AttachmentState.UNATTACHED
                else:
                    res.attachment_state = AttachmentState.ATTACHED
            elif res.resource_type.value == "ibm_load_balancer":
                routes = self.get_outgoing_edges(res_id, RelationshipType.ROUTES_TO)
                if len(routes) == 0:
                    res.attachment_state = AttachmentState.UNATTACHED
                else:
                    res.attachment_state = AttachmentState.ATTACHED
            else:
                res.attachment_state = AttachmentState.NOT_APPLICABLE
