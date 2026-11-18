"""Veltrix DuckDB Analytics Engine & Columnar OLAP Layer."""

from veltrix_daemon.analytics.connection import (
    DuckDBConnectionError,
    DuckDBConnectionManager,
)
from veltrix_daemon.analytics.engine import (
    ALLOWED_DIMENSIONS,
    ALLOWED_METRICS,
    CostExplorerEngine,
    QueryValidationError,
)
from veltrix_daemon.analytics.models import (
    CostBasis,
    CostExplorerQueryRequest,
    CostExplorerQueryResponse,
    DailySpendItem,
    FilterOperator,
    Granularity,
    QueryFilter,
    ServiceSpendItem,
    SpendSummaryResponse,
    TimeBasis,
    calculate_percentage_variance,
)
from veltrix_daemon.analytics.service import (
    AnalyticsService,
    enforce_analytics_authorization,
)
from veltrix_daemon.analytics.views import (
    register_analytical_views,
)

__all__ = [
    "ALLOWED_DIMENSIONS",
    "ALLOWED_METRICS",
    "AnalyticsService",
    "CostBasis",
    "CostExplorerEngine",
    "CostExplorerQueryRequest",
    "CostExplorerQueryResponse",
    "DailySpendItem",
    "DuckDBConnectionError",
    "DuckDBConnectionManager",
    "FilterOperator",
    "Granularity",
    "QueryFilter",
    "QueryValidationError",
    "ServiceSpendItem",
    "SpendSummaryResponse",
    "TimeBasis",
    "calculate_percentage_variance",
    "enforce_analytics_authorization",
    "register_analytical_views",
]
