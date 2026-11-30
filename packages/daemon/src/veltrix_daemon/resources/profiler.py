"""Heavy-Tailed Utilization Profiler, Percentiles & Burstiness Detector.

Implements WP-07.3, WP-07.4, SCN-P07-034, SCN-P07-035, SCN-P07-036:
- Non-parametric percentile computation engine (P50, P95, P99, Max).
- Heavy-tailed power-law distribution burstiness ratio beta = P99 / P50.
- Conjunctive burstiness rule: (P50 < 0.20) and (P99 >= 0.50) and (beta >= 4.0)
  -> BURSTY_LOW_AVERAGE.
- Counter-test protecting dormant instances from false burstiness claims.
- Memory saturation headroom alert trigger (P99 >= 90% or headroom < 10%).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import UTC, datetime

from veltrix_daemon.resources.models import UtilizationProfile, UtilizationState

logger = logging.getLogger("veltrix_daemon.resources.profiler")


def calculate_percentile(data: Sequence[float], percentile: float) -> float:
    """Compute non-parametric percentile using linear interpolation (SCN-P07-034).

    percentile: float in [0.0, 100.0]
    """
    if not data:
        return 0.0

    sorted_data = sorted(data)
    n = len(sorted_data)
    if n == 1:
        return float(sorted_data[0])

    p = max(0.0, min(100.0, percentile)) / 100.0
    rank = p * (n - 1)
    lower_idx = math.floor(rank)
    upper_idx = math.ceil(rank)

    if lower_idx == upper_idx:
        return float(sorted_data[lower_idx])

    fraction = rank - lower_idx
    val = (1.0 - fraction) * sorted_data[lower_idx] + fraction * sorted_data[upper_idx]
    return float(val)


def evaluate_burstiness(
    p50: float,
    p99: float,
    threshold_beta: float = 4.0,
) -> tuple[float, bool, bool]:
    """Evaluate power-law burstiness and downsize protection (SCN-P07-035, CORR-P05-02).

    Calculates burstiness ratio: beta = P99 / P50.
    Evaluates conjunctive condition:
        (P50 < 0.20) and (P99 >= 0.50) and (beta >= threshold_beta)

    Returns:
        (beta, is_bursty, is_downsize_protected)
    """
    beta = (p99 / 0.001 if p99 > 0.0 else 0.0) if p50 <= 0.0 else p99 / p50

    # Conjunctive Rule (Fixture 06 / CORR-P05-02)
    # Both low median AND high peak AND high burstiness ratio required
    is_bursty = (p50 < 0.20) and (p99 >= 0.50) and (beta >= threshold_beta)
    is_downsize_protected = is_bursty

    return round(beta, 2), is_bursty, is_downsize_protected


def profile_utilization(
    resource_id: str,
    cpu_series: Sequence[float],
    memory_series: Sequence[float] | None = None,
    iops_series: Sequence[float] | None = None,
    network_series: Sequence[float] | None = None,
    observation_start: str = "",
    observation_end: str = "",
    min_samples: int = 14,
) -> UtilizationProfile:
    """Compute complete multi-dimensional utilization profile with safety invariants.

    Enforces:
    - Non-parametric percentile computation (SCN-P07-034).
    - Bursty power-law peak detection with conjunctive downsize protection (SCN-P07-035).
    - Memory saturation headroom alert trigger (SCN-P07-036).
    - Minimum observation threshold.
    """
    sample_count = len(cpu_series)
    warnings: list[str] = []

    if sample_count == 0:
        return UtilizationProfile(
            resource_id=resource_id,
            observation_start=observation_start,
            observation_end=observation_end,
            sample_count=0,
            p50_cpu=0.0,
            p95_cpu=0.0,
            p99_cpu=0.0,
            peak_cpu=0.0,
            burstiness_beta=0.0,
            is_bursty=False,
            is_downsize_protected=False,
            utilization_state=UtilizationState.UNKNOWN_UTILIZATION,
            limiting_dimension="NONE",
            warnings=["No metric samples available for profiling."],
        )

    # 1. CPU Statistics & Percentiles
    p50_cpu = round(calculate_percentile(cpu_series, 50.0), 4)
    p95_cpu = round(calculate_percentile(cpu_series, 95.0), 4)
    p99_cpu = round(calculate_percentile(cpu_series, 99.0), 4)
    peak_cpu = round(max(cpu_series), 4)
    mean_cpu = round(sum(cpu_series) / sample_count, 4)
    min_cpu = round(min(cpu_series), 4)

    # Peak period timestamps or indices exceeding P99
    peak_periods: list[str] = [f"sample_idx_{i}" for i, v in enumerate(cpu_series) if v >= p99_cpu]

    # 2. Burstiness Evaluation
    beta, is_bursty, is_protected = evaluate_burstiness(p50_cpu, p99_cpu)
    if is_protected:
        warnings.append(
            f"PROTECTED: Bursty low-average workload detected (P50={p50_cpu:.1%}, "
            f"P99={p99_cpu:.1%}, Beta={beta:.1f}). Downsizing strictly prohibited."
        )

    # 3. Memory Statistics & In-Guest Invariant Check
    p50_mem: float | None = None
    p95_mem: float | None = None
    p99_mem: float | None = None
    peak_mem: float | None = None
    mean_mem: float | None = None
    min_mem: float | None = None

    if memory_series is not None and len(memory_series) > 0:
        p50_mem = round(calculate_percentile(memory_series, 50.0), 4)
        p95_mem = round(calculate_percentile(memory_series, 95.0), 4)
        p99_mem = round(calculate_percentile(memory_series, 99.0), 4)
        peak_mem = round(max(memory_series), 4)
        mean_mem = round(sum(memory_series) / len(memory_series), 4)
        min_mem = round(min(memory_series), 4)

        # SCN-P07-036: Memory Saturation Headroom Alert Trigger
        # If P99 memory >= 90% (0.90) or headroom < 10%
        if p99_mem >= 0.90 or peak_mem >= 0.95:
            warnings.append(
                f"ALERT: Memory saturation risk detected (P99={p99_mem:.1%}, "
                f"Peak={peak_mem:.1%}). Headroom depleted."
            )
    else:
        warnings.append(
            "WARNING: Missing in-guest memory telemetry. "
            "Compute profile downsizing cannot be performed without memory visibility."
        )

    # 4. Storage IOPS & Network Transit
    p99_iops: float | None = None
    peak_iops: float | None = None
    if iops_series is not None and len(iops_series) > 0:
        p99_iops = round(calculate_percentile(iops_series, 99.0), 2)
        peak_iops = round(max(iops_series), 2)

    p99_net: float | None = None
    if network_series is not None and len(network_series) > 0:
        p99_net = round(calculate_percentile(network_series, 99.0), 2)

    # 5. Determine Utilization State
    if sample_count < min_samples:
        state = UtilizationState.INSUFFICIENT_TELEMETRY
        warnings.append(
            f"Insufficient observation window: {sample_count} samples provided "
            f"(minimum {min_samples} required)."
        )
    elif memory_series is None or len(memory_series) == 0:
        state = UtilizationState.UNKNOWN_UTILIZATION
    elif is_bursty:
        state = UtilizationState.BURSTY_LOW_AVERAGE
    elif peak_cpu < 0.01 and (peak_mem is None or peak_mem < 0.05):
        state = UtilizationState.COMPLETELY_IDLE
    elif p95_cpu < 0.03 and (p95_mem is None or p95_mem < 0.10):
        state = UtilizationState.MOSTLY_IDLE
    elif p95_cpu < 0.10 and (p95_mem is None or p95_mem < 0.25):
        state = UtilizationState.UNDERUTILIZED
    else:
        state = UtilizationState.NORMAL_UTILIZATION

    # 6. Determine Limiting Bottleneck Dimension
    limiting = "CPU"
    if p99_mem is not None and p99_mem > p99_cpu:
        limiting = "MEMORY"
    if p99_iops is not None and p99_iops > 1000.0:
        limiting = "STORAGE_IOPS"

    # 7. Coverage and Freshness
    coverage = round(min(1.0, sample_count / max(sample_count, min_samples)), 4)
    freshness: float | None = None
    if observation_end:
        try:
            end_clean = (
                observation_end[:-1] + "+00:00"
                if observation_end.endswith("Z")
                else observation_end
            )
            end_dt = datetime.fromisoformat(end_clean)
            if end_dt.tzinfo is None:
                end_dt = end_dt.replace(tzinfo=UTC)
            freshness = round(max(0.0, (datetime.now(UTC) - end_dt).total_seconds()), 1)
        except Exception:
            freshness = None

    return UtilizationProfile(
        resource_id=resource_id,
        observation_start=observation_start,
        observation_end=observation_end,
        sample_count=sample_count,
        p50_cpu=p50_cpu,
        p95_cpu=p95_cpu,
        p99_cpu=p99_cpu,
        peak_cpu=peak_cpu,
        mean_cpu=mean_cpu,
        min_cpu=min_cpu,
        p50_memory=p50_mem,
        p95_memory=p95_mem,
        p99_memory=p99_mem,
        peak_memory=peak_mem,
        mean_memory=mean_mem,
        min_memory=min_mem,
        p99_iops=p99_iops,
        peak_iops=peak_iops,
        p99_network_bytes=p99_net,
        burstiness_beta=beta,
        is_bursty=is_bursty,
        is_downsize_protected=is_protected,
        utilization_state=state,
        limiting_dimension=limiting,
        calculation_method="LINEAR_INTERPOLATION",
        data_coverage_ratio=coverage,
        freshness_seconds=freshness,
        peak_periods=peak_periods,
        warnings=warnings,
    )
