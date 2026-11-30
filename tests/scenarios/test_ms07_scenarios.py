"""Official Scenario Acceptance Tests for Milestone MS-07.

Traceability Matrix:
- SCN-P07-032: Prometheus Metric Collector 15-Minute Rollup
- SCN-P07-033: 90-Day Metric Retention Purge Execution
- SCN-P07-034: 95th and 99th Percentile Utilization Profile Computation
- SCN-P07-035: Bursty Workload Power-Law Detection Filter
- SCN-P07-036: Memory Saturation Headroom Alert Trigger
- SCN-P07-2-018: Metric MetricName Special Character Sanitization
- SCN-P07-2-019: Clock Skew Out-of-Order Metric Event Ordering
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from veltrix_daemon.resources.metrics import (
    InvalidMetricNameError,
    compute_15m_rollups,
    order_metric_stream,
    purge_stale_metrics,
    sanitize_metric_name,
)
from veltrix_daemon.resources.models import (
    MetricSample,
    TelemetryProvenance,
    UtilizationState,
)
from veltrix_daemon.resources.profiler import (
    calculate_percentile,
    evaluate_burstiness,
    profile_utilization,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


def test_scn_p07_032_prometheus_15min_rollup() -> None:
    """SCN-P07-032: Prometheus Metric Collector 15-Minute Rollup.

    Verifies:
    1. Ingestion of raw high-frequency Prometheus samples across multiple 15-minute buckets.
    2. Correct bucket-boundary calculation (epoch floored to 900 seconds).
    3. Computation of min, max, avg, count, and sum per bucket.
    """
    org_id = "org_metric_test"
    res_id = "res_inst_01"
    base_time = datetime.datetime(2026, 11, 1, 10, 0, 0, tzinfo=datetime.UTC)

    # 10 samples within bucket 1 (10:00 - 10:15)
    samples: list[MetricSample] = []
    for i in range(10):
        t = base_time + datetime.timedelta(minutes=i)
        samples.append(
            MetricSample(
                organization_id=org_id,
                resource_id=res_id,
                metric_name="cpu_utilization_ratio",
                timestamp=t.isoformat(),
                value=0.10 + (i * 0.05),  # 0.10 to 0.55
                unit="ratio",
                provenance=TelemetryProvenance.PROVIDER_NATIVE,
            )
        )

    # 5 samples within bucket 2 (10:15 - 10:30)
    for i in range(5):
        t = base_time + datetime.timedelta(minutes=15 + i)
        samples.append(
            MetricSample(
                organization_id=org_id,
                resource_id=res_id,
                metric_name="cpu_utilization_ratio",
                timestamp=t.isoformat(),
                value=0.60 + (i * 0.02),
                unit="ratio",
                provenance=TelemetryProvenance.PROVIDER_NATIVE,
            )
        )

    rollups = compute_15m_rollups(samples)
    assert len(rollups) == 2, f"Expected 2 rollup buckets, got {len(rollups)}"

    # Bucket 1 assertions
    b1 = rollups[0]
    assert b1.sample_count == 10
    assert abs(b1.min_value - 0.10) < 1e-5
    assert abs(b1.max_value - 0.55) < 1e-5
    assert abs(b1.avg_value - 0.325) < 1e-4

    # Bucket 2 assertions
    b2 = rollups[1]
    assert b2.sample_count == 5
    assert abs(b2.min_value - 0.60) < 1e-5
    assert abs(b2.max_value - 0.68) < 1e-5


def test_scn_p07_033_90day_retention_purge(tmp_path: Path) -> None:
    """SCN-P07-033: 90-Day Metric Retention Purge Execution.

    Verifies:
    1. Raw samples and 15m rollups older than 90 days are purged cleanly.
    2. Fresh data (< 90 days) is preserved intact.
    """
    db_file = tmp_path / "retention_test.db"
    db = DatabaseManager(str(db_file))
    run_migrations(db)

    org_id = "org_retention_01"
    res_id = "res_storage_purge_01"

    # Pre-register resource to satisfy foreign key
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);
            """,
            (org_id, "Retention Org", "retention-org"),
        )
        conn.execute(
            """
            INSERT INTO resources (
                id, organization_id, crn, provider_native_id, name,
                resource_type, region, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                res_id,
                org_id,
                "crn:retention:01",
                "native-01",
                "Purge Server",
                "ibm_vpc_instance",
                "us-south",
                "running",
            ),
        )

    now = datetime.datetime(2026, 11, 9, 12, 0, 0, tzinfo=datetime.UTC)
    stale_date = now - datetime.timedelta(days=95)
    fresh_date = now - datetime.timedelta(days=45)

    # Insert 1 stale sample and 1 fresh sample
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO resource_metric_samples (
                id, organization_id, resource_id, metric_name, timestamp, value, unit
            )
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            ("s_stale", org_id, res_id, "cpu_usage", stale_date.isoformat(), 0.5, "ratio"),
        )
        conn.execute(
            """
            INSERT INTO resource_metric_samples (
                id, organization_id, resource_id, metric_name, timestamp, value, unit
            )
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            ("s_fresh", org_id, res_id, "cpu_usage", fresh_date.isoformat(), 0.3, "ratio"),
        )
        conn.execute(
            """
            INSERT INTO resource_metric_rollups_15m (
                id, organization_id, resource_id, metric_name, bucket_start,
                min_value, max_value, avg_value, sample_count, sum_value
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "r_stale",
                org_id,
                res_id,
                "cpu_usage",
                stale_date.isoformat(),
                0.1,
                0.5,
                0.3,
                10,
                3.0,
            ),
        )
        conn.execute(
            """
            INSERT INTO resource_metric_rollups_15m (
                id, organization_id, resource_id, metric_name, bucket_start,
                min_value, max_value, avg_value, sample_count, sum_value
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "r_fresh",
                org_id,
                res_id,
                "cpu_usage",
                fresh_date.isoformat(),
                0.1,
                0.4,
                0.25,
                10,
                2.5,
            ),
        )

    # Execute purge
    purged_count = purge_stale_metrics(db, organization_id=org_id, retention_days=90, now=now)
    assert purged_count == 2, f"Expected 2 stale records purged, got {purged_count}"

    # Verify fresh data remains
    with db.connection() as conn:
        samples = conn.execute(
            "SELECT id FROM resource_metric_samples WHERE organization_id = ?;", (org_id,)
        ).fetchall()
        assert len(samples) == 1
        assert str(samples[0][0]) == "s_fresh"

        rollups = conn.execute(
            "SELECT id FROM resource_metric_rollups_15m WHERE organization_id = ?;", (org_id,)
        ).fetchall()
        assert len(rollups) == 1
        assert str(rollups[0][0]) == "r_fresh"


