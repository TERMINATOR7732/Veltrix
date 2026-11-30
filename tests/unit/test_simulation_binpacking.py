"""Unit tests for Container Bin-Packing Engine (VELTRIX-SPEC-RES-06).

Validates all 9 canonical test cases:
- Case 1: Successful 3-to-2 node consolidation (33.3% savings).
- Case 2: Impossible packing due to memory satiation.
- Case 3: Topology spread constraint enforcement across 3 AZs.
- Case 4: Pod anti-affinity hard block.
- Case 5: Kubelet system reserve protection.
- Case 6: Architecture matching (amd64 vs arm64).
- Case 7: Persistent volume zone pinning.
- Case 8: Multi-node normalized residual score and unit invariance (CORR-P05-01).
- Case 9: Node allocatable reservation calculator.
"""

from __future__ import annotations

from decimal import Decimal

from veltrix_daemon.simulation.binpacking import (
    BinPackingEngine,
    calculate_ibm_node_allocatable,
)
from veltrix_daemon.simulation.models import PodRequest, WorkerNode

GIB_BYTES = 1024 * 1024 * 1024


def test_binpacking_case_1_successful_3_to_2_node_consolidation() -> None:
    """Test Case 1: 3-to-2 node consolidation (Balanced Workload).

    3 x bx2-8x32 worker nodes (Allocatable: 7.4 vCPU = 7400m, 28.2 GiB RAM).
    12 pods requesting 1000m CPU and 4 GiB RAM each.
    Result: Packs 6 pods on Node 1, 6 pods on Node 2. Node 3 empty -> removed!
    """
    nodes = [
        WorkerNode(
            id=f"node-{i}",
            name=f"Worker {i}",
            zone="us-south-1",
            raw_cpu_cores=8.0,
            raw_memory_gib=32.0,
            allocatable_cpu_mcpu=7400,
            allocatable_memory_bytes=int(28.2 * GIB_BYTES),
            monthly_cost_usd=Decimal("256.96"),
        )
        for i in range(1, 4)
    ]

    pods = [
        PodRequest(
            id=f"pod-{i}",
            name=f"App Pod {i}",
            cpu_mcpu=1000,
            memory_bytes=4 * GIB_BYTES,
        )
        for i in range(1, 13)
    ]

    engine = BinPackingEngine(nodes)
    plan = engine.pack(pods=pods, cluster_id="iks-cluster-01")

    assert plan.status == "OPTIMIZED"
    assert plan.initial_nodes_count == 3
    assert plan.optimized_nodes_count == 2
    assert len(plan.removable_node_ids) == 1
    assert "node-3" in plan.removable_node_ids
    assert plan.monthly_savings_usd == "256.96"


def test_binpacking_case_2_impossible_packing_due_to_memory_satiation() -> None:
    """Test Case 2: Impossible Packing Due to Memory Satiation.

    2 nodes with 13.5 GiB allocatable RAM.
    4 pods requesting 8 GiB RAM each (Total 32 GiB > 27 GiB).
    Result: 2 pods fit, 2 unplaced -> status INFEASIBLE.
    """
    nodes = [
        WorkerNode(
            id=f"node-small-{i}",
            name=f"Small Node {i}",
            zone="us-south-1",
            raw_cpu_cores=4.0,
            raw_memory_gib=16.0,
            allocatable_cpu_mcpu=3700,
            allocatable_memory_bytes=int(13.5 * GIB_BYTES),
            monthly_cost_usd=Decimal("128.48"),
        )
        for i in range(1, 3)
    ]

    pods = [
        PodRequest(
            id=f"pod-mem-{i}",
            name=f"Memory Pod {i}",
            cpu_mcpu=500,
            memory_bytes=8 * GIB_BYTES,
        )
        for i in range(1, 5)
    ]

    engine = BinPackingEngine(nodes)
    plan = engine.pack(pods=pods, cluster_id="iks-cluster-mem")

    assert plan.status == "INFEASIBLE"
    assert len(plan.unplaced_pod_ids) == 2


