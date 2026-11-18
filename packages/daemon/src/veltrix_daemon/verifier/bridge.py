"""16-Component Financial Reconciliation Bridge & Conservation Engine (MS-09).

Implements exact integer micro-USD financial conservation checking, signed cash realization
under commitment locks, and zero-investment ROI guards.
"""

from veltrix_daemon.verifier.models import FinancialBridgeDTO


def compute_financial_bridge(
    baseline_spend_micros: int,
    final_observed_spend_micros: int,
    attributed_efficiency_savings_micros: int,
    workload_volume_variance_micros: int = 0,
    workload_mix_variance_micros: int = 0,
    vendor_rate_variance_micros: int = 0,
    fx_variance_micros: int = 0,
    commitment_lock_variance_micros: int = 0,
    vendor_credits_variance_micros: int = 0,
    statutory_taxes_variance_micros: int = 0,
    support_charges_variance_micros: int = 0,
    shared_transit_variance_micros: int = 0,
    persistent_storage_variance_micros: int = 0,
    persistent_ip_variance_micros: int = 0,
    migration_overlap_variance_micros: int = 0,
    implementation_cost_variance_micros: int = 0,
    restated_billing_variance_micros: int = 0,
    implementation_cost_total_micros: int = 0,
) -> FinancialBridgeDTO:
    """Computes the 16-component financial reconciliation bridge and checks conservation.

    Invariant:
    final_observed_spend == baseline_spend + sum(14 variances) - attributed_savings.
    remainder == 0 micro-USD.
    """
    variance_sum = (
        workload_volume_variance_micros
        + workload_mix_variance_micros
        + vendor_rate_variance_micros
        + fx_variance_micros
        + commitment_lock_variance_micros
        + vendor_credits_variance_micros
        + statutory_taxes_variance_micros
        + support_charges_variance_micros
        + shared_transit_variance_micros
        + persistent_storage_variance_micros
        + persistent_ip_variance_micros
        + migration_overlap_variance_micros
        + implementation_cost_variance_micros
        + restated_billing_variance_micros
    )

    expected_observed = baseline_spend_micros + variance_sum - attributed_efficiency_savings_micros
    remainder = final_observed_spend_micros - expected_observed
    is_conserved = remainder == 0

    # ROI & Payback calculations
    # Monthly benefit in USD
    monthly_benefit_usd = attributed_efficiency_savings_micros / 1_000_000.0
    impl_cost_usd = implementation_cost_total_micros / 1_000_000.0

    if impl_cost_usd > 0.0:
        if monthly_benefit_usd > 0.0:
            payback_months: float | None = round(impl_cost_usd / monthly_benefit_usd, 4)
        else:
            payback_months = None

        net_12m_benefit = (12.0 * monthly_benefit_usd) - impl_cost_usd
        roi_12m_percent: float | None = round((net_12m_benefit / impl_cost_usd) * 100.0, 2)
        roi_status = "COMPUTED"
    else:
        # Zero investment cost guard (AUDIT-P06-06 / Fixture 38)
        payback_months = 0.0
        roi_12m_percent = None
        roi_status = "UNDEFINED (N/A — Zero Implementation Cost)"

    return FinancialBridgeDTO(
        baseline_spend_micros=baseline_spend_micros,
        workload_volume_variance_micros=workload_volume_variance_micros,
        workload_mix_variance_micros=workload_mix_variance_micros,
        vendor_rate_variance_micros=vendor_rate_variance_micros,
        fx_variance_micros=fx_variance_micros,
        commitment_lock_variance_micros=commitment_lock_variance_micros,
        vendor_credits_variance_micros=vendor_credits_variance_micros,
        statutory_taxes_variance_micros=statutory_taxes_variance_micros,
        support_charges_variance_micros=support_charges_variance_micros,
        shared_transit_variance_micros=shared_transit_variance_micros,
        persistent_storage_variance_micros=persistent_storage_variance_micros,
        persistent_ip_variance_micros=persistent_ip_variance_micros,
        migration_overlap_variance_micros=migration_overlap_variance_micros,
        implementation_cost_variance_micros=implementation_cost_variance_micros,
        restated_billing_variance_micros=restated_billing_variance_micros,
        attributed_efficiency_savings_micros=attributed_efficiency_savings_micros,
        final_observed_spend_micros=final_observed_spend_micros,
        reconciliation_remainder_micros=remainder,
        is_fully_conserved=is_conserved,
        payback_period_months=payback_months,
        economic_roi_12m_percent=roi_12m_percent,
        roi_status_text=roi_status,
    )


def compute_signed_cash_realization(
    gross_savings_micros: int,
    unreallocated_commitment_micros: int = 0,
) -> tuple[int, int]:
    """Computes cash savings vs commitment-protected savings under the Signed Cash Invariant.

    Returns:
        (cash_savings_micros, commitment_protected_savings_micros)
    """
    if gross_savings_micros >= 0:
        cash = max(0, gross_savings_micros - unreallocated_commitment_micros)
        protected = min(gross_savings_micros, unreallocated_commitment_micros)
        return cash, protected
    else:
        # Negative outcome preserved explicitly: cash loss reflects regression
        cash = gross_savings_micros - unreallocated_commitment_micros
        return cash, 0
