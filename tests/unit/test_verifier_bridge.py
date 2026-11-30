"""Unit tests for MS-09 16-Component Financial Reconciliation Bridge."""

from veltrix_daemon.verifier.bridge import compute_financial_bridge, compute_signed_cash_realization


def test_financial_bridge_conservation_check() -> None:
    """Verifies Fixture 27: 16-Component Financial Bridge Conservation Check (AUDIT-P06-08)."""
    # baseline = $10,000, attributed savings = $2,000
    # observed = $8,500
    # variances = +$500 (e.g. rate variance = +$200, volume variance = +$300)
    # expected = 10,000 + 500 - 2,000 = 8,500. Remainder = 0
    bridge = compute_financial_bridge(
        baseline_spend_micros=10_000_000_000,
        final_observed_spend_micros=8_500_000_000,
        attributed_efficiency_savings_micros=2_000_000_000,
        vendor_rate_variance_micros=200_000_000,
        workload_volume_variance_micros=300_000_000,
        implementation_cost_total_micros=500_000_000,
    )
    assert bridge.is_fully_conserved is True
    assert bridge.reconciliation_remainder_micros == 0
    assert bridge.payback_period_months is not None
    assert bridge.payback_period_months > 0.0


def test_signed_cash_realization_commitment_absorption() -> None:
    """Verifies Fixture 52: Commitment Absorption vs Incremental Cash Savings."""
    # Gross savings = $100/hr ($100,000,000 micros)
    # Active commitment = $100/hr ($100,000,000 micros)
    cash, protected = compute_signed_cash_realization(
        gross_savings_micros=100_000_000,
        unreallocated_commitment_micros=100_000_000,
    )
    assert cash == 0
    assert protected == 100_000_000


def test_signed_cash_realization_negative_regression() -> None:
    """Verifies Fixture 22 & Fixture 51: Negative Gross Operational Savings Under a Commitment."""
    # Emergency VM upsize causes gross savings = -$50/hr (-$50,000,000 micros)
    # Negative outcome must NOT be truncated to 0!
    cash, protected = compute_signed_cash_realization(
        gross_savings_micros=-50_000_000,
        unreallocated_commitment_micros=20_000_000,
    )
    assert cash == -70_000_000  # Explicit cash loss preserved
    assert protected == 0


def test_zero_investment_roi_guard() -> None:
    """Verifies Fixture 38 Case B & Fixture 53: Zero-Investment ROI Edge Case."""
    # Automated deletion with zero cost ($I = $0.00)
    bridge = compute_financial_bridge(
        baseline_spend_micros=1_000_000_000,
        final_observed_spend_micros=900_000_000,
        attributed_efficiency_savings_micros=100_000_000,
        implementation_cost_total_micros=0,
    )
    assert bridge.payback_period_months == 0.0
    assert bridge.economic_roi_12m_percent is None
    assert "Zero Implementation Cost" in bridge.roi_status_text
