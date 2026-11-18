"""Canonical FOCUS 1.2 Analytical SQL Views for DuckDB.

Implements WP-05.3:
- Dynamic view creation over tenant Parquet partitions.
- DailySpendView (daily cost rollup by charge date).
- ResourceSpendView (granular cost rollup by ResourceId and Service).
- ServiceCostBreakdownView (service category and service cost distribution).
- Empty-state tolerance with full FOCUS 1.2 schema compliance.
- Pseudo-dimension catchment ensuring zero dropped costs.
"""

from __future__ import annotations

import logging
from pathlib import Path

import duckdb

logger = logging.getLogger("veltrix_daemon.analytics.views")

# Canonical schema structure for empty-state fallback
EMPTY_SCHEMA_DDL = """
CREATE OR REPLACE TABLE v_billing_charges (
    BilledCost DECIMAL(18, 6),
    BillingAccountId VARCHAR,
    BillingAccountName VARCHAR,
    BillingCurrency VARCHAR,
    BillingPeriodStart TIMESTAMP WITH TIME ZONE,
    BillingPeriodEnd TIMESTAMP WITH TIME ZONE,
    ChargeCategory VARCHAR,
    ChargeClass VARCHAR,
    ChargeDescription VARCHAR,
    ChargeFrequency VARCHAR,
    ChargePeriodStart TIMESTAMP WITH TIME ZONE,
    ChargePeriodEnd TIMESTAMP WITH TIME ZONE,
    CommitmentDiscountId VARCHAR,
    CommitmentDiscountName VARCHAR,
    ContractedCost DECIMAL(18, 6),
    ContractedUnitPrice DECIMAL(24, 12),
    EffectiveCost DECIMAL(18, 6),
    InvoiceIssuerName VARCHAR,
    ListCost DECIMAL(18, 6),
    ListUnitPrice DECIMAL(24, 12),
    PricingCategory VARCHAR,
    PricingQuantity DECIMAL(24, 8),
    PricingUnit VARCHAR,
    ProviderName VARCHAR,
    PublisherName VARCHAR,
    RegionId VARCHAR,
    RegionName VARCHAR,
    ResourceId VARCHAR,
    ResourceName VARCHAR,
    ResourceType VARCHAR,
    ServiceCategory VARCHAR,
    ServiceName VARCHAR,
    SkuId VARCHAR,
    SubAccountId VARCHAR,
    SubAccountName VARCHAR,
    Tags MAP(VARCHAR, VARCHAR),
    UsageQuantity DECIMAL(24, 8),
    UsageUnit VARCHAR,
    x_DiscountId VARCHAR,
    x_DiscountQuantity DECIMAL(24, 8),
    x_OfferId VARCHAR,
    x_BillingUnitId VARCHAR,
    ProviderExtensions VARCHAR,
    IngestionId VARCHAR,
    RowChecksum VARCHAR,
    RowId VARCHAR
);
"""


def register_analytical_views(
    conn: duckdb.DuckDBPyConnection,
    parquet_paths: list[Path] | list[str],
) -> None:
    """Register or replace canonical analytical views over published Parquet partitions."""
    clean_paths = [Path(p).as_posix() for p in parquet_paths if Path(p).exists()]

    if not clean_paths:
        logger.debug("No active Parquet files found. Registering empty schema fallback table.")
        conn.execute(EMPTY_SCHEMA_DDL)
    else:
        path_list_str = ", ".join(f"'{p}'" for p in clean_paths)
        # Register base view over read_parquet
        conn.execute(
            f"""
            CREATE OR REPLACE VIEW v_billing_charges AS
            SELECT * FROM read_parquet([{path_list_str}]);
            """
        )

    # View 01: DailySpendView
    conn.execute(
        """
        CREATE OR REPLACE VIEW DailySpendView AS
        SELECT
            CAST(DATE_TRUNC('day', ChargePeriodStart) AS DATE) AS charge_date,
            COALESCE(BillingAccountId, 'default') AS BillingAccountId,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            CAST(SUM(ListCost) AS DECIMAL(18, 6)) AS total_list_cost,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3;
        """
    )

    # View 02: ResourceSpendView
    conn.execute(
        """
        CREATE OR REPLACE VIEW ResourceSpendView AS
        SELECT
            COALESCE(ResourceId, '(No Resource ID)') AS ResourceId,
            COALESCE(ServiceName, '(Unknown Service)') AS ServiceName,
            COALESCE(RegionId, '(Global)') AS RegionId,
            COALESCE(ChargeCategory, 'Usage') AS ChargeCategory,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            CAST(SUM(UsageQuantity) AS DECIMAL(24, 8)) AS total_usage_quantity,
            COALESCE(UsageUnit, 'Units') AS UsageUnit
        FROM v_billing_charges
        GROUP BY 1, 2, 3, 4, 5, 9;
        """
    )

    # View 03: ServiceCostBreakdownView
    conn.execute(
        """
        CREATE OR REPLACE VIEW ServiceCostBreakdownView AS
        SELECT
            COALESCE(ServiceName, '(Unknown Service)') AS ServiceName,
            COALESCE(ServiceCategory, 'Other') AS ServiceCategory,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            COUNT(DISTINCT ResourceId) AS unique_resources,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3;
        """
    )
    logger.debug("Successfully registered canonical analytical views in DuckDB session.")