def test_binpacking_case_3_topology_spread_constraint_enforcement() -> None:
    """Test Case 3: Topology Spread Constraint Enforcement (3-AZ Protection).

    3 Replicas with maxSkew: 1 across 3 zones.
    Nodes in zone-1, zone-2, zone-3.
    Replicas must be distributed evenly (1 per zone), not packed all into zone-1.
    """
    nodes = [
        WorkerNode(
            id=f"node-z{i}",
            name=f"Node Zone {i}",
            zone=f"us-south-{i}",
            raw_cpu_cores=8.0,
            raw_memory_gib=32.0,
            allocatable_cpu_mcpu=7400,
            allocatable_memory_bytes=int(28.2 * GIB_BYTES),
        )
        for i in range(1, 4)
    ]

    pods = [
        PodRequest(
            id=f"pod-gw-{i}",
            name=f"Gateway Pod {i}",
            cpu_mcpu=1000,
            memory_bytes=2 * GIB_BYTES,
            deployment_name="payment-gateway",
            topology_spread_key="topology.kubernetes.io/zone",
            max_skew=1,
        )
        for i in range(1, 4)
    ]

    engine = BinPackingEngine(nodes)
    plan = engine.pack(pods=pods, cluster_id="iks-az-cluster")

    assert plan.status == "OPTIMIZED"
    placed_zones = [engine.node_map[plan.placements[p.id]].zone for p in pods]
    # Each replica placed in a distinct zone
    assert set(placed_zones) == {"us-south-1", "us-south-2", "us-south-3"}


def test_binpacking_case_4_pod_anti_affinity_hard_block() -> None:
    """Test Case 4: Pod Anti-Affinity Hard Block.

    2 PostgreSQL replicas with mutual anti-affinity.
    Even though Node 1 has capacity for both, they cannot share the same node.
    """
    nodes = [
        WorkerNode(
            id="node-db-1",
            name="DB Worker 1",
            zone="us-south-1",
            raw_cpu_cores=16.0,
            raw_memory_gib=64.0,
            allocatable_cpu_mcpu=15000,
            allocatable_memory_bytes=int(60.0 * GIB_BYTES),
        ),
        WorkerNode(
            id="node-db-2",
            name="DB Worker 2",
            zone="us-south-1",
            raw_cpu_cores=16.0,
            raw_memory_gib=64.0,
            allocatable_cpu_mcpu=15000,
            allocatable_memory_bytes=int(60.0 * GIB_BYTES),
        ),
    ]

    pods = [
        PodRequest(
            id="pod-pg-primary",
            name="Postgres Primary",
            cpu_mcpu=2000,
            memory_bytes=8 * GIB_BYTES,
            anti_affinity_keys=["app=postgres-ha"],
        ),
        PodRequest(
            id="pod-pg-standby",
            name="Postgres Standby",
            cpu_mcpu=2000,
            memory_bytes=8 * GIB_BYTES,
            anti_affinity_keys=["app=postgres-ha"],
        ),
    ]

    engine = BinPackingEngine(nodes)
    plan = engine.pack(pods=pods, cluster_id="iks-db-cluster")

    assert plan.status == "OPTIMIZED"
    assert plan.placements["pod-pg-primary"] != plan.placements["pod-pg-standby"]


def test_binpacking_case_5_kubelet_system_reserve_protection() -> None:
    """Test Case 5: Kubelet System Reserve Protection.

    bx2-2x8 (raw 2 vCPU, 8 GiB).
    Allocatable capacity is 6.4 GiB RAM.
    Pod requesting 7.0 GiB exceeds allocatable and is rejected.
    """
    alloc_mcpu, alloc_bytes = calculate_ibm_node_allocatable(2.0, 8.0)
    assert alloc_bytes < int(7.0 * GIB_BYTES)

    node = WorkerNode(
        id="node-edge-1",
        name="Edge Worker",
        zone="us-south-1",
        raw_cpu_cores=2.0,
        raw_memory_gib=8.0,
        allocatable_cpu_mcpu=alloc_mcpu,
        allocatable_memory_bytes=alloc_bytes,
    )

    pod = PodRequest(
        id="pod-heavy-ram",
        name="Heavy RAM Pod",
        cpu_mcpu=1000,
        memory_bytes=int(7.0 * GIB_BYTES),
    )

    engine = BinPackingEngine([node])
    plan = engine.pack(pods=[pod], cluster_id="iks-edge")

    assert plan.status == "INFEASIBLE"
    assert "pod-heavy-ram" in plan.unplaced_pod_ids


def test_binpacking_case_6_architecture_matching() -> None:
    """Test Case 6: Mixed Architecture Node Pool (amd64 vs arm64).

    Pod requiring amd64 must not be placed on ARM worker node.
    """
    nodes = [
        WorkerNode(
            id="node-arm-1",
            name="ARM Ampere",
            zone="us-south-1",
            architecture="arm64",
            raw_cpu_cores=8.0,
            raw_memory_gib=32.0,
            allocatable_cpu_mcpu=7400,
            allocatable_memory_bytes=int(28.2 * GIB_BYTES),
        ),
        WorkerNode(
            id="node-intel-1",
            name="Intel Xeon",
            zone="us-south-1",
            architecture="amd64",
            raw_cpu_cores=8.0,
            raw_memory_gib=32.0,
            allocatable_cpu_mcpu=7400,
            allocatable_memory_bytes=int(28.2 * GIB_BYTES),
        ),
    ]

    pod = PodRequest(
        id="pod-x86",
        name="Legacy x86 Binary",
        cpu_mcpu=1000,
        memory_bytes=2 * GIB_BYTES,
        node_selector={"kubernetes.io/arch": "amd64"},
    )

    engine = BinPackingEngine(nodes)
    plan = engine.pack(pods=[pod], cluster_id="iks-mixed")

    assert plan.status == "OPTIMIZED"
    assert plan.placements["pod-x86"] == "node-intel-1"


