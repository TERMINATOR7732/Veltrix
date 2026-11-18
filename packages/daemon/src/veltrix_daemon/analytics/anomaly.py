"""Two-Sided CUSUM Cost Drift Monitoring and Anomaly Detection Engine.

Implements Milestone MS-06 WP-06.2 and SCN-P07-030:
- Two-sided tabular CUSUM drift detection (k = 0.5 * sigma, h = 4.0 * sigma).
- Rapid detection of sustained step-change cost shifts within <= 3 time steps.
- Distinction between statistical anomaly significance and dollar materiality.
- Severity levels (LOW, MEDIUM, HIGH, CRITICAL).
- Preserves full evidence payload: baseline window, expected vs actual cost deltas.
"""

from __future__ import annotations

import enum
import logging
import math
import uuid
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger("veltrix_daemon.analytics.anomaly")


class AnomalySeverity(enum.StrEnum):
    """Financial materiality and statistical severity rating."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class AnomalyStatus(enum.StrEnum):
    """Investigation and operational lifecycle status of an anomaly."""

    NEW = "NEW"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"
    IGNORED = "IGNORED"


class AnomalyDirection(enum.StrEnum):
    """Direction of cost drift."""

    SPIKE = "SPIKE"  # Positive cost jump
    DROP = "DROP"  # Negative cost plunge


class CostAnomaly(BaseModel):
    """Detected cost anomaly entity with complete financial evidence."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    organization_id: str
    detected_at: str
    anomaly_date: str
    dimension_name: str
    dimension_value: str
    actual_cost: str
    expected_cost: str
    cost_delta: str
    direction: AnomalyDirection
    deviation_score: float
    threshold: float
    severity: AnomalySeverity
    status: AnomalyStatus = AnomalyStatus.NEW
    evidence: dict[str, Any] = Field(default_factory=dict)


