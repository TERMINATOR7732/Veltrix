"""Metrics Collector Ingestion, Sanitization, 15m Rollup & Retention Pipeline.

Implements WP-07.1, WP-07.2, SCN-P07-032, SCN-P07-033, SCN-P07-2-018, SCN-P07-2-019:
- MetricName special character sanitization against Prometheus injection probes.
- Clock skew handling and out-of-order metric event sorting.
- 15-minute rollup aggregation pipeline (min, max, avg, count, sum).
- 90-day retention management and automated partition pruning.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

from veltrix_daemon.resources.models import MetricRollup15m, MetricSample
from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.resources.metrics")

# Prometheus Metric Identifier Pattern: must match ^[a-zA-Z_:][a-zA-Z0-9_:]*$
PROMETHEUS_METRIC_PATTERN = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
FORBIDDEN_CHARACTERS = re.compile(r"[;\"\'<>\\`\x00-\x1f\x7f-\xff]")


class InvalidMetricNameError(ValueError):
    """Raised when a metric name contains invalid or malicious characters."""


def sanitize_metric_name(name: str) -> str:
    """Validate and sanitize metric names against Prometheus injection probes (SCN-P07-2-018).

    Guarantees strict conformance to Prometheus/OpenMetrics identifier specifications.
    Rejects SQL/command injection probes containing semicolons, quotes, HTML tags, or null bytes.
    """
    if not name or not isinstance(name, str):
        raise InvalidMetricNameError("Metric name cannot be empty or non-string.")

    clean_name = name.strip()

    if len(clean_name) > 200:
        raise InvalidMetricNameError(
            f"Metric name length exceeds 200 character limit: {len(clean_name)}"
        )

    if FORBIDDEN_CHARACTERS.search(clean_name):
        raise InvalidMetricNameError(
            f"Metric name '{clean_name}' contains illegal or malicious injection characters."
        )

    if not PROMETHEUS_METRIC_PATTERN.match(clean_name):
        raise InvalidMetricNameError(
            f"Metric name '{clean_name}' does not match Prometheus identifier regex "
            "^[a-zA-Z_:][a-zA-Z0-9_:]*$"
        )

    return clean_name


def parse_iso_timestamp(ts_str: str) -> datetime:
    """Parse ISO 8601 string to timezone-aware UTC datetime."""
    # Replace trailing 'Z' if present
    if ts_str.endswith("Z"):
        dt = datetime.fromisoformat(ts_str[:-1] + "+00:00")
    else:
        dt = datetime.fromisoformat(ts_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def order_metric_stream(events: list[MetricSample]) -> list[MetricSample]:
    """Sort and buffer jittered out-of-order events chronologically by timestamp (SCN-P07-2-019).

    Ensures downstream aggregations receive monotonically increasing time-series.
    """
    if not events:
        return []

    return sorted(events, key=lambda s: parse_iso_timestamp(s.timestamp))


def compute_15m_rollups(samples: list[MetricSample]) -> list[MetricRollup15m]:
    """Aggregate raw metric samples into 15-minute rollup buckets (SCN-P07-032).

    Bucket boundaries: 15 minutes (900 seconds).
    Computes min, max, avg, sample_count, and sum for each window.
    """
    if not samples:
        return []

    # Sort samples chronologically first
    ordered = order_metric_stream(samples)

    # Group by (organization_id, resource_id, metric_name, bucket_start)
    buckets: dict[tuple[str, str, str, str], list[float]] = {}

    for sample in ordered:
        dt = parse_iso_timestamp(sample.timestamp)
        epoch = int(dt.timestamp())
        # Floor to 900-second boundary
        bucket_epoch = (epoch // 900) * 900
        bucket_dt = datetime.fromtimestamp(bucket_epoch, tz=UTC)
        bucket_key = (
            sample.organization_id,
            sample.resource_id,
            sample.metric_name,
            bucket_dt.isoformat(),
        )
        buckets.setdefault(bucket_key, []).append(sample.value)

    rollups: list[MetricRollup15m] = []
    for (org_id, res_id, metric_name, bucket_start), values in buckets.items():
        sample_count = len(values)
        min_val = min(values)
        max_val = max(values)
        sum_val = sum(values)
        avg_val = sum_val / sample_count

        rollups.append(
            MetricRollup15m(
                id=f"rollup_{uuid.uuid4().hex[:12]}",
                organization_id=org_id,
                resource_id=res_id,
                metric_name=metric_name,
                bucket_start=bucket_start,
                min_value=round(min_val, 6),
                max_value=round(max_val, 6),
                avg_value=round(avg_val, 6),
                sample_count=sample_count,
                sum_value=round(sum_val, 6),
            )
        )

    # Return sorted by bucket_start
    return sorted(rollups, key=lambda r: (r.resource_id, r.metric_name, r.bucket_start))


def purge_stale_metrics(
    db: DatabaseManager,
    organization_id: str,
    retention_days: int = 90,
    now: datetime | None = None,
) -> int:
    """Purge metric samples and rollups older than retention threshold (SCN-P07-033).

    Guarantees strict 90-day retention compliance and prevents unbounded table growth.
    Returns total deleted records.
    """
    current_time = now if now is not None else datetime.now(UTC)
    cutoff = current_time - timedelta(days=retention_days)
    cutoff_iso = cutoff.isoformat()

    deleted_count = 0
    with db.transaction() as conn:
        # Delete old raw samples
        cursor1 = conn.execute(
            """
            DELETE FROM resource_metric_samples
            WHERE organization_id = ? AND timestamp < ?;
            """,
            (organization_id, cutoff_iso),
        )
        deleted_count += cursor1.rowcount

        # Delete old 15m rollups
        cursor2 = conn.execute(
            """
            DELETE FROM resource_metric_rollups_15m
            WHERE organization_id = ? AND bucket_start < ?;
            """,
            (organization_id, cutoff_iso),
        )
        deleted_count += cursor2.rowcount

    logger.info(
        "Purged %d stale metric records older than %s for org %s",
        deleted_count,
        cutoff_iso,
        organization_id,
    )
    return deleted_count
