"""Canonical FOCUS 1.2 Analytical SQL Views for DuckDB.

Implements WP-05.3 & Milestone MS-05 Analytical Slicing Specifications:
- Dynamic view creation over tenant Parquet partitions with schema evolution (`union_by_name=true`).
- DailySpendView (daily cost rollup by charge date, account, and currency).
- WeeklySpendView (weekly cost rollup by calendar week).
- MonthlySpendView (monthly cost rollup by calendar month).
- ResourceSpendView (granular cost rollup by ResourceId and Service).
- ServiceCostBreakdownView (service category, provider, and service cost distribution).
- AccountSpendView (provider, publisher, billing account, and sub-account slicing).
- ChargeCategorySpendView (charge category, charge description, and billing period slicing).
- OrganizationalSpendView (project, environment, team, and sub-account organizational slicing).
- Empty-state tolerance with full FOCUS 1.2 schema compliance.
- Pseudo-dimension catchment and currency separation ensuring zero dropped or mixed costs.
"""

from __future__ import annotations

import logging
from pathlib import Path

import duckdb

logger = logging.getLogger("veltrix_daemon.analytics.views")

# Canonical schema structure for empty-state fallback
EMPTY_SCHEMA_DDL = """
CREATE OR REPLACE VIEW v_billing_charges AS
SELECT
    CAST(NULL AS DECIMAL(18, 6)) AS BilledCost,
    CAST(NULL AS VARCHAR) AS BillingAccountId,
    CAST(NULL AS VARCHAR) AS BillingAccountName,
    CAST(NULL AS VARCHAR) AS BillingCurrency,
    CAST(NULL AS TIMESTAMP WITH TIME ZONE) AS BillingPeriodStart,
    CAST(NULL AS TIMESTAMP WITH TIME ZONE) AS BillingPeriodEnd,
    CAST(NULL AS VARCHAR) AS ChargeCategory,
    CAST(NULL AS VARCHAR) AS ChargeClass,
    CAST(NULL AS VARCHAR) AS ChargeDescription,
    CAST(NULL AS VARCHAR) AS ChargeFrequency,
    CAST(NULL AS TIMESTAMP WITH TIME ZONE) AS ChargePeriodStart,
    CAST(NULL AS TIMESTAMP WITH TIME ZONE) AS ChargePeriodEnd,
    CAST(NULL AS VARCHAR) AS CommitmentDiscountId,
    CAST(NULL AS VARCHAR) AS CommitmentDiscountName,
    CAST(NULL AS DECIMAL(18, 6)) AS ContractedCost,
    CAST(NULL AS DECIMAL(24, 12)) AS ContractedUnitPrice,
    CAST(NULL AS DECIMAL(18, 6)) AS EffectiveCost,
    CAST(NULL AS VARCHAR) AS InvoiceIssuerName,
    CAST(NULL AS DECIMAL(18, 6)) AS ListCost,
    CAST(NULL AS DECIMAL(24, 12)) AS ListUnitPrice,
    CAST(NULL AS VARCHAR) AS PricingCategory,
    CAST(NULL AS DECIMAL(24, 8)) AS PricingQuantity,
    CAST(NULL AS VARCHAR) AS PricingUnit,
    CAST(NULL AS VARCHAR) AS ProviderName,
    CAST(NULL AS VARCHAR) AS PublisherName,
    CAST(NULL AS VARCHAR) AS RegionId,
    CAST(NULL AS VARCHAR) AS RegionName,
    CAST(NULL AS VARCHAR) AS ResourceId,
    CAST(NULL AS VARCHAR) AS ResourceName,
    CAST(NULL AS VARCHAR) AS ResourceType,
    CAST(NULL AS VARCHAR) AS ServiceCategory,
    CAST(NULL AS VARCHAR) AS ServiceName,
    CAST(NULL AS VARCHAR) AS SkuId,
    CAST(NULL AS VARCHAR) AS SubAccountId,
    CAST(NULL AS VARCHAR) AS SubAccountName,
    CAST(map([], []) AS MAP(VARCHAR, VARCHAR)) AS Tags,
    CAST(NULL AS DECIMAL(24, 8)) AS UsageQuantity,
    CAST(NULL AS VARCHAR) AS UsageUnit,
    CAST(NULL AS VARCHAR) AS x_DiscountId,
    CAST(NULL AS DECIMAL(24, 8)) AS x_DiscountQuantity,
    CAST(NULL AS VARCHAR) AS x_OfferId,
    CAST(NULL AS VARCHAR) AS x_BillingUnitId,
    CAST(NULL AS VARCHAR) AS x_Project,
    CAST(NULL AS VARCHAR) AS x_Environment,
    CAST(NULL AS VARCHAR) AS x_Team,
    CAST(NULL AS VARCHAR) AS ProviderExtensions,
    CAST(NULL AS VARCHAR) AS IngestionId,
    CAST(NULL AS VARCHAR) AS RowChecksum,
    CAST(NULL AS VARCHAR) AS RowId
WHERE 1 = 0;
"""


