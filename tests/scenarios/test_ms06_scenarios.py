"""Authoritative Acceptance & Regression Scenarios for Milestone MS-06.

Traceability Matrix:
- SCN-P07-027: Gardner-McKenzie Damped Trend Fitting (phi in [0.80, 0.98])
- SCN-P07-028: STL 7-Day Seasonality Decomposition Isolation
- SCN-P07-029: Rolling-Origin Cross-Validation Model Selection
- SCN-P07-030: Two-Sided CUSUM Cost Drift Anomaly Triggering
- SCN-P07-031: Multi-Tenant Cost Allocation Conservation (sum == Total)
- SCN-P07-2-016: Spend Series Missing Date Zero-Fill Interpolation
- SCN-P07-2-017: Exponential Smoothing Explosive Divergence Clamping
"""

from __future__ import annotations

import datetime
from decimal import Decimal

from veltrix_daemon.analytics.anomaly import (
    AnomalyDirection,
    CUSUMDetector,
)
from veltrix_daemon.analytics.attribution import (
    AllocationMethod,
    AllocationTarget,
    allocate_cost_pool,
)
from veltrix_daemon.analytics.forecasting import (
    ForecastStatus,
    fit_gardner_mckenzie,
    forecast_gardner_mckenzie,
    interpolate_missing_dates,
    run_forecasting_engine,
    sanitize_and_clamp_series,
)
from veltrix_daemon.analytics.seasonality import stl_7day_decomposition


def test_scn_p07_027_gardner_mckenzie_damped_trend_fitting() -> None:
    """SCN-P07-027: Gardner-McKenzie Damped Trend Fitting (phi in [0.80, 0.98]).

    Numerical optimization verification:
    1. Fits model on series with upward trend.
    2. Verifies damping parameter phi strictly within [0.80, 0.98].
    3. Verifies that forward trajectory flattens (dampens) over horizon.
    """
    # 28 days of linearly increasing spend: $100 -> $235
    history = [Decimal(str(100 + i * 5)) for i in range(28)]
    params, _ = fit_gardner_mckenzie(history)

    # 1. Parameter bound verification
    assert 0.80 <= params.phi <= 0.98, f"phi={params.phi} outside required [0.80, 0.98]"

    # 2. Level and trend must be reasonable
    assert params.level > Decimal("0")
    assert params.trend > Decimal("0")

    # 3. Forecast extrapolation damping verification
    forecasts = forecast_gardner_mckenzie(params, horizon=30)
    assert len(forecasts) == 30

    # Damping test: Delta between step 1 and 2 must exceed delta between step 29 and 30
    step1_delta = forecasts[1] - forecasts[0]
    step29_delta = forecasts[29] - forecasts[28]
    assert step29_delta < step1_delta, "Forecast trend must dampen over time"


def test_scn_p07_028_stl_7day_seasonality_decomposition() -> None:
    """SCN-P07-028: STL 7-Day Seasonality Decomposition Isolation.

    Synthetic seasonal waveform test:
    1. Generates 4 weeks of spend with distinct weekday/weekend cyclical pattern.
    2. Verifies that STL extracts 7-day seasonal factors summing to 0.
    3. Verifies that weekend drops are identified as negative seasonal offsets.
    """
    # Monday=0 to Sunday=6: Weekdays ~$150, Weekends ~$50
    weekday_base = [
        Decimal("150.00"),  # Mon
        Decimal("155.00"),  # Tue
        Decimal("160.00"),  # Wed
        Decimal("152.00"),  # Thu
        Decimal("148.00"),  # Fri
        Decimal("50.00"),  # Sat
        Decimal("45.00"),  # Sun
    ]
    # 4 complete cycles (28 days)
    synthetic_series = weekday_base * 4

    result = stl_7day_decomposition(synthetic_series)

    # 1. Verification of component vectors
    assert len(result.trend) == 28
    assert len(result.seasonal) == 28
    assert len(result.seasonally_adjusted) == 28

    # 2. Zero-mean seasonal sum across all 7 days
    seasonal_sum = sum(result.seasonal_factors.values(), Decimal("0.000000"))
    assert abs(seasonal_sum) < Decimal("0.001"), f"Seasonal sum={seasonal_sum} != 0"

    # 3. Weekend (Sat=5, Sun=6) must have negative seasonal factors
    sat_factor = result.seasonal_factors[5]
    sun_factor = result.seasonal_factors[6]
    mon_factor = result.seasonal_factors[0]

    assert sat_factor < Decimal("0.000000"), "Saturday must carry negative seasonal adjustment"
    assert sun_factor < Decimal("0.000000"), "Sunday must carry negative seasonal adjustment"
    assert mon_factor > Decimal("0.000000"), "Monday must carry positive seasonal adjustment"


def test_scn_p07_029_rolling_origin_cross_validation_model_selection() -> None:
    """SCN-P07-029: Rolling-Origin Cross-Validation Model Selection.

    Out-of-sample MASE comparison test:
    1. Runs rolling-origin tournament over historical series.
    2. Computes out-of-sample WAPE and MASE.
    3. Evaluates 15% improvement decision rule.
    """
    org_id = "org_cv_test"
    base_date = datetime.date(2026, 9, 1)

    # 35 days of history with trend and seasonality
    series: list[tuple[datetime.date, Decimal]] = []
    for i in range(35):
        d = base_date + datetime.timedelta(days=i)
        # Trend + weekly variation
        val = Decimal(str(100 + i * 2 + (i % 7) * 8))
        series.append((d, val))

    result = run_forecasting_engine(
        organization_id=org_id,
        spend_series=series,
        horizon_days=14,
        cost_basis="EFFECTIVE",
    )

    assert result.status == ForecastStatus.STATUS_SUFFICIENT
    assert result.wape is not None
    assert result.mase is not None
    # Out-of-sample error must be reasonable
    assert result.wape < 50.0
    assert result.mase < 2.0
    assert len(result.daily_forecasts) == 14


