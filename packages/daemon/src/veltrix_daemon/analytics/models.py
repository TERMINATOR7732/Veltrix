"""Data models for DuckDB Analytics Engine & Cost Explorer.

Defines request/response schemas, filter models, and aggregation types
conforming to VELTRIX-ENG-02-EXPLORER and VELTRIX_API_CONTRACTS.
"""

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Granularity(StrEnum):
    """Time aggregation grain."""

    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    TOTAL = "TOTAL"


class CostBasis(StrEnum):
    """Cost measurement basis."""

    EFFECTIVE_COST = "EffectiveCost"
    BILLED_COST = "BilledCost"


class TimeBasis(StrEnum):
    """Temporal grouping axis."""

    CHARGE_PERIOD = "ChargePeriodStart"
    BILLING_PERIOD = "BillingPeriodStart"


class FilterOperator(StrEnum):
    """Allowed filter predicate operators."""

    EQUALS = "EQUALS"
    NOT_EQUALS = "NOT_EQUALS"
    IN = "IN"
    CONTAINS = "CONTAINS"
    GREATER_THAN = "GREATER_THAN"
    LESS_THAN = "LESS_THAN"


class QueryFilter(BaseModel):
    """Filter predicate for dimensional filtering."""

    model_config = ConfigDict(extra="forbid")

    dimension: str
    operator: FilterOperator = FilterOperator.EQUALS
    value: Any


class CostExplorerQueryRequest(BaseModel):
    """Request payload for multi-dimensional slice-and-dice query."""

    model_config = ConfigDict(extra="forbid")

    start_date: str = Field(description="ISO-8601 start date (YYYY-MM-DD)")
    end_date: str = Field(description="ISO-8601 end date (YYYY-MM-DD)")
    granularity: Granularity = Granularity.DAILY
    cost_basis: CostBasis = CostBasis.EFFECTIVE_COST
    time_basis: TimeBasis = TimeBasis.CHARGE_PERIOD
    dimensions: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=lambda: ["EffectiveCost", "BilledCost"])
    filters: list[QueryFilter] = Field(default_factory=list)
    sort_by: str | None = None
    sort_order: str = Field(default="DESC", pattern="^(?i)(ASC|DESC)$")
    limit: int = Field(default=100, ge=1, le=1000)


class CostExplorerQueryResponse(BaseModel):
    """Structured analytical result set for Cost Explorer."""

    execution_time_ms: float
    rows_scanned: int
    currency: str = "USD"
    total: dict[str, str] = Field(
        description="Top-line totals of requested metrics as exact decimal strings"
    )
    data: list[dict[str, Any]] = Field(default_factory=list)
    reconciliation_conserved: bool = True


class DailySpendItem(BaseModel):
    """Spend metrics for a single UTC calendar day."""

    date: str
    effective_cost: str
    billed_cost: str
    record_count: int


class ServiceSpendItem(BaseModel):
    """Spend breakdown by cloud service."""

    service_name: str
    service_category: str
    effective_cost: str
    billed_cost: str
    percentage: str | None = None


class SpendSummaryResponse(BaseModel):
    """Top-level spend KPI summary and trend reconciliation."""

    period_start: str
    period_end: str
    total_effective_cost: str
    total_billed_cost: str
    currency: str = "USD"
    top_services: list[ServiceSpendItem] = Field(default_factory=list)
    daily_trend: list[DailySpendItem] = Field(default_factory=list)


def calculate_percentage_variance(
    current_cost: Decimal,
    baseline_cost: Decimal,
) -> Decimal | None:
    """Calculate percentage variance adhering to the Zero-Baseline Governance Rule.

    Returns None for zero-baseline or negative baseline cases to prevent +Infinity%
    or misleading percentage inversions.
    """
    if baseline_cost == Decimal("0.000000"):
        if current_cost == Decimal("0.000000"):
            return Decimal("0.00")
        return None  # New spend

    if baseline_cost < Decimal("0.000000"):
        return None  # Negative/credit baseline

    return ((current_cost - baseline_cost) / baseline_cost) * Decimal("100.00")