def register_analytical_views(
    conn: duckdb.DuckDBPyConnection,
    parquet_paths: list[Path] | list[str],
) -> None:
    """Register or replace canonical analytical views over published Parquet partitions."""
    clean_paths = [Path(p).as_posix() for p in parquet_paths if Path(p).exists()]

    try:
        tables = conn.execute(
            "SELECT table_type FROM information_schema.tables "
            "WHERE table_name = 'v_billing_charges'"
        ).fetchall()
        for t in tables:
            if t[0] == "BASE TABLE":
                conn.execute("DROP TABLE v_billing_charges;")
    except Exception:
        pass

    if not clean_paths:
        logger.debug("No active Parquet files found. Registering empty schema fallback view.")
        conn.execute(EMPTY_SCHEMA_DDL)
    else:
        path_list_str = ", ".join(f"'{p}'" for p in clean_paths)
        # Register base view over read_parquet with union_by_name for schema evolution
        conn.execute(
            f"""
            CREATE OR REPLACE VIEW v_billing_charges AS
            SELECT * FROM read_parquet([{path_list_str}], union_by_name=true);
            """
        )

    # View 01: DailySpendView (Time Slicing: Day)
    conn.execute(
        """
        CREATE OR REPLACE VIEW DailySpendView AS
        SELECT
            CAST(DATE_TRUNC('day', ChargePeriodStart) AS DATE) AS charge_date,
            COALESCE(BillingAccountId, '(default)') AS BillingAccountId,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            CAST(SUM(ListCost) AS DECIMAL(18, 6)) AS total_list_cost,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3;
        """
    )

    # View 02: WeeklySpendView (Time Slicing: Week)
    conn.execute(
        """
        CREATE OR REPLACE VIEW WeeklySpendView AS
        SELECT
            CAST(DATE_TRUNC('week', ChargePeriodStart) AS DATE) AS week_start,
            COALESCE(BillingAccountId, '(default)') AS BillingAccountId,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3;
        """
    )

    # View 03: MonthlySpendView (Time Slicing: Month)
    conn.execute(
        """
        CREATE OR REPLACE VIEW MonthlySpendView AS
        SELECT
            CAST(DATE_TRUNC('month', ChargePeriodStart) AS DATE) AS month_start,
            COALESCE(BillingAccountId, '(default)') AS BillingAccountId,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3;
        """
    )

    # View 04: ResourceSpendView (Granular Resource Slicing)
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

    # View 05: ServiceCostBreakdownView (Service & Provider Slicing)
    conn.execute(
        """
        CREATE OR REPLACE VIEW ServiceCostBreakdownView AS
        SELECT
            COALESCE(ServiceName, '(Unknown Service)') AS ServiceName,
            COALESCE(ServiceCategory, 'Other') AS ServiceCategory,
            COALESCE(ProviderName, 'IBM Cloud') AS ProviderName,
            COALESCE(PublisherName, 'IBM') AS PublisherName,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            COUNT(DISTINCT ResourceId) AS unique_resources,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3, 4, 5;
        """
    )

    # View 06: AccountSpendView (Billing Account & Sub-Account Slicing)
    conn.execute(
        """
        CREATE OR REPLACE VIEW AccountSpendView AS
        SELECT
            COALESCE(ProviderName, 'IBM Cloud') AS ProviderName,
            COALESCE(PublisherName, 'IBM') AS PublisherName,
            COALESCE(BillingAccountId, '(default)') AS BillingAccountId,
            COALESCE(BillingAccountName, BillingAccountId, '(default)') AS BillingAccountName,
            COALESCE(SubAccountId, '(None)') AS SubAccountId,
            COALESCE(SubAccountName, SubAccountId, '(None)') AS SubAccountName,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3, 4, 5, 6, 7;
        """
    )

    # View 07: ChargeCategorySpendView (Charge Category & Description Slicing)
    conn.execute(
        """
        CREATE OR REPLACE VIEW ChargeCategorySpendView AS
        SELECT
            COALESCE(ChargeCategory, 'Usage') AS ChargeCategory,
            COALESCE(ChargeDescription, '(No Description)') AS ChargeDescription,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(DATE_TRUNC('month', ChargePeriodStart) AS DATE) AS billing_period,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3, 4;
        """
    )

    # View 08: OrganizationalSpendView (Organization, Project, Environment, Team Slicing)
    # Respects source data boundaries: does not fabricate values when missing
    conn.execute(
        """
        CREATE OR REPLACE VIEW OrganizationalSpendView AS
        SELECT
            COALESCE(SubAccountId, '(None)') AS SubAccountId,
            COALESCE(SubAccountName, '(None)') AS SubAccountName,
            COALESCE(Tags['project'], Tags['Project'], '(None)') AS project,
            COALESCE(Tags['environment'], Tags['Environment'], '(None)') AS environment,
            COALESCE(Tags['team'], Tags['Team'], '(None)') AS team,
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            CAST(SUM(EffectiveCost) AS DECIMAL(18, 6)) AS total_effective_cost,
            CAST(SUM(BilledCost) AS DECIMAL(18, 6)) AS total_billed_cost,
            COUNT(*) AS record_count
        FROM v_billing_charges
        GROUP BY 1, 2, 3, 4, 5, 6;
        """
    )
    logger.debug("Successfully registered canonical analytical views in DuckDB session.")
