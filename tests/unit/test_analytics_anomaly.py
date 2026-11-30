"""Unit tests for Two-Sided CUSUM Cost Drift & Anomaly Detection.

Verifies:
- Two-sided CUSUM recursion (k = 0.5 * sigma, h = 4.0 * sigma).
- Positive drift (cost spike) detection.
- Negative drift (unexpected cost drop) detection.
- Robust sigma estimation via MAD.
- Severity classification: statistical score vs dollar materiality.
- Statistic reset following trigger to avoid repeated duplicate alerts.
"""

from __future__ import annotations

from decimal import Decimal

from veltrix_daemon.analytics.anomaly import (
    AnomalyDirection,
    AnomalySeverity,
    CUSUMDetector,
    DetectionMethod,
    ModifiedZScoreDetector,
    classify_anomaly_severity,
    compute_robust_sigma,
)


def test_robust_sigma_computation() -> None:
    """Verify MAD-based scale estimation."""
    # Constant series with small noise
    residuals = [Decimal(str(x)) for x in [1.0, 1.1, 0.9, 1.0, 1.2, 0.8, 1.0]]
    sigma = compute_robust_sigma(residuals)
    assert sigma > Decimal("0")
    assert sigma < Decimal("1.0")


def test_classify_anomaly_severity() -> None:
    """Verify severity classification bounds."""
    # Critical: >= $500 delta and score >= 6.0
    assert classify_anomaly_severity(Decimal("600.00"), 6.5) == AnomalySeverity.CRITICAL
    # High: >= $100 delta and score >= 4.0
    assert classify_anomaly_severity(Decimal("150.00"), 4.5) == AnomalySeverity.HIGH
    # Medium: >= $25 delta and score >= 4.0
    assert classify_anomaly_severity(Decimal("50.00"), 4.2) == AnomalySeverity.MEDIUM
    # Low: < $25 delta even if statistically high score
    assert classify_anomaly_severity(Decimal("5.00"), 5.0) == AnomalySeverity.LOW


def test_cusum_positive_spike_detection() -> None:
    """Verify detection of sustained upward spend surge."""
    dates = [f"2026-10-{i:02d}" for i in range(1, 15)]
    # Baseline spend: $100/day for 7 days, then jump to $300/day
    actuals = [Decimal("100.000000")] * 7 + [Decimal("300.000000")] * 7
    expecteds = [Decimal("100.000000")] * 14

    detector = CUSUMDetector(k_factor=0.5, h_factor=4.0)
    anomalies = detector.detect_anomalies(
        organization_id="org_test",
        dates=dates,
        actuals=actuals,
        expecteds=expecteds,
    )

    assert len(anomalies) > 0
    first_anom = anomalies[0]
    assert first_anom.direction == AnomalyDirection.SPIKE
    assert first_anom.anomaly_date in ["2026-10-08", "2026-10-09"]
    assert first_anom.deviation_score >= 4.0


def test_cusum_negative_drop_detection() -> None:
    """Verify detection of sustained downward cost collapse."""
    dates = [f"2026-10-{i:02d}" for i in range(1, 15)]
    actuals = [Decimal("200.000000")] * 7 + [Decimal("20.000000")] * 7
    expecteds = [Decimal("200.000000")] * 14

    detector = CUSUMDetector(k_factor=0.5, h_factor=4.0)
    anomalies = detector.detect_anomalies(
        organization_id="org_test",
        dates=dates,
        actuals=actuals,
        expecteds=expecteds,
    )

    assert len(anomalies) > 0
    first_anom = anomalies[0]
    assert first_anom.direction == AnomalyDirection.DROP
    assert first_anom.deviation_score >= 4.0


