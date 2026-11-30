"""Unit tests for Cost Allocation and Hare-Niemeyer Attribution Engine.

Verifies:
- Hare-Niemeyer largest-remainder allocation over positive pools and negative rebate pools.
- Exact integer micro-unit conservation: sum(allocated) == total_pool.
- Deterministic tie-breaking on target_id UUID string.
- Direct tag-based allocation with explicit untagged residual pool.
- Fixed percentage validation (sum == 100.0).
- Proportional allocation with zero-basis fallback to equal split.
- Hierarchical attribution tree conservation theorem.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from veltrix_daemon.analytics.attribution import (
    AllocationMethod,
    AllocationTarget,
    HierarchicalAttributionTree,
    InvalidAllocationRuleError,
    allocate_cost_pool,
    decimal_to_micros,
    hare_niemeyer_allocation,
    micros_to_decimal,
)


def test_decimal_micros_conversion() -> None:
    """Verify bidirectional micro-unit conversion precision."""
    val = Decimal("123.456789")
    micros = decimal_to_micros(val)
    assert micros == 123456789

    back = micros_to_decimal(micros)
    assert back == Decimal("123.456789")


def test_hare_niemeyer_three_way_equal_split() -> None:
    """Test Case 01: Three-way equal split of $100.00 USD (100,000,000 micros).

    100M / 3 = 33,333,333 base + 1 remainder.
    Target with lowest UUID receives the 1 micro-unit residual.
    """
    targets = [
        AllocationTarget(target_id="uuid_c", target_name="Team Gamma"),
        AllocationTarget(target_id="uuid_a", target_name="Team Alpha"),
        AllocationTarget(target_id="uuid_b", target_name="Team Beta"),
    ]
    norm_weights = [Decimal("1") / Decimal("3")] * 3
    total_micros = 100_000_000

    results = hare_niemeyer_allocation(total_micros, targets, norm_weights)

    # Convert results to dict by target_id
    alloc_map = {t.target_id: m for t, m in results}

    # uuid_a has lexicographically lowest UUID among equal remainders, so it gets +1 micro
    assert alloc_map["uuid_a"] == 33_333_334
    assert alloc_map["uuid_b"] == 33_333_333
    assert alloc_map["uuid_c"] == 33_333_333

    # Exact conservation proof
    assert sum(alloc_map.values()) == total_micros


def test_hare_niemeyer_negative_credit_rebate_pool() -> None:
    """Test Case 02: Three-way equal split of -$100.00 USD credit pool.

    -100M / 3 = -33,333,333 base, residual = 1 micro.
    Sign multiplier -1 assigns -1 micro to uuid_a.
    """
    targets = [
        AllocationTarget(target_id="uuid_a", target_name="Team Alpha"),
        AllocationTarget(target_id="uuid_b", target_name="Team Beta"),
        AllocationTarget(target_id="uuid_c", target_name="Team Gamma"),
    ]
    norm_weights = [Decimal("1") / Decimal("3")] * 3
    total_micros = -100_000_000

    results = hare_niemeyer_allocation(total_micros, targets, norm_weights)
    alloc_map = {t.target_id: m for t, m in results}

    assert alloc_map["uuid_a"] == -33_333_334
    assert alloc_map["uuid_b"] == -33_333_333
    assert alloc_map["uuid_c"] == -33_333_333

    # Exact conservation proof
    assert sum(alloc_map.values()) == total_micros


def test_fixed_percentage_allocation_with_remainders() -> None:
    """Test Case 03: Unequal percentages with rounding remainders.

    $1,234.56 USD distributed 45.3%, 32.4%, 22.3%.
    """
    targets = [
        AllocationTarget(target_id="t1", target_name="Payments", percentage=Decimal("45.3")),
        AllocationTarget(target_id="t2", target_name="Mobile", percentage=Decimal("32.4")),
        AllocationTarget(target_id="t3", target_name="Analytics", percentage=Decimal("22.3")),
    ]
    source_cost = Decimal("1234.560000")

    shares, residual = allocate_cost_pool(
        source_cost=source_cost,
        method=AllocationMethod.FIXED_PERCENTAGE,
        targets=targets,
    )

    assert residual == Decimal("0.000000")
    total_alloc = sum((Decimal(s.allocated_cost) for s in shares), Decimal("0"))
    assert total_alloc == source_cost
    assert len(shares) == 3


def test_fixed_percentage_invalid_sum_rejection() -> None:
    """Verify that percentage sum != 100% raises InvalidAllocationRuleError."""
    targets = [
        AllocationTarget(target_id="t1", target_name="T1", percentage=Decimal("50.0")),
        AllocationTarget(target_id="t2", target_name="T2", percentage=Decimal("40.0")),
    ]
    with pytest.raises(InvalidAllocationRuleError, match=r"sum.*== 100"):
        allocate_cost_pool(
            source_cost=Decimal("100.000000"),
            method=AllocationMethod.FIXED_PERCENTAGE,
            targets=targets,
        )


def test_proportional_allocation_zero_basis_fallback() -> None:
    """Verify that proportional allocation with zero direct spend falls back to equal split."""
    targets = [
        AllocationTarget(target_id="p1", target_name="Project 1"),
        AllocationTarget(target_id="p2", target_name="Project 2"),
    ]
    direct_spend_map = {"p1": Decimal("0.000000"), "p2": Decimal("0.000000")}

    shares, residual = allocate_cost_pool(
        source_cost=Decimal("50.000000"),
        method=AllocationMethod.PROPORTIONAL,
        targets=targets,
        direct_spend_map=direct_spend_map,
    )

    assert residual == Decimal("0.000000")
    assert Decimal(shares[0].allocated_cost) == Decimal("25.000000")
    assert Decimal(shares[1].allocated_cost) == Decimal("25.000000")


def test_tag_based_allocation_with_untagged_residual() -> None:
    """Verify that line items without required tag are routed to untagged residual pool."""
    targets = [
        AllocationTarget(target_id="core", target_name="Core"),
        AllocationTarget(target_id="edge", target_name="Edge"),
    ]
    line_items = [
        {"cost_micros": 60_000_000, "tags": {"env": "core"}},
        {"cost_micros": 30_000_000, "tags": {"env": "edge"}},
        {"cost_micros": 10_000_000, "tags": {"env": "unknown"}},  # untagged
    ]
    source_cost = Decimal("100.000000")

    shares, residual = allocate_cost_pool(
        source_cost=source_cost,
        method=AllocationMethod.TAG_BASED,
        targets=targets,
        tag_key="env",
        line_item_tags=line_items,
    )

    alloc_map = {s.target_id: Decimal(s.allocated_cost) for s in shares}
    assert alloc_map["core"] == Decimal("60.000000")
    assert alloc_map["edge"] == Decimal("30.000000")
    assert residual == Decimal("10.000000")
    assert alloc_map["core"] + alloc_map["edge"] + residual == source_cost


def test_hierarchical_attribution_tree_conservation() -> None:
    """Verify Hierarchical Attribution Tree conservation theorem."""
    org = HierarchicalAttributionTree(node_id="org_1", name="Acme", tier="Organization")
    dept = HierarchicalAttributionTree(node_id="dept_1", name="Engineering", tier="Department")
    team1 = HierarchicalAttributionTree(node_id="team_1", name="Payments", tier="Team")
    team2 = HierarchicalAttributionTree(node_id="team_2", name="Platform", tier="Team")

    team1.direct_cost_micros = 40_000_000
    team2.direct_cost_micros = 60_000_000

    dept.add_child(team1)
    dept.add_child(team2)
    org.add_child(dept)

    # Department total = 40M + 60M = 100M
    assert dept.total_cost_micros() == 100_000_000
    # Org total = 100M
    assert org.total_cost_micros() == 100_000_000
    assert org.verify_conservation() is True


def test_allocate_by_dimension_missing_values() -> None:
    """Verify that unallocated/missing dimension values are segregated without fabrication."""
    from veltrix_daemon.analytics.attribution import allocate_by_dimension

    spend_map = {
        "project_alpha": Decimal("600.000000"),
        "project_beta": Decimal("300.000000"),
        "(None)": Decimal("100.000000"),  # Unallocated / missing metadata
        "": Decimal("50.000000"),  # Empty tag
    }
    total_pool = Decimal("1050.000000")

    shares, residual = allocate_by_dimension(
        dimension_spend_map=spend_map,
        total_pool=total_pool,
        currency="USD",
        cost_basis="EFFECTIVE",
    )

    # Missing dimensions must be in unallocated residual, not fabricated into projects
    assert len(shares) == 2
    share_ids = [s.target_id for s in shares]
    assert "project_alpha" in share_ids
    assert "project_beta" in share_ids
    assert "(None)" not in share_ids

    total_allocated = sum((Decimal(s.allocated_cost) for s in shares), Decimal("0"))
    assert total_allocated + residual == total_pool
    # Verify exact micro-unit conservation
    assert shares[0].currency == "USD"
    assert shares[0].cost_basis == "EFFECTIVE"


def test_cost_basis_and_currency_isolation() -> None:
    """Verify that currency and cost basis are strictly preserved across allocation shares."""
    targets = [
        AllocationTarget(
            target_id="team_eur_1", target_name="EU Payments", percentage=Decimal("50.0")
        ),
        AllocationTarget(
            target_id="team_eur_2", target_name="EU Logistics", percentage=Decimal("50.0")
        ),
    ]
    shares, residual = allocate_cost_pool(
        source_cost=Decimal("500.000000"),
        method=AllocationMethod.FIXED_PERCENTAGE,
        targets=targets,
        currency="EUR",
        cost_basis="BILLED",
    )
    assert residual == Decimal("0.000000")
    assert all(s.currency == "EUR" for s in shares)
    assert all(s.cost_basis == "BILLED" for s in shares)
    assert sum((Decimal(s.allocated_cost) for s in shares), Decimal("0")) == Decimal("500.000000")
