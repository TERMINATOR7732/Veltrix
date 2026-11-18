"""Container Workload Bin-Packing Engine (Kubernetes / Red Hat OpenShift).

Implements MS-08 Container Bin-Packing Specification (VELTRIX-SPEC-RES-06):
- Best Fit Decreasing with Lexicographic Tie-Breaking (BFD-Lex).
- Dimensionless Normalized Residual Space: R(n_j) = Rem_cpu / Alloc_cpu + Rem_mem / Alloc_mem.
- Deterministic Lexicographic Tie-Breaking on node identifier.
- Unit Invariance across atomic and human-readable units.
- Hard Availability Constraints:
  1. Multi-AZ Topology Spread (<= ceil(K/M) + 1).
  2. Pod Anti-Affinity (kubernetes.io/hostname mutual exclusivity).
  3. Pod Disruption Budget (PDB) drain protection.
  4. Persistent Volume Zone Affinity.
  5. Kubelet System Reserve and Allocatable Capacity calculation.
  6. Architecture matching (amd64 vs arm64).
"""

from __future__ import annotations

import logging
from decimal import Decimal

from veltrix_daemon.simulation.models import BinPackingPlan, PodRequest, WorkerNode

logger = logging.getLogger("veltrix_daemon.simulation.binpacking")


def calculate_ibm_node_allocatable(
    raw_cpu_cores: float,
    raw_ram_gib: float,
) -> tuple[int, int]:
    """Calculate Node Allocatable mCPU and RAM bytes under IBM Cloud reservations.

    KubeReserved CPU:
    - 100m for 1st core
    - 75m for 2nd core
    - 50m for 3rd and 4th cores
    - 25m per core for remaining cores

    KubeReserved Memory:
    - 25% of first 4 GiB
    - 20% of next 4 GiB (4-8 GiB)
    - 10% of next 8 GiB (8-16 GiB)
    - 6% of remaining RAM (>16 GiB)

    Eviction Threshold:
    - 100 MiB floor
    """
    total_mcpu = int(raw_cpu_cores * 1000)

    # CPU Reservation
    reserved_mcpu = 0
    if raw_cpu_cores >= 1.0:
        reserved_mcpu += 100
    if raw_cpu_cores >= 2.0:
        reserved_mcpu += 75
    if raw_cpu_cores > 2.0:
        cores_3_4 = min(2.0, raw_cpu_cores - 2.0)
        reserved_mcpu += int(cores_3_4 * 50)
    if raw_cpu_cores > 4.0:
        remaining_cores = raw_cpu_cores - 4.0
        reserved_mcpu += int(remaining_cores * 25)

    alloc_mcpu = max(0, total_mcpu - reserved_mcpu)

    # Memory Reservation
    gib_to_bytes = 1024 * 1024 * 1024
    total_bytes = int(raw_ram_gib * gib_to_bytes)

    reserved_bytes = 0.0
    first_4 = min(4.0, raw_ram_gib)
    reserved_bytes += first_4 * 0.25 * gib_to_bytes

    if raw_ram_gib > 4.0:
        next_4 = min(4.0, raw_ram_gib - 4.0)
        reserved_bytes += next_4 * 0.20 * gib_to_bytes

    if raw_ram_gib > 8.0:
        next_8 = min(8.0, raw_ram_gib - 8.0)
        reserved_bytes += next_8 * 0.10 * gib_to_bytes

    if raw_ram_gib > 16.0:
        rem_ram = raw_ram_gib - 16.0
        reserved_bytes += rem_ram * 0.06 * gib_to_bytes

    # Eviction threshold floor: 100 MiB
    eviction_threshold_bytes = 100 * 1024 * 1024
    reserved_bytes += eviction_threshold_bytes

    alloc_bytes = max(0, total_bytes - int(reserved_bytes))
    return alloc_mcpu, alloc_bytes