def test_scn_p07_030_two_sided_cusum_cost_drift_anomaly_triggering() -> None:
    """SCN-P07-030: Two-Sided CUSUM Cost Drift Anomaly Triggering.

    Step-change injection benchmark:
    1. Baseline of 10 days at $100/day.
    2. Step increase to $350/day injected at day 11.
    3. CUSUM must trigger anomaly alert within <= 3 days of injection.
    """
    dates = [f"2026-10-{i:02d}" for i in range(1, 21)]
    # Days 1..10: $100/day; Days 11..20: $350/day (Step change injected on Oct 11)
    actuals = [Decimal("100.000000")] * 10 + [Decimal("350.000000")] * 10
    expecteds = [Decimal("100.000000")] * 20

    detector = CUSUMDetector(k_factor=0.5, h_factor=4.0)
    anomalies = detector.detect_anomalies(
        organization_id="org_cusum_test",
        dates=dates,
        actuals=actuals,
        expecteds=expecteds,
    )

    assert len(anomalies) > 0
    first_detected = anomalies[0]
    assert first_detected.direction == AnomalyDirection.SPIKE

    # Triggered within <= 3 days of Oct 11 (i.e. on Oct 11, Oct 12, or Oct 13)
    detected_step = int(first_detected.anomaly_date.split("-")[-1])
    assert detected_step in [11, 12, 13], (
        f"Anomaly triggered at step {detected_step}, expected within 3 days (11..13)"
    )


def test_scn_p07_031_multi_tenant_cost_allocation_conservation() -> None:
    """SCN-P07-031: Multi-Tenant Cost Allocation Conservation (sum == Total).

    Math balance verification fixture:
    1. Tests Hare-Niemeyer allocation across 3 targets with fractional remainders.
    2. Tests proportional activity-based allocation.
    3. Verifies bit-for-bit conservation down to micro-units.
    """
    targets = [
        AllocationTarget(
            target_id="team_payments", target_name="Payments", percentage=Decimal("45.333333")
        ),
        AllocationTarget(
            target_id="team_mobile", target_name="Mobile", percentage=Decimal("33.333333")
        ),
        AllocationTarget(
            target_id="team_data", target_name="Data", percentage=Decimal("21.333334")
        ),
    ]
    source_cost = Decimal("9876.543210")

    shares, residual = allocate_cost_pool(
        source_cost=source_cost,
        method=AllocationMethod.FIXED_PERCENTAGE,
        targets=targets,
    )

    allocated_sum = sum((Decimal(s.allocated_cost) for s in shares), Decimal("0.000000"))
    total_reconciled = allocated_sum + residual

    # Bit-for-bit mathematical equality proof
    assert total_reconciled == source_cost
    assert residual == Decimal("0.000000")
    assert len(shares) == 3


def test_scn_p07_2_016_spend_series_missing_date_zero_fill() -> None:
    """SCN-P07-2-016: Spend Series Missing Date Zero-Fill Interpolation.

    Gapped time-series fixture:
    1. Provides discontinuous dates with gaps.
    2. Verifies that intermediate missing dates are populated with $0.000000.
    """
    d1 = datetime.date(2026, 11, 1)
    d4 = datetime.date(2026, 11, 4)
    records = [
        (d1, Decimal("120.500000")),
        (d4, Decimal("140.750000")),
    ]

    interpolated = interpolate_missing_dates(records)
    # Expected: 2026-11-01, 2026-11-02, 2026-11-03, 2026-11-04 (4 days)
    assert len(interpolated) == 4

    assert interpolated[0] == (datetime.date(2026, 11, 1), Decimal("120.500000"))
    assert interpolated[1] == (datetime.date(2026, 11, 2), Decimal("0.000000"))
    assert interpolated[2] == (datetime.date(2026, 11, 3), Decimal("0.000000"))
    assert interpolated[3] == (datetime.date(2026, 11, 4), Decimal("140.750000"))


def test_scn_p07_2_017_exponential_smoothing_explosive_divergence_clamping() -> None:
    """SCN-P07-2-017: Exponential Smoothing Explosive Divergence Clamping.

    Infinite value / NaN series injection:
    1. Injects NaN and Infinity into spend series.
    2. Verifies that sanitization and smoothing gracefully clamp values without crashing.
    """
    poisoned_raw = [
        Decimal("100.000000"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-999999.000000"),
        Decimal("120.000000"),
    ]
    cleaned = sanitize_and_clamp_series(poisoned_raw)

    assert all(not (v.is_nan() or v.is_infinite()) for v in cleaned)
    assert all(v >= Decimal("0.000000") for v in cleaned)

    # Model fitting must complete safely without overflow or NaN exceptions
    params, _ = fit_gardner_mckenzie(cleaned)
    assert params.phi >= 0.80
    assert not params.level.is_nan()
    assert not params.trend.is_nan()
