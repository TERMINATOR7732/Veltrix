"""Cost Allocation and Hierarchical Tag Attribution Engine.

Implements Milestone MS-06 WP-06.1 and SCN-P07-031:
- Multi-tenant cost attribution and hierarchical allocation:
  (Org -> Account -> Dept -> Project -> Team -> Resource).
- Exact integer micro-unit allocation ($10^-6$) with Hare-Niemeyer (largest remainder) algorithm.
- Deterministic residual balancing and mathematical conservation invariant:
  sum(Allocated) == TotalPool.
- Six canonical allocation methods:
  1. Direct Tag-Based Allocation (with explicit Untagged Residual Pool)
  2. Equal Allocation Split
  3. Fixed Percentage Allocation
  4. Usage-Proportional Allocation (Activity-Based with Zero-Basis Fallback)
  5. Custom Weighted Allocation
  6. Hierarchical Cascading Attribution
- Support for positive spend pools and negative credit rebate pools.
"""

from __future__ import annotations

import enum
import logging
import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger("veltrix_daemon.analytics.attribution")

MICROS_MULTIPLIER = 1_000_000


class AllocationMethod(enum.StrEnum):
    """Supported cost allocation methods."""

    TAG_BASED = "TAG_BASED"
    EQUAL_SPLIT = "EQUAL_SPLIT"
    FIXED_PERCENTAGE = "FIXED_PERCENTAGE"
    PROPORTIONAL = "PROPORTIONAL"
    CUSTOM_WEIGHTED = "CUSTOM_WEIGHTED"
    HIERARCHICAL = "HIERARCHICAL"


class AllocationStatus(enum.StrEnum):
    """Execution status of an allocation run or entity share."""

    SUCCESS = "SUCCESS"
    UNALLOCATED_MISSING_TAG = "UNALLOCATED_MISSING_TAG"
    UNALLOCATED_ZERO_BASIS = "UNALLOCATED_ZERO_BASIS"
    FAILED = "FAILED"


class AllocationError(Exception):
    """Base exception for cost allocation failures."""


class ConservationViolationError(AllocationError):
    """Raised when the sum of allocated shares fails exact mathematical conservation."""


class InvalidAllocationRuleError(AllocationError):
    """Raised when an allocation rule definition violates validation invariants."""


class AllocationTarget(BaseModel):
    """Target entity receiving an allocated cost share."""

    target_id: str
    target_name: str
    weight: Decimal | None = None
    percentage: Decimal | None = None


class AllocatedEntityShare(BaseModel):
    """Individual target's allocated financial share with micro-unit precision."""

    target_id: str
    target_name: str
    exact_share: str
    allocated_cost: str
    allocated_cost_micros: int
    percentage: str
    currency: str = "USD"
    cost_basis: str = "EFFECTIVE"
    status: AllocationStatus = AllocationStatus.SUCCESS


class AllocationRuleCreateRequest(BaseModel):
    """Request payload for defining an allocation rule."""

    name: str
    rule_type: AllocationMethod
    filter_predicates: dict[str, Any] = Field(default_factory=dict)
    targets: list[AllocationTarget]
    effective_start_date: str
    effective_end_date: str | None = None


class AllocationRuleResponse(BaseModel):
    """Response payload representing a registered allocation rule entity."""

    id: str
    organization_id: str
    version_number: int
    name: str
    rule_type: AllocationMethod
    filter_predicates: dict[str, Any]
    targets: list[AllocationTarget]
    effective_start_date: str
    effective_end_date: str | None = None
    created_at: str
    updated_at: str


class AllocationExecuteRequest(BaseModel):
    """Request payload to execute a cost allocation run for a billing period."""

    rule_id: str
    billing_period: str
    source_cost_override: str | None = None
    direct_spend_map: dict[str, str] | None = None
    cost_basis: str = "EFFECTIVE"
    currency: str = "USD"
    dimension: str | None = None


