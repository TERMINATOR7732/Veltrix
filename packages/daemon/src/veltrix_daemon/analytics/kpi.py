"""Financial KPIs, Unit Economics & Run-Rate Calculator.

Implements Milestone MS-06 WP-06.6:
- Unit economics evaluation (spend per transaction, spend per CPU-hour, etc.).
- Month-to-date (MTD), previous month, and period-over-period financial growth rates.
- Strict zero-baseline percentage rules (returns None when previous spend is zero).
- 7-day rolling daily spend velocity.
- CostBasis separation (EFFECTIVE vs BILLED).
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger("veltrix_daemon.analytics.kpi")


class UnitCostMetric(BaseModel):
    """Unit economic metric evaluating cost per physical/business usage unit."""

    service_name: str
    unit_name: str
    total_cost: str
    total_quantity: str
    unit_cost_rate: str  # cost / quantity evaluated in high precision


class FinancialKPISummary(BaseModel):
    """Executive KPI summary and unit economics scorecard."""

    organization_id: str
    cost_basis: str = "EFFECTIVE"
    reporting_currency: str = "USD"
    mtd_spend: str
    previous_month_spend: str
    mom_percentage_change: float | None = None
    daily_average_7d: str
    monthly_run_rate_projected: str
    verified_cash_savings_micros: int = 0
    cost_avoidance_micros: int = 0
    synthetic_verified_cash_savings_micros: int = 0
    synthetic_cost_avoidance_micros: int = 0
    unit_metrics: list[UnitCostMetric] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


def calculate_period_percentage_change(
    current_spend: Decimal,
    previous_spend: Decimal,
) -> float | None:
    """Calculate percentage change between two financial periods.

    Strict FinOps Rule:
    If previous_spend == 0, returns None (percentage is mathematically undefined;
    never fabricate +Infinity or division-by-zero crashes).
    """
    if previous_spend == Decimal("0.000000") or previous_spend == Decimal("0"):
        return None

    pct = ((current_spend - previous_spend) / previous_spend) * Decimal("100.0")
    return round(float(pct), 2)


def calculate_unit_cost(
    total_cost: Decimal,
    total_quantity: Decimal,
) -> Decimal | None:
    """Calculate unit cost rate = total_cost / total_quantity.

    Returns None if quantity is zero.
    """
    if total_quantity <= Decimal("0"):
        return None
    return (total_cost / total_quantity).quantize(Decimal("0.000001"))
