"""Unit Tests for Rightsizing Heuristics, Headroom Invariants & Capacity."""

from __future__ import annotations

from decimal import Decimal

from veltrix_daemon.resources.models import (
    CanonicalResourceIdentity,
    ResourceType,
    RiskTier,
    UtilizationProfile,
    UtilizationState,
    WorkloadClass,
)
from veltrix_daemon.resources.rightsizing import RightsizingEngine


def _make_compute_res(profile_name: str = "bx2-8x32") -> CanonicalResourceIdentity:
    return CanonicalResourceIdentity(
        id="inst_01",
        organization_id="org_sizing",
        crn="crn:veltrix:compute:inst_01",
        provider_native_id="native_inst_01",
        name="App Server",
        resource_type=ResourceType.IBM_VPC_INSTANCE,
        region="us-south",
        status="running",
        configuration={"profile": profile_name},
        first_seen_at="2026-10-01T00:00:00Z",
        last_seen_at="2026-11-09T00:00:00Z",
    )


def test_missing_memory_telemetry_blocks_downsizing_fixture09() -> None:
    """Fixture 09B: Missing in-guest memory telemetry blocks downsize."""
    engine = RightsizingEngine()
    res = _make_compute_res("bx2-4x16")
    prof = UtilizationProfile(
        resource_id="inst_01",
        observation_start="2026-10-01T00:00:00Z",
        observation_end="2026-11-09T00:00:00Z",
        sample_count=4000,
        p50_cpu=0.05,
        p95_cpu=0.10,
        p99_cpu=0.12,
        peak_cpu=0.15,
        p50_memory=None,
        p95_memory=None,
        p99_memory=None,
        peak_memory=None,  # Missing in-guest memory!
        burstiness_beta=2.4,
        is_bursty=False,
        is_downsize_protected=False,
        utilization_state=UtilizationState.UNKNOWN_UTILIZATION,
        limiting_dimension="NONE",
    )

    rec = engine.evaluate_compute_instance(res, prof, WorkloadClass.STANDARD_PRODUCTION)
    assert rec is not None
    assert rec.risk_tier == RiskTier.INSUFFICIENT_DATA
    assert rec.net_monthly_savings == "0.00"
    assert "INSTALL_MONITORING_AGENT_FOR_MEMORY_TELEMETRY" in str(rec.evidence)


def test_bursty_workload_downsize_protection_fixture06() -> None:
    """Fixture 06: Bursty low-average workload protected from downsize."""
    engine = RightsizingEngine()
    res = _make_compute_res("cx2-8x16")
    prof = UtilizationProfile(
        resource_id="inst_01",
        observation_start="2026-10-01T00:00:00Z",
        observation_end="2026-11-09T00:00:00Z",
        sample_count=4000,
        p50_cpu=0.005,
        p95_cpu=0.20,
        p99_cpu=0.921,
        peak_cpu=0.95,
        p50_memory=0.30,
        p95_memory=0.40,
        p99_memory=0.45,
        peak_memory=0.50,
        burstiness_beta=184.2,
        is_bursty=True,
        is_downsize_protected=True,  # Protected!
        utilization_state=UtilizationState.BURSTY_LOW_AVERAGE,
        limiting_dimension="CPU",
    )

    rec = engine.evaluate_compute_instance(res, prof, WorkloadClass.STANDARD_PRODUCTION)
    assert rec is not None
    assert rec.net_monthly_savings == "0.00"
    assert rec.status == "PROTECTED_AGAINST_BURST_AMPUTATION"