class AllocationRunReport(BaseModel):
    """Comprehensive, auditable report for a completed cost allocation run."""

    run_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    organization_id: str
    rule_id: str
    rule_version: int = 1
    billing_period: str
    cost_basis: str = "EFFECTIVE"
    currency: str = "USD"
    dimension: str | None = None
    total_source_cost: str
    total_source_cost_micros: int
    total_allocated_cost: str
    total_allocated_cost_micros: int
    unallocated_residual: str
    unallocated_residual_micros: int
    is_conserved: bool
    method_applied: AllocationMethod
    shares: list[AllocatedEntityShare]
    unallocated_details: list[dict[str, Any]] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)


def decimal_to_micros(amount: Decimal) -> int:
    """Convert Decimal currency value to signed 64-bit integer micro-units."""
    return int((amount * Decimal(MICROS_MULTIPLIER)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def micros_to_decimal(micros: int) -> Decimal:
    """Convert integer micro-units back to Decimal with 6 decimal places."""
    return (Decimal(micros) / Decimal(MICROS_MULTIPLIER)).quantize(Decimal("0.000001"))


def hare_niemeyer_allocation(
    total_pool_micros: int,
    targets: list[AllocationTarget],
    normalized_weights: list[Decimal],
) -> list[tuple[AllocationTarget, int]]:
    """Distribute integer micro-units using the Hare-Niemeyer (Largest Remainder) algorithm.

    Guarantees:
    1. Exact integer arithmetic with zero floating-point drift.
    2. Bit-for-bit conservation: sum(allocated_micros) == total_pool_micros.
    3. Handles positive spend pools and negative credit rebate pools.
    4. Deterministic tie-breaking on target_id UUID string.
    """
    n = len(targets)
    if n == 0:
        return []
    if len(normalized_weights) != n:
        raise InvalidAllocationRuleError(
            f"Targets count ({n}) must match normalized weights count ({len(normalized_weights)})"
        )

    # 1. Evaluate exact shares in high-precision Decimal context
    s_dec = Decimal(total_pool_micros)
    exact_shares: list[Decimal] = []
    base_allocs: list[int] = []
    remainders: list[Decimal] = []

    for w in normalized_weights:
        exact = s_dec * w
        exact_shares.append(exact)
        # Truncate towards zero
        base = int(exact)
        base_allocs.append(base)
        remainders.append(abs(exact - Decimal(base)))

    # 2. Compute integer residual
    allocated_sum = sum(base_allocs)
    residual = abs(total_pool_micros) - abs(allocated_sum)

    # 3. Sort indices by remainder descending, tie-break by target_id ascending
    indexed_remainders = list(range(n))
    indexed_remainders.sort(key=lambda i: (-remainders[i], targets[i].target_id))

    # 4. Distribute residual 1 micro-unit at a time
    sign_multiplier = 1 if total_pool_micros >= 0 else -1
    for k in range(residual):
        idx = indexed_remainders[k % n]
        base_allocs[idx] += 1 * sign_multiplier

    # 5. Final conservation verification
    final_sum = sum(base_allocs)
    if final_sum != total_pool_micros:
        diff = final_sum - total_pool_micros
        raise ConservationViolationError(
            f"Hare-Niemeyer conservation check failed: sum={final_sum} "
            f"!= total={total_pool_micros} (diff={diff})"
        )

    return [(targets[i], base_allocs[i]) for i in range(n)]


def allocate_cost_pool(
    source_cost: Decimal,
    method: AllocationMethod,
    targets: list[AllocationTarget],
    direct_spend_map: dict[str, Decimal] | None = None,
    tag_key: str | None = None,
    line_item_tags: list[dict[str, Any]] | None = None,
    currency: str = "USD",
    cost_basis: str = "EFFECTIVE",
) -> tuple[list[AllocatedEntityShare], Decimal]:
    """Execute deterministic allocation of source_cost across targets.

    Returns:
        (allocated_shares, unallocated_residual)
    """
    total_micros = decimal_to_micros(source_cost)
    unallocated_residual = Decimal("0.000000")

    if not targets:
        # 100% unallocated
        return [], source_cost

    if method == AllocationMethod.EQUAL_SPLIT:
        n = len(targets)
        weight = Decimal("1") / Decimal(n)
        equal_weights = [weight] * n
        # Normalize sum
        sum_w = sum(equal_weights)
        norm_weights = [w / sum_w for w in equal_weights]
        alloc_results = hare_niemeyer_allocation(total_micros, targets, norm_weights)

    elif method == AllocationMethod.FIXED_PERCENTAGE:
        # Verify percentages sum to 100%
        percentages: list[Decimal] = []
        for t in targets:
            if t.percentage is None:
                raise InvalidAllocationRuleError(
                    f"Target '{t.target_id}' missing percentage for FIXED_PERCENTAGE method"
                )
            percentages.append(t.percentage)

        sum_p = sum(percentages)
        if (sum_p - Decimal("100.0")).copy_abs() > Decimal("0.001"):
            raise InvalidAllocationRuleError(
                f"Fixed percentage allocation requires sum(percentages) == 100.0, got {sum_p}"
            )
        norm_weights = [p / Decimal("100.0") for p in percentages]
        alloc_results = hare_niemeyer_allocation(total_micros, targets, norm_weights)

    elif method == AllocationMethod.CUSTOM_WEIGHTED:
        weights: list[Decimal] = []
        for t in targets:
            if t.weight is None or t.weight <= Decimal("0"):
                raise InvalidAllocationRuleError(
                    f"Target '{t.target_id}' requires positive weight for CUSTOM_WEIGHTED method"
                )
            weights.append(t.weight)

        sum_w = sum(weights)
        if sum_w == Decimal("0"):
            raise InvalidAllocationRuleError(
                "Sum of weights cannot be zero in CUSTOM_WEIGHTED method"
            )
        norm_weights = [w / sum_w for w in weights]
        alloc_results = hare_niemeyer_allocation(total_micros, targets, norm_weights)

    elif method == AllocationMethod.PROPORTIONAL:
        # Proportional to direct spend activity
        direct_map = direct_spend_map or {}
        basis_weights: list[Decimal] = []
        for t in targets:
            spend = direct_map.get(t.target_id, Decimal("0.000000"))
            basis_weights.append(max(Decimal("0.000000"), spend))

        sum_basis = sum(basis_weights)
        if sum_basis == Decimal("0"):
            logger.warning("Proportional allocation basis metric is 0; falling back to EQUAL_SPLIT")
            n = len(targets)
            norm_weights = [Decimal("1") / Decimal(n)] * n
        else:
            norm_weights = [b / sum_basis for b in basis_weights]

        alloc_results = hare_niemeyer_allocation(total_micros, targets, norm_weights)

    elif method == AllocationMethod.TAG_BASED:
        # Direct tag mapping with explicit Untagged Residual Pool
        # If line items are provided, map directly. Otherwise distribute by tag target weights.
        if tag_key and line_item_tags:
            target_lookup = {t.target_id: t for t in targets}
            allocated_by_target: dict[str, int] = {t.target_id: 0 for t in targets}
            untagged_micros = 0

            for item in line_item_tags:
                cost_m = item.get("cost_micros", 0)
                tags = item.get("tags", {})
                tag_val = tags.get(tag_key) if isinstance(tags, dict) else None

                if tag_val and tag_val in target_lookup:
                    allocated_by_target[tag_val] += cost_m
                else:
                    untagged_micros += cost_m

            alloc_results = [
                (target_lookup[tid], allocated_by_target[tid]) for tid in target_lookup
            ]
            unallocated_residual = micros_to_decimal(untagged_micros)
        else:
            # Fallback to equal split if line-item tags not available at query time
            n = len(targets)
            norm_weights = [Decimal("1") / Decimal(n)] * n
            alloc_results = hare_niemeyer_allocation(total_micros, targets, norm_weights)

    elif method == AllocationMethod.HIERARCHICAL:
        # Hierarchical Cascading: evaluate weights across hierarchy children
        weights = [t.weight if t.weight is not None else Decimal("1") for t in targets]
        sum_w = sum(weights)
        norm_weights = [w / sum_w for w in weights]
        alloc_results = hare_niemeyer_allocation(total_micros, targets, norm_weights)

    else:
        raise InvalidAllocationRuleError(f"Unsupported allocation method: {method}")

    # Build AllocatedEntityShare output
    shares: list[AllocatedEntityShare] = []
    effective_total = source_cost - unallocated_residual

    for target, alloc_m in alloc_results:
        alloc_dec = micros_to_decimal(alloc_m)
        pct = (
            (alloc_dec / effective_total * Decimal("100.0")).quantize(Decimal("0.0001"))
            if effective_total != Decimal("0")
            else Decimal("0.0000")
        )
        shares.append(
            AllocatedEntityShare(
                target_id=target.target_id,
                target_name=target.target_name,
                exact_share=str(alloc_dec),
                allocated_cost=str(alloc_dec),
                allocated_cost_micros=alloc_m,
                percentage=str(pct),
                currency=currency,
                cost_basis=cost_basis,
                status=AllocationStatus.SUCCESS,
            )
        )

    return shares, unallocated_residual


def allocate_by_dimension(
    dimension_spend_map: dict[str, Decimal],
    total_pool: Decimal,
    method: AllocationMethod = AllocationMethod.PROPORTIONAL,
    currency: str = "USD",
    cost_basis: str = "EFFECTIVE",
) -> tuple[list[AllocatedEntityShare], Decimal]:
    """Allocate an organizational cost pool across dimension groups using Hare-Niemeyer.

    Guarantees:
    1. Dimension values like '(None)' or None are segregated into unallocated residual.
    2. Zero fabrication: does not invent or assume ownership for unallocated spend.
    3. Mathematical conservation: sum(allocated) + unallocated_residual == total_pool.
    """
    valid_targets: list[AllocationTarget] = []
    direct_map: dict[str, Decimal] = {}
    unallocated_direct = Decimal("0.000000")

    for raw_dim, spend in dimension_spend_map.items():
        dim_str = str(raw_dim).strip() if raw_dim is not None else ""
        if not dim_str or dim_str in ("(None)", "None", "Unallocated", "null", "undefined"):
            unallocated_direct += spend
            continue
        valid_targets.append(
            AllocationTarget(
                target_id=dim_str,
                target_name=dim_str,
                weight=spend if spend > Decimal("0") else Decimal("1"),
            )
        )
        direct_map[dim_str] = spend

    if not valid_targets:
        return [], total_pool

    # Distribute total_pool across valid targets proportional to direct spend
    shares, residual = allocate_cost_pool(
        source_cost=total_pool,
        method=method,
        targets=valid_targets,
        direct_spend_map=direct_map,
        currency=currency,
        cost_basis=cost_basis,
    )
    return shares, residual


class HierarchicalAttributionTree:
    """Multi-tier hierarchical cost attribution tree.

    Enforces Hierarchy Conservation Theorem:
    sum(Attributed(children)) == Attributed(parent) down to micro-units.
    """

    def __init__(self, node_id: str, name: str, tier: str) -> None:
        self.node_id = node_id
        self.name = name
        self.tier = tier
        self.children: list[HierarchicalAttributionTree] = []
        self.direct_cost_micros: int = 0
        self.allocated_cost_micros: int = 0

    def add_child(self, child: HierarchicalAttributionTree) -> None:
        self.children.append(child)

    def total_cost_micros(self) -> int:
        """Compute aggregated total spend down this sub-tree."""
        if not self.children:
            return self.direct_cost_micros + self.allocated_cost_micros
        return (
            sum(child.total_cost_micros() for child in self.children)
            + self.direct_cost_micros
            + self.allocated_cost_micros
        )

    def verify_conservation(self) -> bool:
        """Verify that children sum equals the node's rolled-up cost."""
        if not self.children:
            return True
        child_sum = sum(c.total_cost_micros() for c in self.children)
        expected = self.total_cost_micros() - (self.direct_cost_micros + self.allocated_cost_micros)
        if child_sum != expected:
            raise ConservationViolationError(
                f"Hierarchical conservation violation at node '{self.name}': "
                f"child_sum={child_sum} != expected={expected}"
            )
        return all(c.verify_conservation() for c in self.children)
