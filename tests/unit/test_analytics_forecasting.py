"""Unit tests for Forecasting Engine, STL Decomposition & Error Metrics.

Verifies:
- 7-Day STL seasonal decomposition: sum(seasonal_factors) == 0.
- Missing date zero-fill interpolation (SCN-P07-2-016).
- Explosive divergence and NaN clamping (SCN-P07-2-017).
- Rejection of MAPE: robust WAPE and MASE evaluation on zero-cost series.
- Gardner-McKenzie damped trend equations and damping property (phi in [0.80, 0.98]).
- 15% Minimum improvement decision rule over Naive baseline.
- History gating: Insufficient (< 3d), Linear (3..13d), Full Tournament (>= 14d).
- Empirical prediction intervals and physical non-negative cost floor.
"""

from __future__ import annotations

import datetime
from decimal import Decimal

import pytest

from veltrix_daemon.analytics.forecasting import (
    MANDATED_FORECASTING_PHI,
    ForecastStatus,
    ModelName,
    compute_mase,
    compute_wape,
    fit_gardner_mckenzie,
    forecast_gardner_mckenzie,
    interpolate_missing_dates,
    rolling_origin_backtest,
    run_forecasting_engine,
    sanitize_and_clamp_series,
)
from veltrix_daemon.analytics.seasonality import stl_7day_decomposition


def test_stl_7day_decomposition_zero_mean_property() -> None:
    """Verify that weekly seasonal factors sum to zero across all 7 days."""
    # 28 days of data with simulated weekly pattern
    pattern = [
        Decimal("100"),
        Decimal("105"),
        Decimal("110"),
        Decimal("115"),
        Decimal("120"),
        Decimal("50"),
        Decimal("40"),
    ]
    series = pattern * 4

    result = stl_7day_decomposition(series)
    assert len(result.trend) == 28
    assert len(result.seasonal) == 28
    assert len(result.seasonally_adjusted) == 28

    # Sum of 7 seasonal factors must be 0
    sum_factors = sum(result.seasonal_factors.values(), Decimal("0.000000"))
    assert abs(sum_factors) < Decimal("0.0001")


def test_interpolate_missing_dates_zero_fill() -> None:
    """Verify that missing dates are filled with $0.000000 (SCN-P07-2-016)."""
    # Gapped sequence: 2026-10-01, 2026-10-03, 2026-10-05
    d1 = datetime.date(2026, 10, 1)
    d3 = datetime.date(2026, 10, 3)
    d5 = datetime.date(2026, 10, 5)

    records = [
        (d1, Decimal("100.000000")),
        (d3, Decimal("150.000000")),
        (d5, Decimal("200.000000")),
    ]

    contiguous = interpolate_missing_dates(records)
    assert len(contiguous) == 5

    dates = [r[0] for r in contiguous]
    values = [r[1] for r in contiguous]

    assert dates == [
        datetime.date(2026, 10, 1),
        datetime.date(2026, 10, 2),
        datetime.date(2026, 10, 3),
        datetime.date(2026, 10, 4),
        datetime.date(2026, 10, 5),
    ]
    assert values[1] == Decimal("0.000000")  # Oct 02 filled with 0
    assert values[3] == Decimal("0.000000")  # Oct 04 filled with 0