def test_hard_physical_constraint_rejection_fixture11() -> None:
    """Fixture 11: Memory demand exceeds smaller candidate capacity -> rejected."""
    engine = RightsizingEngine()
    # Current bx2-4x16 (4 vCPU, 16 GiB RAM). Peak RAM is 14.16 GiB (88.5%)
    res = _make_compute_res("bx2-4x16")
    prof = UtilizationProfile(
        resource_id="inst_01",
        observation_start="2026-10-01T00:00:00Z",
        observation_end="2026-11-09T00:00:00Z",
        sample_count=4000,
        p50_cpu=0.01,
        p95_cpu=0.015,
        p99_cpu=0.021,
        peak_cpu=0.03,  # Very low CPU
        p50_memory=0.80,
        p95_memory=0.85,
        p99_memory=0.885,
        peak_memory=0.885,  # 88.5% of 16 GiB = 14.16 GiB
        burstiness_beta=2.1,
        is_bursty=False,
        is_downsize_protected=False,
        utilization_state=UtilizationState.NORMAL_UTILIZATION,
        limiting_dimension="MEMORY",
    )

    # Attempting to downsize to bx2-2x8 (8 GiB RAM) must be REJECTED because 14.16 > 8.0!
    rec = engine.evaluate_compute_instance(res, prof, WorkloadClass.STANDARD_PRODUCTION)
    # Since all smaller candidates have <= 8 GiB RAM, none are eligible!
    assert rec is None, "Candidate with proposed RAM < peak RAM must be rejected"


def test_safe_compute_downsize_standard_production_fixture14() -> None:
    """Fixture 14: bx2-8x32 downsized to bx2-4x16 with >= 25% headroom."""
    engine = RightsizingEngine()
    # Current bx2-8x32 ($256.96/mo, 8 vCPU, 32 GiB).
    # Peak demand: 2.4 vCPU (30% of 8) and 11.8 GiB RAM (36.875% of 32).
    res = _make_compute_res("bx2-8x32")
    prof = UtilizationProfile(
        resource_id="inst_01",
        observation_start="2026-10-01T00:00:00Z",
        observation_end="2026-11-09T00:00:00Z",
        sample_count=4000,
        p50_cpu=0.10,
        p95_cpu=0.25,
        p99_cpu=0.28,
        peak_cpu=0.30,  # 0.30 * 8 = 2.4 vCPU
        p50_memory=0.20,
        p95_memory=0.32,
        p99_memory=0.35,
        peak_memory=0.36875,  # 0.36875 * 32 = 11.8 GiB
        burstiness_beta=2.8,
        is_bursty=False,
        is_downsize_protected=False,
        utilization_state=UtilizationState.NORMAL_UTILIZATION,
        limiting_dimension="MEMORY",
    )

    rec = engine.evaluate_compute_instance(res, prof, WorkloadClass.STANDARD_PRODUCTION)
    assert rec is not None
    assert rec.recommended_profile == "bx2-4x16"
    assert rec.risk_tier == RiskTier.SAFE
    # Headroom check:
    # CPU headroom: 1 - 2.4 / 4 = 40.0% >= 25%
    # RAM headroom: 1 - 11.8 / 16 = 26.25% >= 25%
    assert abs(rec.cpu_headroom - 0.40) < 1e-4
    assert abs(rec.ram_headroom - 0.2625) < 1e-4
    # Savings: 256.96 - 128.48 = $128.48
    assert rec.net_monthly_savings == "128.48"


def test_scheduled_shutdown_savings_calculation_fixture17() -> None:
    """Fixture 17: Scheduled shutdown savings with operational buffer."""
    engine = RightsizingEngine()
    result = engine.calculate_scheduled_shutdown_savings(
        compute_hourly_cost=Decimal("1.20"),
        storage_monthly_cost=Decimal("60.00"),
        networking_monthly_cost=Decimal("7.30"),
        business_hours_per_week=50.0,
        pre_warm_hours_per_day=0.5,
        drain_hours_per_day=0.5,
    )
    # Theoretical reduction: (168 - 50) / 168 = 70.24%
    assert abs(result["theoretical_reduction_pct"] - 70.24) < 0.1
    # Buffered operational reduction: 66.85%
    assert abs(result["buffered_reduction_pct"] - 66.85) < 0.1
    assert result["net_compute_savings_monthly"] == "585.60"
    assert result["post_optimization_total_monthly"] == "357.70"
    assert abs(result["overall_spend_reduction_pct"] - 62.08) < 0.1