def test_scn_p07_034_percentile_profile_computation() -> None:
    """SCN-P07-034: 95th and 99th Percentile Utilization Profile Computation.

    Verifies:
    1. Exact non-parametric percentile calculations against test vectors.
    2. Linear interpolation rank matching.
    """
    # Test vector: 100 uniformly spaced samples from 1.0 to 100.0
    uniform_data = [float(x) for x in range(1, 101)]

    p50 = calculate_percentile(uniform_data, 50.0)
    p95 = calculate_percentile(uniform_data, 95.0)
    p99 = calculate_percentile(uniform_data, 99.0)

    # In 1..100, rank = 0.50 * 99 = 49.5 -> val = 50.5
    assert abs(p50 - 50.5) < 1e-4, f"P50={p50} != 50.5"
    assert abs(p95 - 95.05) < 1e-4, f"P95={p95} != 95.05"
    assert abs(p99 - 99.01) < 1e-4, f"P99={p99} != 99.01"


def test_scn_p07_035_bursty_workload_power_law_detection() -> None:
    """SCN-P07-035: Bursty Workload Power-Law Detection Filter.

    Verifies:
    1. Conjunctive burstiness rule: (P50 < 0.20) and (P99 >= 0.50) and (beta >= 4.0).
    2. Fixture 06 Stock Order Matching instance correctly classified as BURSTY_LOW_AVERAGE.
    3. Counter-test: Dormant instance (P50=0.001, P99=0.045, beta=45.0) is NOT protected.
    """
    # 1. Bursty Stock Matching Instance (P50=0.005, P99=0.921, beta=184.2)
    beta1, is_bursty1, is_protected1 = evaluate_burstiness(p50=0.005, p99=0.921, threshold_beta=4.0)
    assert beta1 >= 4.0
    assert is_bursty1 is True
    assert is_protected1 is True, "Bursty workload must receive downsize protection"

    # Profile integration verification
    # Generate 1,000 samples: 980 values near 0.005, 20 values at 0.95
    bursty_stream = [0.005] * 980 + [0.95] * 20
    mem_stream = [0.30] * 1000
    prof = profile_utilization(
        resource_id="res_bursty_01",
        cpu_series=bursty_stream,
        memory_series=mem_stream,
        min_samples=14,
    )
    assert prof.is_bursty is True
    assert prof.is_downsize_protected is True
    assert prof.utilization_state == UtilizationState.BURSTY_LOW_AVERAGE

    # 2. Counter-Test: Dormant Server (P50=0.001, P99=0.045, beta=45.0)
    # Even though beta=45.0 >= 4.0, P99=0.045 < 0.50, so conjunctive rule fails!
    beta2, is_bursty2, is_protected2 = evaluate_burstiness(p50=0.001, p99=0.045, threshold_beta=4.0)
    assert beta2 == 45.0
    assert is_bursty2 is False, "Dormant server must NOT be classified as bursty"
    assert is_protected2 is False, "Dormant server must NOT evade downsizing/decommissioning"


