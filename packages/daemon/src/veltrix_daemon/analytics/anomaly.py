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


class DetectionMethod(enum.StrEnum):
    """Supported spend anomaly detection methodologies."""

    MODIFIED_Z_SCORE = "MODIFIED_Z_SCORE"
    CUSUM = "CUSUM"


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
    currency: str = "USD"
    cost_basis: str = "EFFECTIVE"
    detection_method: DetectionMethod = DetectionMethod.MODIFIED_Z_SCORE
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
        currency: str = "USD",
        cost_basis: str = "EFFECTIVE",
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
                    currency=currency,
                    cost_basis=cost_basis,
                    detection_method=DetectionMethod.CUSUM,
                    direction=AnomalyDirection.SPIKE,
                    deviation_score=round(score, 3),
                    threshold=float(h),
                    severity=severity,
                    status=AnomalyStatus.NEW,
                    evidence={
                        "method": "CUSUM",
                        "step_index": i,
                        "residual": str(e_t),
                        "cusum_positive": str(s_pos),
                        "cusum_negative": str(s_neg),
                        "sigma": str(sigma),
                        "k_allowance": str(k),
                        "h_threshold": str(h),
                        "currency": currency,
                        "cost_basis": cost_basis,
                        "explanation": (
                            f"Cumulative positive spend drift ({s_pos:.4f}) exceeded "
                            f"decision boundary h={h:.4f} (deviation score={score:.2f})."
                        ),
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
                    currency=currency,
                    cost_basis=cost_basis,
                    detection_method=DetectionMethod.CUSUM,
                    direction=AnomalyDirection.DROP,
                    deviation_score=round(score, 3),
                    threshold=float(h),
                    severity=severity,
                    status=AnomalyStatus.NEW,
                    evidence={
                        "method": "CUSUM",
                        "step_index": i,
                        "residual": str(e_t),
                        "cusum_positive": str(s_pos),
                        "cusum_negative": str(s_neg),
                        "sigma": str(sigma),
                        "k_allowance": str(k),
                        "h_threshold": str(h),
                        "currency": currency,
                        "cost_basis": cost_basis,
                        "explanation": (
                            f"Cumulative negative spend drop ({s_neg:.4f}) exceeded "
                            f"decision boundary h={h:.4f} (deviation score={score:.2f})."
                        ),
                    },
                )
                anomalies.append(anom)
                s_neg = Decimal("0")

        return anomalies


class ModifiedZScoreDetector:
    """Deterministic spend anomaly detector using Boris Iglewicz & David Hoaglin Modified Z-Score.

    Formula:
        M_i = 0.6745 * (x_i - median(x)) / MAD
    where:
        MAD = median(|x_i - median(x)|)

    Guarantees:
    1. Robust against extreme spend outliers contaminating scale estimation.
    2. Strict distinction between statistical severity and financial materiality.
    3. Handles flat baselines and zero MAD without divide-by-zero crashes.
    4. Gated on minimum history requirement (N >= 7) to avoid false certainty on sparse history.
    5. Reproducible evidence payload detailing inputs, thresholds, and provenance.
    """

    def __init__(
        self,
        threshold: float = 3.5,
        min_history: int = 7,
    ) -> None:
        self.threshold = threshold
        self.min_history = min_history

    def detect_anomalies(
        self,
        organization_id: str,
        dates: list[str],
        actuals: list[Decimal],
        dimension_name: str = "Overall",
        dimension_value: str = "TotalSpend",
        currency: str = "USD",
        cost_basis: str = "EFFECTIVE",
    ) -> list[CostAnomaly]:
        """Execute Modified Z-Score anomaly test over daily spend series."""
        n = len(actuals)
        if n != len(dates) or n < self.min_history:
            return []

        # 1. Evaluate median baseline
        sorted_vals = sorted(actuals)
        med = (
            sorted_vals[n // 2]
            if n % 2 != 0
            else (sorted_vals[n // 2 - 1] + sorted_vals[n // 2]) / Decimal("2")
        )

        # 2. Evaluate MAD
        devs = sorted([abs(x - med) for x in actuals])
        mad = devs[n // 2] if n % 2 != 0 else (devs[n // 2 - 1] + devs[n // 2]) / Decimal("2")

        # 3. Determine robust scale factor
        if mad > Decimal("0"):
            scale = mad
        else:
            # Iglewicz & Hoaglin (1993): If MAD is 0, use mean absolute deviation about median
            mean_abs_dev_med = sum(devs) / Decimal(n)
            if mean_abs_dev_med > Decimal("0"):
                scale = mean_abs_dev_med.quantize(Decimal("0.000001"))
            else:
                # Entire series is flat (100% identical values); zero variance implies no anomalies
                return []

        consistency_constant = Decimal("0.6745")
        anomalies: list[CostAnomaly] = []

        for i in range(n):
            x_i = actuals[i]
            date_str = dates[i]
            cost_delta = x_i - med

            # Modified Z-Score: M_i = 0.6745 * (x_i - med) / scale
            raw_score = (consistency_constant * cost_delta) / scale
            abs_score = float(abs(raw_score))

            if abs_score >= self.threshold:
                direction = (
                    AnomalyDirection.SPIKE if cost_delta > Decimal("0") else AnomalyDirection.DROP
                )
                severity = classify_anomaly_severity(cost_delta, abs_score)

                anom = CostAnomaly(
                    organization_id=organization_id,
                    detected_at=date_str,
                    anomaly_date=date_str,
                    dimension_name=dimension_name,
                    dimension_value=dimension_value,
                    actual_cost=str(x_i),
                    expected_cost=str(med),
                    cost_delta=str(cost_delta),
                    currency=currency,
                    cost_basis=cost_basis,
                    detection_method=DetectionMethod.MODIFIED_Z_SCORE,
                    direction=direction,
                    deviation_score=round(abs_score, 3),
                    threshold=float(self.threshold),
                    severity=severity,
                    status=AnomalyStatus.NEW,
                    evidence={
                        "method": "MODIFIED_Z_SCORE",
                        "step_index": i,
                        "observed_value": str(x_i),
                        "baseline_median": str(med),
                        "mad": str(mad),
                        "scale_used": str(scale),
                        "modified_z_score": str(round(float(raw_score), 4)),
                        "threshold": self.threshold,
                        "cost_delta": str(cost_delta),
                        "currency": currency,
                        "cost_basis": cost_basis,
                        "explanation": (
                            f"Observed spend {x_i:.6f} {currency} on {date_str} deviated by "
                            f"{cost_delta:+.6f} from baseline median {med:.6f} (Modified Z-score: "
                            f"{abs_score:.2f}, threshold: {self.threshold:.2f}, "
                            f"severity: {severity.value})."
                        ),
                    },
                )
                anomalies.append(anom)

        return anomalies