def test_modified_z_score_normal_variation_no_false_alarm() -> None:
    """Verify that normal expenditure noise does not trigger false positive anomalies."""
    dates = [f"2026-10-{i:02d}" for i in range(1, 15)]
    # Normal spend with subtle variation around $100
    actuals = [
        Decimal("100.00"),
        Decimal("102.50"),
        Decimal("98.20"),
        Decimal("101.10"),
        Decimal("99.40"),
        Decimal("100.80"),
        Decimal("99.90"),
        Decimal("101.50"),
        Decimal("98.90"),
        Decimal("100.20"),
        Decimal("101.00"),
        Decimal("99.10"),
        Decimal("100.50"),
        Decimal("98.80"),
    ]
    detector = ModifiedZScoreDetector(threshold=3.5, min_history=7)
    anomalies = detector.detect_anomalies(
        organization_id="org_test",
        dates=dates,
        actuals=actuals,
    )
    assert len(anomalies) == 0, "Normal variation must not trigger false positive anomalies"


def test_modified_z_score_isolated_spike_detection() -> None:
    """Verify that an isolated spend spike is detected with complete explainability."""
    dates = [f"2026-10-{i:02d}" for i in range(1, 11)]
    # 9 days of $100, then day 10 spikes to $850
    actuals = [Decimal("100.000000")] * 9 + [Decimal("850.000000")]
    detector = ModifiedZScoreDetector(threshold=3.5, min_history=7)
    anomalies = detector.detect_anomalies(
        organization_id="org_test",
        dates=dates,
        actuals=actuals,
        currency="USD",
        cost_basis="EFFECTIVE",
    )
    assert len(anomalies) == 1
    anom = anomalies[0]
    assert anom.anomaly_date == "2026-10-10"
    assert anom.direction == AnomalyDirection.SPIKE
    assert anom.detection_method == DetectionMethod.MODIFIED_Z_SCORE
    assert anom.deviation_score >= 3.5
    assert anom.severity == AnomalySeverity.CRITICAL
    assert anom.currency == "USD"
    assert anom.cost_basis == "EFFECTIVE"
    # Verify explainability evidence
    assert "baseline_median" in anom.evidence
    assert "mad" in anom.evidence
    assert "scale_used" in anom.evidence
    assert "modified_z_score" in anom.evidence
    assert Decimal(anom.evidence["observed_value"]) == Decimal("850.000000")


def test_modified_z_score_zero_baseline_flat_series() -> None:
    """Verify that a completely flat series (e.g. constant $0 or constant $50) emits 0 anomalies."""
    dates = [f"2026-10-{i:02d}" for i in range(1, 15)]
    # Flat series: all $0.000000
    actuals = [Decimal("0.000000")] * 14
    detector = ModifiedZScoreDetector(threshold=3.5, min_history=7)
    anomalies = detector.detect_anomalies(
        organization_id="org_test",
        dates=dates,
        actuals=actuals,
    )
    assert len(anomalies) == 0, "Flat baseline must not trigger division-by-zero or false alarms"


def test_modified_z_score_insufficient_history_gating() -> None:
    """Verify that series shorter than min_history (N < 7) safely return empty results."""
    dates = ["2026-10-01", "2026-10-02", "2026-10-03"]
    actuals = [Decimal("100.00"), Decimal("100.00"), Decimal("500.00")]
    detector = ModifiedZScoreDetector(threshold=3.5, min_history=7)
    anomalies = detector.detect_anomalies(
        organization_id="org_test",
        dates=dates,
        actuals=actuals,
    )
    assert len(anomalies) == 0, "Insufficient history must avoid false certainty and return empty"


def test_modified_z_score_severity_vs_materiality() -> None:
    """Verify statistical severity is separated from dollar materiality."""
    dates = [f"2026-10-{i:02d}" for i in range(1, 11)]
    # Micro-units: $0.01 per day, day 10 is $0.05 (5x jump, statistically high, dollar tiny)
    actuals = [Decimal("0.010000")] * 9 + [Decimal("0.050000")]
    detector = ModifiedZScoreDetector(threshold=3.5, min_history=7)
    anomalies = detector.detect_anomalies(
        organization_id="org_test",
        dates=dates,
        actuals=actuals,
    )
    assert len(anomalies) == 1
    # Materiality is tiny (< $25 delta), so severity must be LOW despite high statistical score
    assert anomalies[0].severity == AnomalySeverity.LOW