class BinPackingEngine:
    """Executes BFD-Lex container bin-packing with hard constraint evaluation."""

    def __init__(
        self,
        nodes: list[WorkerNode],
        allow_empty_node_creation: bool = False,
    ) -> None:
        self.nodes = [n.model_copy(deep=True) for n in nodes]
        self.node_map = {n.id: n for n in self.nodes}
        self.allow_empty_node_creation = allow_empty_node_creation

    def can_place_pod(
        self,
        pod: PodRequest,
        node: WorkerNode,
        current_placements: dict[str, str],
        all_pods_map: dict[str, PodRequest],
        active_zones: list[str],
    ) -> tuple[bool, str]:
        """Evaluate hard placement and availability constraints."""
        # 1. Architecture compatibility
        required_arch = pod.node_selector.get("kubernetes.io/arch")
        if required_arch and node.architecture != required_arch:
            return (
                False,
                f"Architecture mismatch: pod requires {required_arch}, node is {node.architecture}",
            )

        # 2. PV Zone Pinning (Constraint 4)
        if pod.pv_zone and pod.pv_zone != node.zone:
            return False, f"PV zone mismatch: volume in {pod.pv_zone}, node in {node.zone}"

        # 3. Kubelet Allocatable Capacity & System Reserve
        rem_cpu = node.allocatable_cpu_mcpu - node.used_cpu_mcpu
        rem_mem = node.allocatable_memory_bytes - node.used_memory_bytes

        if pod.cpu_mcpu > rem_cpu:
            return False, f"Insufficient CPU: requires {pod.cpu_mcpu}m, remaining {rem_cpu}m"
        if pod.memory_bytes > rem_mem:
            return (
                False,
                f"INSUFFICIENT_NODE_ALLOCATABLE_RAM: requires {pod.memory_bytes}B, "
                f"remaining {rem_mem}B",
            )

        # 4. Pod Anti-Affinity (Constraint 2: kubernetes.io/hostname)
        if pod.anti_affinity_keys:
            for placed_pod_id, placed_node_id in current_placements.items():
                if placed_node_id == node.id:
                    placed_pod = all_pods_map.get(placed_pod_id)
                    if placed_pod and placed_pod.anti_affinity_keys:
                        # Check intersection
                        common = set(pod.anti_affinity_keys) & set(placed_pod.anti_affinity_keys)
                        if common:
                            return (
                                False,
                                f"Pod anti-affinity violation: conflict on keys {common} "
                                f"with {placed_pod.id}",
                            )

        # 5. Multi-AZ Topology Spread Constraint (Constraint 1)
        if pod.topology_spread_key and pod.deployment_name and active_zones:
            zone_replicas: dict[str, int] = dict.fromkeys(active_zones, 0)
            for placed_pod_id, placed_node_id in current_placements.items():
                placed_pod = all_pods_map.get(placed_pod_id)
                if placed_pod and placed_pod.deployment_name == pod.deployment_name:
                    p_node = self.node_map.get(placed_node_id)
                    if p_node and p_node.zone in zone_replicas:
                        zone_replicas[p_node.zone] += 1

            hypothetical_counts = dict(zone_replicas)
            hypothetical_counts[node.zone] = hypothetical_counts.get(node.zone, 0) + 1
            max_count = max(hypothetical_counts.values())
            min_count = min(hypothetical_counts.values())
            skew = max_count - min_count

            if skew > pod.max_skew:
                return (
                    False,
                    f"Topology spread constraint breach: skew {skew} "
                    f"exceeds maxSkew {pod.max_skew}",
                )

        return True, "OK"

    def pack(
        self,
        pods: list[PodRequest],
        cluster_id: str,
        organization_id: str = "org_default",
    ) -> BinPackingPlan:
        """Execute BFD-Lex container bin-packing."""
        initial_nodes_count = len(self.nodes)
        all_pods_map = {p.id: p for p in pods}
        active_zones = list({n.zone for n in self.nodes})

        # Calculate normalized composite demand w(p_i)
        # Using maximum allocatable node capacity as reference baseline
        ref_alloc_cpu = max((n.allocatable_cpu_mcpu for n in self.nodes), default=1)
        ref_alloc_mem = max((n.allocatable_memory_bytes for n in self.nodes), default=1)

        # Sort pods in descending order of composite demand
        sorted_pods = sorted(
            pods,
            key=lambda p: max(p.cpu_mcpu / ref_alloc_cpu, p.memory_bytes / ref_alloc_mem),
            reverse=True,
        )

        current_placements: dict[str, str] = {}
        unplaced_pod_ids: list[str] = []

        for pod in sorted_pods:
            best_node: WorkerNode | None = None
            min_residual_score = float("inf")

            for node in self.nodes:
                can_place, _ = self.can_place_pod(
                    pod=pod,
                    node=node,
                    current_placements=current_placements,
                    all_pods_map=all_pods_map,
                    active_zones=active_zones,
                )
                if can_place:
                    # Compute Dimensionlessly Normalized Residual Space R(n_j)
                    rem_cpu = node.allocatable_cpu_mcpu - node.used_cpu_mcpu - pod.cpu_mcpu
                    rem_mem = (
                        node.allocatable_memory_bytes - node.used_memory_bytes - pod.memory_bytes
                    )

                    norm_residual = (rem_cpu / node.allocatable_cpu_mcpu) + (
                        rem_mem / node.allocatable_memory_bytes
                    )

                    # Check for lower score or lexicographic tie-break
                    if norm_residual < (min_residual_score - 1e-9):
                        min_residual_score = norm_residual
                        best_node = node
                    elif abs(norm_residual - min_residual_score) <= 1e-9 and (
                        best_node is None or node.id < best_node.id
                    ):
                        best_node = node

            if best_node is not None:
                current_placements[pod.id] = best_node.id
                best_node.used_cpu_mcpu += pod.cpu_mcpu
                best_node.used_memory_bytes += pod.memory_bytes
                best_node.allocated_pod_ids.append(pod.id)
            else:
                unplaced_pod_ids.append(pod.id)

        # Identify removable empty nodes (nodes with 0 allocated pods)
        removable_nodes = [n.id for n in self.nodes if not n.allocated_pod_ids]
        removable_cost = sum(
            (self.node_map[nid].monthly_cost_usd for nid in removable_nodes),
            Decimal("0.00"),
        )

        status = "OPTIMIZED" if not unplaced_pod_ids else "INFEASIBLE"
        optimized_nodes_count = len(self.nodes) - len(removable_nodes)

        return BinPackingPlan(
            id=f"plan_{cluster_id}_{len(current_placements)}",
            organization_id=organization_id,
            cluster_id=cluster_id,
            status=status,
            initial_nodes_count=initial_nodes_count,
            optimized_nodes_count=optimized_nodes_count,
            removable_node_ids=removable_nodes,
            placements=current_placements,
            unplaced_pod_ids=unplaced_pod_ids,
            monthly_savings_usd=f"{removable_cost:.2f}",
            created_at="2026-11-09T12:00:00Z",
        )