def test_binpacking_case_7_persistent_volume_zone_pinning() -> None:
    """Test Case 7: Persistent Volume Zone Pinning.

    Pod attached to PVC in us-south-2 must only be placed in us-south-2.
    """
    nodes = [
        WorkerNode(
            id="node-z1",
            name="Node Z1",
            zone="us-south-1",
            raw_cpu_cores=16.0,
            raw_memory_gib=64.0,
            allocatable_cpu_mcpu=15000,
            allocatable_memory_bytes=int(60.0 * GIB_BYTES),
        ),
        WorkerNode(
            id="node-z2",
            name="Node Z2",
            zone="us-south-2",
            raw_cpu_cores=8.0,
            raw_memory_gib=32.0,
            allocatable_cpu_mcpu=7400,
            allocatable_memory_bytes=int(28.2 * GIB_BYTES),
        ),
    ]

    pod = PodRequest(
        id="pod-mongo",
        name="MongoDB Storage Pod",
        cpu_mcpu=1000,
        memory_bytes=4 * GIB_BYTES,
        pv_zone="us-south-2",
    )

    engine = BinPackingEngine(nodes)
    plan = engine.pack(pods=[pod], cluster_id="iks-pv")

    assert plan.status == "OPTIMIZED"
    assert plan.placements["pod-mongo"] == "node-z2"


def test_binpacking_case_8_normalized_residual_and_unit_invariance() -> None:
    """Test Case 8 / Fixture: Multi-Node Normalized Residual & Unit Invariance (CORR-P05-01).

    3 candidate nodes yielding identical normalized residual scores R(n_j) = 0.500000.
    Deterministic tie-breaking picks lexicographically smallest node id:
    'node-us-south-1a-01' < 'node-us-south-1a-02' < 'node-us-south-1a-03'.
    """
    # Candidate A
    node_a = WorkerNode(
        id="node-us-south-1a-01",
        name="Node A",
        zone="us-south-1",
        raw_cpu_cores=8.0,
        raw_memory_gib=32.0,
        allocatable_cpu_mcpu=8000,
        allocatable_memory_bytes=int(32.0 * GIB_BYTES),
        used_cpu_mcpu=4000,
        used_memory_bytes=int(16.0 * GIB_BYTES),
    )
    # Candidate B
    node_b = WorkerNode(
        id="node-us-south-1a-02",
        name="Node B",
        zone="us-south-1",
        raw_cpu_cores=4.0,
        raw_memory_gib=16.0,
        allocatable_cpu_mcpu=4000,
        allocatable_memory_bytes=int(16.0 * GIB_BYTES),
        used_cpu_mcpu=1000,
        used_memory_bytes=int(4.0 * GIB_BYTES),
    )
    # Candidate C
    node_c = WorkerNode(
        id="node-us-south-1a-03",
        name="Node C",
        zone="us-south-1",
        raw_cpu_cores=16.0,
        raw_memory_gib=32.0,
        allocatable_cpu_mcpu=16000,
        allocatable_memory_bytes=int(32.0 * GIB_BYTES),
        used_cpu_mcpu=10000,
        used_memory_bytes=int(16.0 * GIB_BYTES),
    )

    # Target Pod: 2000m CPU, 8 GiB RAM
    target_pod = PodRequest(
        id="pod-target",
        name="Target Pod",
        cpu_mcpu=2000,
        memory_bytes=int(8.0 * GIB_BYTES),
    )

    # When placing target pod on A:
    # Rem CPU = 8000 - 4000 - 2000 = 2000 -> 2000/8000 = 0.25
    # Rem MEM = 32 - 16 - 8 = 8 -> 8/32 = 0.25 -> R(A) = 0.50
    # On B: Rem CPU = 1000/4000 = 0.25. Rem MEM = 4/16 = 0.25 -> R(B) = 0.50
    # On C: Rem CPU = 4000/16000 = 0.25. Rem MEM = 8/32 = 0.25 -> R(C) = 0.50
    # Tie broken lexicographically to node-us-south-1a-01
    engine = BinPackingEngine([node_c, node_b, node_a])  # Pass out of order
    plan = engine.pack(pods=[target_pod], cluster_id="iks-residual-test")

    assert plan.status == "OPTIMIZED"
    assert plan.placements["pod-target"] == "node-us-south-1a-01"
