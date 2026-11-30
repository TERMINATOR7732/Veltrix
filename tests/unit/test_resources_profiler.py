"""Unit Tests for Non-Parametric Utilization Profiling and Burstiness."""

from __future__ import annotations

from veltrix_daemon.resources.models import UtilizationState
from veltrix_daemon.resources.profiler import (
    calculate_percentile,
    evaluate_burstiness,
    profile_utilization,
)


def test_calculate_percentile_edge_cases() -> None:
    """Verify single-element, empty, and boundary percentiles."""
    assert calculate_percentile([], 50.0) == 0.0
    assert calculate_percentile([42.0], 50.0) == 42.0
    assert calculate_percentile([42.0], 0.0) == 42.0
    assert calculate_percentile([42.0], 100.0) == 42.0

    # 2 elements: [10, 20]
    data = [10.0, 20.0]
    assert calculate_percentile(data, 0.0) == 10.0
    assert calculate_percentile(data, 50.0) == 15.0
    assert calculate_percentile(data, 100.0) == 20.0


def test_evaluate_burstiness_zero_p50() -> None:
    """Verify handling when median is zero."""
    beta, is_bursty, is_protected = evaluate_burstiness(p50=0.0, p99=0.80)
    assert beta > 0.0
    assert is_bursty is True
    assert is_protected is True


def test_profile_utilization_missing_memory_telemetry() -> None:
    """Verify missing memory telemetry produces UNKNOWN_UTILIZATION and warning."""
    cpu_data = [0.10] * 30
    prof = profile_utilization(
        resource_id="res_no_mem",
        cpu_series=cpu_data,
        memory_series=None,
        min_samples=14,
    )
    assert prof.utilization_state == UtilizationState.UNKNOWN_UTILIZATION
    assert prof.p50_memory is None
    assert any("Missing in-guest memory telemetry" in w for w in prof.warnings)


def test_profile_utilization_insufficient_sample_count() -> None:
    """Verify sample count under min_samples marks INSUFFICIENT_TELEMETRY."""
    cpu_data = [0.10] * 5
    mem_data = [0.20] * 5
    prof = profile_utilization(
        resource_id="res_short",
        cpu_series=cpu_data,
        memory_series=mem_data,
        min_samples=14,
    )
    assert prof.utilization_state == UtilizationState.INSUFFICIENT_TELEMETRY
    assert any("Insufficient observation window" in w for w in prof.warnings)


def test_profile_utilization_completely_idle_state() -> None:
    """Verify completely idle workload (< 1% CPU peak, < 5% memory peak)."""
    cpu_data = [0.005] * 30
    mem_data = [0.03] * 30
    prof = profile_utilization(
        resource_id="res_idle",
        cpu_series=cpu_data,
        memory_series=mem_data,
        min_samples=14,
    )
    assert prof.utilization_state == UtilizationState.COMPLETELY_IDLE


def test_profile_utilization_mean_min_and_coverage() -> None:
    """Verify mean, minimum, and coverage statistics are computed accurately."""
    cpu_data = [0.10, 0.20, 0.30, 0.40, 0.50] * 4  # 20 samples
    mem_data = [0.30, 0.40, 0.50, 0.60, 0.70] * 4
    prof = profile_utilization(
        resource_id="res_stats",
        cpu_series=cpu_data,
        memory_series=mem_data,
        min_samples=14,
        observation_start="2026-11-09T00:00:00Z",
        observation_end="2026-11-09T10:00:00Z",
    )
    assert prof.sample_count == 20
    assert prof.mean_cpu == 0.30
    assert prof.min_cpu == 0.10
    assert prof.peak_cpu == 0.50
    assert prof.mean_memory == 0.50
    assert prof.min_memory == 0.30
    assert prof.data_coverage_ratio == 1.0
    assert prof.calculation_method == "LINEAR_INTERPOLATION"
    assert len(prof.peak_periods) > 0


def test_profile_utilization_zero_vs_missing_distinction() -> None:
    """Verify active 0% utilization is COMPLETELY_IDLE while empty series is UNKNOWN."""
    # Active zero series with sufficient samples:
    zero_cpu = [0.0] * 20
    zero_mem = [0.0] * 20
    zero_prof = profile_utilization(
        resource_id="res_zero",
        cpu_series=zero_cpu,
        memory_series=zero_mem,
        min_samples=14,
    )
    assert zero_prof.utilization_state == UtilizationState.COMPLETELY_IDLE
    assert zero_prof.peak_cpu == 0.0

    # Completely missing series:
    empty_prof = profile_utilization(
        resource_id="res_empty",
        cpu_series=[],
        memory_series=[],
    )
    assert empty_prof.utilization_state == UtilizationState.UNKNOWN_UTILIZATION
    assert empty_prof.sample_count == 0