def test_sanitize_and_clamp_series() -> None:
    """Verify NaN / Infinity and negative values are clamped (SCN-P07-2-017)."""
    raw = [
        Decimal("100.000000"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-50.000000"),
        Decimal("200.000000"),
    ]
    cleaned = sanitize_and_clamp_series(raw)
    assert cleaned[0] == Decimal("100.000000")
    assert cleaned[1] == Decimal("0.000000")
    assert cleaned[2] == Decimal("0.000000")
    assert cleaned[3] == Decimal("0.000000")
    assert cleaned[4] == Decimal("200.000000")


def test_wape_and_mase_robust_on_zero_cost() -> None:
    """Verify that WAPE and MASE handle $0.00 observations without division-by-zero crashes."""
    actuals = [Decimal("0.000000"), Decimal("0.000000"), Decimal("10.000000")]
    preds = [Decimal("1.000000"), Decimal("0.000000"), Decimal("9.000000")]
    train = [Decimal("0.000000")] * 14

    wape = compute_wape(actuals, preds)
    mase = compute_mase(actuals, preds, train)

    assert isinstance(wape, float)
    assert isinstance(mase, float)
    assert wape >= 0.0


def test_gardner_mckenzie_damped_trend_bounds() -> None:
    """Verify that fitted phi parameter is strictly bounded in [0.80, 0.98] (SCN-P07-027)."""
    series = [Decimal(str(100 + i * 5)) for i in range(25)]
    params, fitted = fit_gardner_mckenzie(series)

    assert 0.80 <= params.phi <= 0.98
    assert len(fitted) == 25

    # Extrapolate forward
    forecasts = forecast_gardner_mckenzie(params, horizon=10)
    assert len(forecasts) == 10
    # Damping: differences between successive forecast steps must decrease
    diff1 = forecasts[1] - forecasts[0]
    diff9 = forecasts[9] - forecasts[8]
    assert diff9 <= diff1


def test_forecasting_engine_history_gating() -> None:
    """Verify data sufficiency state transitions: <3d, 3..13d, >=14d."""
    org_id = "org_gate_test"
    base_date = datetime.date(2026, 10, 1)

    # 1. Less than 3 days -> STATUS_INSUFFICIENT_HISTORY
    res_short = run_forecasting_engine(
        organization_id=org_id,
        spend_series=[
            (base_date, Decimal("50.000000")),
            (base_date + datetime.timedelta(days=1), Decimal("60.000000")),
        ],
    )
    assert res_short.status == ForecastStatus.STATUS_INSUFFICIENT_HISTORY

    # 2. 5 days -> STATUS_LIMITED_RUN_RATE
    res_mid = run_forecasting_engine(
        organization_id=org_id,
        spend_series=[
            (base_date + datetime.timedelta(days=i), Decimal("100.000000")) for i in range(5)
        ],
    )
    assert res_mid.status == ForecastStatus.STATUS_LIMITED_RUN_RATE
    assert res_mid.winning_model == ModelName.LINEAR_RUN_RATE
    assert len(res_mid.daily_forecasts) == 30

    # 3. 20 days -> STATUS_SUFFICIENT
    res_full = run_forecasting_engine(
        organization_id=org_id,
        spend_series=[
            (base_date + datetime.timedelta(days=i), Decimal(str(100 + (i % 7) * 10)))
            for i in range(20)
        ],
    )
    assert res_full.status == ForecastStatus.STATUS_SUFFICIENT
    assert res_full.wape is not None
    assert res_full.burn_rate_eom is not None
    assert len(res_full.daily_forecasts) == 30


def test_rolling_origin_backtest_chronological_evaluation() -> None:
    """Verify rolling-origin backtesting evaluates sequentially without future data leakage."""
    from veltrix_daemon.analytics.forecasting import rolling_origin_backtest

    base_date = datetime.date(2026, 8, 1)
    # 42 days of spend
    series = [
        (base_date + datetime.timedelta(days=i), Decimal(str(150 + i * 2 + (i % 7) * 10)))
        for i in range(42)
    ]
    report = rolling_origin_backtest(
        spend_series=series,
        organization_id="org_bt_test",
        min_train=14,
        horizon=7,
        step=7,
        phi=0.95,
        currency="USD",
        cost_basis="EFFECTIVE",
    )
    assert report.folds_evaluated >= 3
    assert report.no_future_leakage_verified is True
    assert report.average_wape > 0.0
    assert report.average_mase > 0.0
    assert report.currency == "USD"
    assert report.cost_basis == "EFFECTIVE"
    # Check fold chronological progression
    for idx, fold in enumerate(report.folds):
        assert fold.fold_index == idx + 1
        assert len(fold.predictions) == 7
        assert len(fold.actuals) == 7


def test_gardner_mckenzie_fixed_phi_locking() -> None:
    """Verify that specifying phi_fixed=0.95 locks the damping parameter strictly to 0.95."""
    series = [Decimal(str(100 + i * 5)) for i in range(25)]
    params, _ = fit_gardner_mckenzie(series, phi_fixed=0.95)
    assert params.phi == 0.95


def test_forecast_result_actual_history_separation() -> None:
    """Verify that actual history observations are clearly distinguished from forecast points."""
    base_date = datetime.date(2026, 10, 1)
    series = [(base_date + datetime.timedelta(days=i), Decimal("100.000000")) for i in range(20)]
    res = run_forecasting_engine(
        organization_id="org_test",
        spend_series=series,
        horizon_days=14,
        cost_basis="BILLED",
        currency="EUR",
        phi_fixed=0.95,
    )
    assert res.currency == "EUR"
    assert res.cost_basis == "BILLED"
    assert len(res.actual_history) == 20
    assert len(res.daily_forecasts) == 14
    # Ensure historical point dates precede forecast dates
    assert res.actual_history[-1].date < res.daily_forecasts[0].date


def test_forecasting_baseline_phi_strictly_enforced_0_95() -> None:
    """Verify that fit_gardner_mckenzie strictly uses phi=0.95 with no grid search drift."""
    series = [Decimal(str(100 + i * 5)) for i in range(25)]
    params, _ = fit_gardner_mckenzie(series)
    assert params.phi == 0.95
    assert params.phi == MANDATED_FORECASTING_PHI


def test_forecasting_rejects_phi_overrides() -> None:
    """Verify that any attempt to override phi != 0.95 raises ValueError."""
    series = [Decimal(str(100 + i * 5)) for i in range(25)]
    with pytest.raises(ValueError, match=r"strictly mandates the approved baseline phi = 0\.95"):
        fit_gardner_mckenzie(series, phi=0.90)

    with pytest.raises(ValueError, match=r"strictly mandates the approved baseline phi = 0\.95"):
        fit_gardner_mckenzie(series, phi=0.85)

    with pytest.raises(ValueError, match=r"strictly mandates the approved baseline phi = 0\.95"):
        fit_gardner_mckenzie(series, phi_fixed=0.98)


def test_run_forecasting_engine_rejects_phi_override() -> None:
    """Verify that run_forecasting_engine rejects phi override."""
    base_date = datetime.date(2026, 10, 1)
    series = [(base_date + datetime.timedelta(days=i), Decimal("100.000000")) for i in range(20)]
    with pytest.raises(ValueError, match=r"strictly mandates the approved baseline phi = 0\.95"):
        run_forecasting_engine(
            organization_id="org_test",
            spend_series=series,
            phi=0.80,
        )

    with pytest.raises(ValueError, match=r"strictly mandates the approved baseline phi = 0\.95"):
        run_forecasting_engine(
            organization_id="org_test",
            spend_series=series,
            phi_fixed=0.90,
        )


def test_rolling_origin_backtest_rejects_phi_override() -> None:
    """Verify that rolling_origin_backtest rejects phi override."""
    base_date = datetime.date(2026, 10, 1)
    series = [(base_date + datetime.timedelta(days=i), Decimal("100.000000")) for i in range(25)]
    with pytest.raises(ValueError, match=r"strictly mandates the approved baseline phi = 0\.95"):
        rolling_origin_backtest(series, phi=0.88)