def test_scn_p07_036_memory_saturation_headroom_alert() -> None:
    """SCN-P07-036: Memory Saturation Headroom Alert Trigger.

    Verifies:
    1. Detection of high memory utilization (P99 >= 90%).
    2. Generation of actionable memory saturation alert.
    """
    # Normal CPU, highly saturated memory (92% P99)
    cpu_stream = [0.15] * 100
    saturated_mem = [0.92] * 100

    prof = profile_utilization(
        resource_id="res_mem_sat_01",
        cpu_series=cpu_stream,
        memory_series=saturated_mem,
        min_samples=14,
    )
    assert prof.p99_memory is not None and prof.p99_memory >= 0.90
    assert any("Memory saturation risk detected" in w for w in prof.warnings)


def test_scn_p07_2_018_metric_name_special_character_sanitization() -> None:
    """SCN-P07-2-018: Metric MetricName Special Character Sanitization.

    Verifies:
    1. Valid Prometheus metric names pass cleanly.
    2. Malicious probes containing SQL injections, semicolons, script tags are rejected.
    """
    valid_names = [
        "node_cpu_seconds_total",
        "container_memory_working_set_bytes",
        "sysdig:network:egress_bytes",
        "http_requests_total",
    ]
    for v in valid_names:
        assert sanitize_metric_name(v) == v

    # Malicious injection probes
    malicious_probes = [
        "node_cpu; DROP TABLE resources;",
        "<script>alert(1)</script>",
        "metric_name' OR '1'='1",
        "metric-name-with-dashes",
        "invalid character space",
        "metric\x00nullbyte",
        "",
    ]
    for probe in malicious_probes:
        with pytest.raises(InvalidMetricNameError):
            sanitize_metric_name(probe)


def test_scn_p07_2_019_clock_skew_out_of_order_event_ordering() -> None:
    """SCN-P07-2-019: Clock Skew Out-of-Order Metric Event Ordering.

    Verifies:
    1. Ingestion of jittered, out-of-order metric events.
    2. Automatic chronological sorting based on parsed timestamp.
    """
    base_t = datetime.datetime(2026, 11, 1, 12, 0, 0, tzinfo=datetime.UTC)
    t1 = (base_t + datetime.timedelta(seconds=10)).isoformat()
    t2 = (base_t + datetime.timedelta(seconds=20)).isoformat()
    t3 = (base_t + datetime.timedelta(seconds=30)).isoformat()
    t4 = (base_t + datetime.timedelta(seconds=40)).isoformat()

    # Deliver out-of-order: t3, t1, t4, t2
    events = [
        MetricSample(
            organization_id="org1",
            resource_id="r1",
            metric_name="cpu",
            timestamp=t3,
            value=30.0,
            unit="%",
        ),
        MetricSample(
            organization_id="org1",
            resource_id="r1",
            metric_name="cpu",
            timestamp=t1,
            value=10.0,
            unit="%",
        ),
        MetricSample(
            organization_id="org1",
            resource_id="r1",
            metric_name="cpu",
            timestamp=t4,
            value=40.0,
            unit="%",
        ),
        MetricSample(
            organization_id="org1",
            resource_id="r1",
            metric_name="cpu",
            timestamp=t2,
            value=20.0,
            unit="%",
        ),
    ]

    ordered = order_metric_stream(events)
    assert len(ordered) == 4
    assert [e.timestamp for e in ordered] == [t1, t2, t3, t4]
    assert [e.value for e in ordered] == [10.0, 20.0, 30.0, 40.0]