def compute_robust_sigma(
    residuals: list[Decimal],
    baseline_window: int | None = None,
    mean_expected: Decimal | None = None,
) -> Decimal:
    """Compute robust scale estimate of in-control baseline residuals.

    Uses baseline window (e.g. initial observations before drift or first half)
    to avoid inflating sigma with the post-drift anomaly itself.
    """
    n = len(residuals)
    if n < 2:
        return Decimal("1.000000")

    # Use baseline window if series is longer than 6 observations
    if baseline_window is not None and 2 <= baseline_window <= n:
        base_resids = residuals[:baseline_window]
    elif n >= 8:
        base_resids = residuals[: max(4, n // 2)]
    else:
        base_resids = residuals

    sorted_res = sorted(base_resids)
    k_len = len(sorted_res)
    med = (
        sorted_res[k_len // 2]
        if k_len % 2 != 0
        else (sorted_res[k_len // 2 - 1] + sorted_res[k_len // 2]) / Decimal("2")
    )

    devs = sorted([abs(r - med) for r in base_resids])
    mad = (
        devs[k_len // 2]
        if k_len % 2 != 0
        else (devs[k_len // 2 - 1] + devs[k_len // 2]) / Decimal("2")
    )

    if mad > Decimal("0"):
        return (mad * Decimal("1.482602")).quantize(Decimal("0.000001"))

    # Fallback to standard deviation of baseline
    mean_val = sum(base_resids) / Decimal(k_len)
    variance = sum((r - mean_val) ** 2 for r in base_resids) / Decimal(max(1, k_len - 1))
    std_dev = Decimal(str(math.sqrt(float(variance)))).quantize(Decimal("0.000001"))

    if std_dev > Decimal("0"):
        return std_dev

    # If baseline is flat (zero variance), use 10% of mean expected cost as noise scale floor
    if mean_expected is not None and mean_expected > Decimal("0"):
        return max(
            (mean_expected * Decimal("0.10")).quantize(Decimal("0.000001")), Decimal("0.000001")
        )

    return Decimal("1.000000")


def classify_anomaly_severity(delta: Decimal, score: float) -> AnomalySeverity:
    """Classify anomaly severity considering both dollar materiality and statistical score.

    Avoids false alarms on statistically unusual but financially insignificant fluctuations.
    """
    abs_delta = abs(delta)

    if abs_delta >= Decimal("500.00") and score >= 6.0:
        return AnomalySeverity.CRITICAL
    if abs_delta >= Decimal("100.00") and score >= 4.0:
        return AnomalySeverity.HIGH
    if abs_delta >= Decimal("25.00") and score >= 4.0:
        return AnomalySeverity.MEDIUM
    return AnomalySeverity.LOW


class CUSUMDetector:
    """Two-sided tabular CUSUM drift detection engine.

    Monitors daily spend residuals: e_t = Y_t - Y_hat_t.
    S_t^+ = max(0, S_{t-1}^+ + e_t - k*sigma)
    S_t^- = max(0, S_{t-1}^- - e_t - k*sigma)
    Threshold: h = 4.0 * sigma
    """

    def __init__(
        self,
        k_factor: float = 0.5,
        h_factor: float = 4.0,
    ) -> None:
        self.k_factor = Decimal(str(k_factor))
        self.h_factor = Decimal(str(h_factor))

    def detect_anomalies(
        self,
        organization_id: str,
        dates: list[str],
        actuals: list[Decimal],
        expecteds: list[Decimal],
        dimension_name: str = "Overall",
        dimension_value: str = "TotalSpend",
    ) -> list[CostAnomaly]:
        """Execute two-sided CUSUM test over the observation sequence.

        Returns detected anomalies when cumulative drift exceeds decision boundary h.
        """
        n = len(actuals)
        if n != len(dates) or n != len(expecteds) or n < 3:
            return []

        residuals = [actuals[i] - expecteds[i] for i in range(n)]
        mean_exp = sum(expecteds) / Decimal(n) if n > 0 else None
        sigma = compute_robust_sigma(residuals, mean_expected=mean_exp)

        k = self.k_factor * sigma
        h = self.h_factor * sigma

        s_pos = Decimal("0")
        s_neg = Decimal("0")
        anomalies: list[CostAnomaly] = []

        for i in range(n):
            e_t = residuals[i]
            date_str = dates[i]
            act = actuals[i]
            exp = expecteds[i]
            delta = e_t

            # Two-sided CUSUM update
            s_pos = max(Decimal("0"), s_pos + e_t - k)
            s_neg = max(Decimal("0"), s_neg - e_t - k)

            # Check positive drift (cost spike)
            if s_pos > h:
                score = float(s_pos / sigma) if sigma > 0 else float(s_pos)
                severity = classify_anomaly_severity(delta, score)
                anom = CostAnomaly(
                    organization_id=organization_id,
                    detected_at=date_str,
                    anomaly_date=date_str,
                    dimension_name=dimension_name,
                    dimension_value=dimension_value,
                    actual_cost=str(act),
                    expected_cost=str(exp),
                    cost_delta=str(delta),
                    direction=AnomalyDirection.SPIKE,
                    deviation_score=round(score, 3),
                    threshold=float(h),
                    severity=severity,
                    status=AnomalyStatus.NEW,
                    evidence={
                        "step_index": i,
                        "residual": str(e_t),
                        "cusum_positive": str(s_pos),
                        "cusum_negative": str(s_neg),
                        "sigma": str(sigma),
                        "k_allowance": str(k),
                        "h_threshold": str(h),
                    },
                )
                anomalies.append(anom)
                # Reset CUSUM statistic after detection to avoid duplicate repeated alerts
                s_pos = Decimal("0")

            # Check negative drift (unexpected drop)
            elif s_neg > h:
                score = float(s_neg / sigma) if sigma > 0 else float(s_neg)
                severity = classify_anomaly_severity(delta, score)
                anom = CostAnomaly(
                    organization_id=organization_id,
                    detected_at=date_str,
                    anomaly_date=date_str,
                    dimension_name=dimension_name,
                    dimension_value=dimension_value,
                    actual_cost=str(act),
                    expected_cost=str(exp),
                    cost_delta=str(delta),
                    direction=AnomalyDirection.DROP,
                    deviation_score=round(score, 3),
                    threshold=float(h),
                    severity=severity,
                    status=AnomalyStatus.NEW,
                    evidence={
                        "step_index": i,
                        "residual": str(e_t),
                        "cusum_positive": str(s_pos),
                        "cusum_negative": str(s_neg),
                        "sigma": str(sigma),
                        "k_allowance": str(k),
                        "h_threshold": str(h),
                    },
                )
                anomalies.append(anom)
                s_neg = Decimal("0")

        return anomalies
