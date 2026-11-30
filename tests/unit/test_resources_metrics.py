"""Unit Tests for Resource Metrics Collection, Sanitization, Rollup & Retention."""

from __future__ import annotations

import datetime

import pytest

from veltrix_daemon.resources.metrics import (
    InvalidMetricNameError,
    InvalidMetricValueError,
    compute_15m_rollups,
    normalize_metric_sample,
    order_metric_stream,
    sanitize_metric_name,
)
from veltrix_daemon.resources.models import MetricSample


def test_sanitize_metric_name_valid() -> None:
    """Verify various valid Prometheus metric names."""
    valid_cases = [
        "node_cpu_utilization_ratio",
        "container_memory_rss_bytes",
        "sysdig:network:bytes_sent",
        ":custom_prefix:metric_1",
        "UPPERCASE_METRIC_NAME",
    ]
    for case in valid_cases:
        assert sanitize_metric_name(case) == case


def test_sanitize_metric_name_invalid_characters() -> None:
    """Verify rejection of illegal or dangerous characters."""
    invalid_cases = [
        "metric;drop table",
        "metric<tag>",
        "metric'quote",
        'metric"doublequote',
        "metric-with-hyphens",
        "metric with spaces",
        "metric\\backslash",
        "metric`backtick`",
    ]
    for case in invalid_cases:
        with pytest.raises(InvalidMetricNameError):
            sanitize_metric_name(case)


def test_sanitize_metric_name_empty_or_too_long() -> None:
    """Verify bounds validation on empty or overly long metric names."""
    with pytest.raises(InvalidMetricNameError):
        sanitize_metric_name("")

    with pytest.raises(InvalidMetricNameError):
        sanitize_metric_name("a" * 201)


def test_order_metric_stream_empty() -> None:
    """Verify ordering empty stream returns empty list."""
    assert order_metric_stream([]) == []


def test_order_metric_stream_chronological() -> None:
    """Verify multi-sample chronological sorting."""
    t0 = "2026-11-09T10:00:00Z"
    t1 = "2026-11-09T10:01:00Z"
    t2 = "2026-11-09T10:02:00Z"

    samples = [
        MetricSample(
            organization_id="o1",
            resource_id="r1",
            metric_name="m1",
            timestamp=t2,
            value=3.0,
            unit="",
        ),
        MetricSample(
            organization_id="o1",
            resource_id="r1",
            metric_name="m1",
            timestamp=t0,
            value=1.0,
            unit="",
        ),
        MetricSample(
            organization_id="o1",
            resource_id="r1",
            metric_name="m1",
            timestamp=t1,
            value=2.0,
            unit="",
        ),
    ]

    ordered = order_metric_stream(samples)
    assert [s.value for s in ordered] == [1.0, 2.0, 3.0]


def test_compute_15m_rollups_empty() -> None:
    """Verify rollups on empty sample list returns empty list."""
    assert compute_15m_rollups([]) == []


def test_compute_15m_rollups_math_accuracy() -> None:
    """Verify mathematical statistics accuracy across 15-minute rollups."""
    base = datetime.datetime(2026, 11, 9, 8, 0, 0, tzinfo=datetime.UTC)
    samples = [
        MetricSample(
            organization_id="org-math",
            resource_id="res-math",
            metric_name="cpu_pct",
            timestamp=(base + datetime.timedelta(minutes=m)).isoformat(),
            value=v,
            unit="pct",
        )
        for m, v in [(1, 10.0), (5, 20.0), (10, 30.0)]
    ]

    rollups = compute_15m_rollups(samples)
    assert len(rollups) == 1
    r = rollups[0]
    assert r.sample_count == 3
    assert r.min_value == 10.0
    assert r.max_value == 30.0
    assert r.avg_value == 20.0
    assert r.sum_value == 60.0


def test_normalize_metric_sample_percentage_conversion() -> None:
    """Verify percentages (0-100%) normalize to ratios [0.0, 1.0] while preserving source units."""
    sample = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="cpu_utilization",
        timestamp="2026-11-09T10:00:00Z",
        value=75.5,
        unit="%",
    )
    norm = normalize_metric_sample(sample)
    assert norm.value == 0.755
    assert norm.unit == "ratio"
    assert norm.source_value == 75.5
    assert norm.source_unit == "%"


def test_normalize_metric_sample_ratio_valid() -> None:
    """Verify ratio within [0.0, 1.0] is preserved."""
    sample = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="memory_used_ratio",
        timestamp="2026-11-09T10:00:00Z",
        value=0.42,
        unit="ratio",
    )
    norm = normalize_metric_sample(sample)
    assert norm.value == 0.42
    assert norm.unit == "ratio"


def test_normalize_metric_sample_nan_and_inf_rejected() -> None:
    """Verify NaN and Inf values are rejected with InvalidMetricValueError."""
    nan_sample = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="cpu_util",
        timestamp="2026-11-09T10:00:00Z",
        value=float("nan"),
        unit="ratio",
    )
    with pytest.raises(InvalidMetricValueError, match="cannot be NaN"):
        normalize_metric_sample(nan_sample)

    inf_sample = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="cpu_util",
        timestamp="2026-11-09T10:00:00Z",
        value=float("inf"),
        unit="ratio",
    )
    with pytest.raises(InvalidMetricValueError, match="cannot be NaN or infinite"):
        normalize_metric_sample(inf_sample)


def test_normalize_metric_sample_out_of_bounds_percentage() -> None:
    """Verify negative percentage or > 100% is rejected."""
    neg_sample = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="cpu_util",
        timestamp="2026-11-09T10:00:00Z",
        value=-5.0,
        unit="%",
    )
    with pytest.raises(InvalidMetricValueError, match="out of physical range"):
        normalize_metric_sample(neg_sample)

    high_sample = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="cpu_util",
        timestamp="2026-11-09T10:00:00Z",
        value=105.0,
        unit="%",
    )
    with pytest.raises(InvalidMetricValueError, match="out of physical range"):
        normalize_metric_sample(high_sample)


def test_normalize_metric_sample_negative_bytes_rejected() -> None:
    """Verify negative bytes or IOPS are rejected."""
    neg_bytes = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="disk_read_bytes",
        timestamp="2026-11-09T10:00:00Z",
        value=-1024.0,
        unit="bytes",
    )
    with pytest.raises(InvalidMetricValueError, match="cannot be negative"):
        normalize_metric_sample(neg_bytes)


def test_normalize_metric_sample_invalid_timestamp_rejected() -> None:
    """Verify unparseable timestamp raises InvalidMetricValueError."""
    bad_ts = MetricSample(
        organization_id="org_norm",
        resource_id="res_01",
        metric_name="cpu_util",
        timestamp="not-a-timestamp",
        value=0.5,
        unit="ratio",
    )
    with pytest.raises(InvalidMetricValueError, match="Invalid timestamp format"):
        normalize_metric_sample(bad_ts)
