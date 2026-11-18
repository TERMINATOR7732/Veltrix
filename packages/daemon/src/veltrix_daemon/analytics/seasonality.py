"""STL 7-Day Seasonal Decomposition Filter.

Implements Milestone MS-06 WP-06.3 and SCN-P07-028:
- Isolates weekly cloud spend seasonality (s=7 days) to reflect enterprise
  weekday/weekend usage patterns.
- Additive decomposition: Y_t = T_t + S_t + R_t.
- Computes trend component T_t via 7-day centered moving average.
- Computes seasonal component S_t via day-of-week grouping with zero-mean normalization.
- Generates seasonally adjusted series y_t = Y_t - S_t for input into damped-trend smoothing.
- Recomposes forecasts: Y_hat_{t+h} = y_hat_{t+h} + S_{t + (h mod 7)}.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal

logger = logging.getLogger("veltrix_daemon.analytics.seasonality")


@dataclass(frozen=True)
class STLDecompositionResult:
    """Result of STL 7-day seasonal decomposition."""

    trend: list[Decimal]
    seasonal: list[Decimal]
    residual: list[Decimal]
    seasonally_adjusted: list[Decimal]
    seasonal_factors: dict[int, Decimal]  # day_of_week (0..6) -> seasonal offset


def stl_7day_decomposition(
    series: list[Decimal],
    day_indices: list[int] | None = None,
) -> STLDecompositionResult:
    """Decompose daily series into Trend, 7-Day Seasonal, and Residual components.

    Args:
        series: Ordered list of daily financial spend values.
        day_indices: Optional list of day-of-week integers (0=Mon, ..., 6=Sun) for each day.
                     If omitted, assumes sequential indexing from 0 mod 7.

    Returns:
        STLDecompositionResult containing trend, seasonal, residual, and adjusted vectors.
    """
    n = len(series)
    if n == 0:
        return STLDecompositionResult(
            trend=[],
            seasonal=[],
            residual=[],
            seasonally_adjusted=[],
            seasonal_factors={},
        )

    # If series is very short (< 7 days), cannot decompose seasonality; return identity
    if n < 7:
        zero = Decimal("0.000000")
        return STLDecompositionResult(
            trend=list(series),
            seasonal=[zero] * n,
            residual=[zero] * n,
            seasonally_adjusted=list(series),
            seasonal_factors=dict.fromkeys(range(7), zero),
        )

    # Assign day-of-week indices (0..6)
    days = (
        day_indices
        if (day_indices is not None and len(day_indices) == n)
        else [i % 7 for i in range(n)]
    )

    # 1. Trend estimation: 7-day centered moving average
    # Window = 7 (odd number: 3 before, current, 3 after)
    trend: list[Decimal] = []
    half_w = 3

    for i in range(n):
        start = max(0, i - half_w)
        end = min(n, i + half_w + 1)
        window = series[start:end]
        avg = sum(window) / Decimal(len(window))
        trend.append(avg.quantize(Decimal("0.000001")))

    # 2. Detrended series: D_t = Y_t - T_t
    detrended: list[Decimal] = [series[i] - trend[i] for i in range(n)]

    # 3. Calculate seasonal factors per day of week (0..6)
    dow_buckets: dict[int, list[Decimal]] = {d: [] for d in range(7)}
    for i in range(n):
        d = days[i]
        dow_buckets[d].append(detrended[i])

    # Compute mean seasonal factor per day of week
    raw_factors: dict[int, Decimal] = {}
    for d in range(7):
        vals = dow_buckets[d]
        if vals:
            raw_factors[d] = sum(vals) / Decimal(len(vals))
        else:
            raw_factors[d] = Decimal("0.000000")

    # 4. Zero-mean normalization: sum(S_d) == 0 across all 7 days
    mean_factor = sum(raw_factors.values()) / Decimal("7")
    seasonal_factors: dict[int, Decimal] = {
        d: (raw_factors[d] - mean_factor).quantize(Decimal("0.000001")) for d in range(7)
    }

    # 5. Build seasonal component vector and seasonally adjusted series
    seasonal: list[Decimal] = []
    seasonally_adjusted: list[Decimal] = []
    residual: list[Decimal] = []

    for i in range(n):
        d = days[i]
        s_val = seasonal_factors[d]
        seasonal.append(s_val)

        adj = (series[i] - s_val).quantize(Decimal("0.000001"))
        seasonally_adjusted.append(adj)

        res = (series[i] - trend[i] - s_val).quantize(Decimal("0.000001"))
        residual.append(res)

    return STLDecompositionResult(
        trend=trend,
        seasonal=seasonal,
        residual=residual,
        seasonally_adjusted=seasonally_adjusted,
        seasonal_factors=seasonal_factors,
    )
