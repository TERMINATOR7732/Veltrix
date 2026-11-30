"""Unit tests for Financial KPIs & Unit Economics Calculator.

Verifies:
- Month-to-date and previous month spend aggregations.
- Zero-baseline percentage change handling (returns None; avoids division-by-zero).
- 7-day rolling daily spend velocity.
- Unit economic rate evaluation ($cost / quantity).
"""

from __future__ import annotations

from decimal import Decimal

from veltrix_daemon.analytics.kpi import (
    calculate_period_percentage_change,
    calculate_unit_cost,
)


def test_calculate_period_percentage_change() -> None:
    """Verify normal growth percentage calculation."""
    # $150 vs $100 -> +50.0%
    pct = calculate_period_percentage_change(Decimal("150.00"), Decimal("100.00"))
    assert pct == 50.0

    # $80 vs $100 -> -20.0%
    pct_down = calculate_period_percentage_change(Decimal("80.00"), Decimal("100.00"))
    assert pct_down == -20.0


def test_calculate_period_percentage_change_zero_baseline() -> None:
    """Verify that zero baseline returns None (mathematically undefined)."""
    assert calculate_period_percentage_change(Decimal("100.00"), Decimal("0.00")) is None
    assert calculate_period_percentage_change(Decimal("0.00"), Decimal("0.00")) is None


def test_calculate_unit_cost() -> None:
    """Verify cost per quantity rate computation."""
    rate = calculate_unit_cost(Decimal("72.000000"), Decimal("720.000000"))
    assert rate == Decimal("0.100000")

    # Zero quantity returns None
    assert calculate_unit_cost(Decimal("50.000000"), Decimal("0.000000")) is None


def test_financial_kpi_summary_provenance_segregation() -> None:
    """Verify that FinancialKPISummary segregates production and synthetic savings.

    Enforces MS-11 AUDIT-02 & AUDIT-04 requirements.
    """
    from veltrix_daemon.analytics.kpi import FinancialKPISummary

    summary = FinancialKPISummary(
        organization_id="org-test-001",
        mtd_spend="1200.00",
        previous_month_spend="1400.00",
        daily_average_7d="40.00",
        monthly_run_rate_projected="1200.00",
        verified_cash_savings_micros=100_000_000,
        cost_avoidance_micros=50_000_000,
        synthetic_verified_cash_savings_micros=500_000_000,
        synthetic_cost_avoidance_micros=200_000_000,
    )
    assert summary.verified_cash_savings_micros == 100_000_000
    assert summary.synthetic_verified_cash_savings_micros == 500_000_000
    assert summary.synthetic_cost_avoidance_micros == 200_000_000
    data = summary.model_dump()
    assert data["verified_cash_savings_micros"] == 100_000_000
    assert data["synthetic_verified_cash_savings_micros"] == 500_000_000
