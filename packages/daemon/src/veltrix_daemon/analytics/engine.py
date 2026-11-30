"""Vectorized Cost Explorer Query Engine over DuckDB Lakehouse Partitions.

Implements WP-05.1, WP-05.4, SCN-P07-023, SCN-P07-024, SCN-P07-026, SCN-P07-2-015:
- Hive partition path resolution and pruning based on time boundaries.
- Columnar filter pushdown, projection optimization, and schema evolution.
- Safe parameter binding protecting against SQL injection.
- Pseudo-dimension catchment (COALESCE for NULL dimensions).
- Top-line aggregate reconciliation ensuring mathematical conservation.
- Currency-aware multi-dimensional aggregation preserving native currency boundaries.
- Path traversal defense verifying partition containment within tenant boundaries.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from veltrix_daemon.analytics.connection import (
    DuckDBConnectionManager,
    DuckDBTenantManager,
)
from veltrix_daemon.analytics.models import (
    CostExplorerQueryRequest,
    CostExplorerQueryResponse,
    FilterOperator,
    Granularity,
    TimeBasis,
)
from veltrix_daemon.analytics.views import register_analytical_views

logger = logging.getLogger("veltrix_daemon.analytics.engine")

_VALID_TAG_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Allowlisted dimensions for safe query construction
ALLOWED_DIMENSIONS = {
    "BillingAccountId",
    "BillingAccountName",
    "BillingCurrency",
    "BillingPeriodStart",
    "BillingPeriodEnd",
    "ChargeCategory",
    "ChargeClass",
    "ChargeDescription",
    "ChargeFrequency",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "InvoiceIssuerName",
    "PricingCategory",
    "PricingUnit",
    "ProviderName",
    "PublisherName",
    "RegionId",
    "RegionName",
    "ResourceId",
    "ResourceName",
    "ResourceType",
    "ServiceCategory",
    "ServiceName",
    "SkuId",
    "SubAccountId",
    "SubAccountName",
    "UsageUnit",
    "x_DiscountId",
    "x_OfferId",
    "x_BillingUnitId",
    "x_Project",
    "x_Environment",
    "x_Team",
}

# Allowlisted metric columns
ALLOWED_METRICS = {
    "EffectiveCost": "DECIMAL(18, 6)",
    "BilledCost": "DECIMAL(18, 6)",
    "ListCost": "DECIMAL(18, 6)",
    "ContractedCost": "DECIMAL(18, 6)",
    "PricingQuantity": "DECIMAL(24, 8)",
    "UsageQuantity": "DECIMAL(24, 8)",
}


class QueryValidationError(Exception):
    """Raised when query parameters, dimensions, or filters fail validation."""


class CostExplorerEngine:
    """Executes multi-dimensional, partition-pruned analytical queries."""

    def __init__(
        self,
        connection_manager: DuckDBTenantManager | DuckDBConnectionManager,
        db_manager: Any | None = None,
    ) -> None:
        self.conn_mgr = connection_manager
        self.db = db_manager

    def resolve_pruned_partitions(
        self,
        organization_id: str,
        start_date: str,
        end_date: str,
    ) -> list[Path]:
        """Resolve active Parquet partition paths, pruning outside date bounds.

        Satisfies WP-05.1, SCN-P07-023, and SCN-P07-2-015 with path-traversal defenses.
        """
        # Validate tenant isolation boundary
        if ".." in organization_id or "/" in organization_id or "\\" in organization_id:
            raise QueryValidationError(f"Invalid organization ID: '{organization_id}'")

        tenant_base = (self.conn_mgr.data_root / "organizations" / organization_id).resolve()

        # Determine year-month span
        try:
            start_dt = datetime.fromisoformat(start_date)
            end_dt = datetime.fromisoformat(end_date)
        except ValueError as exc:
            raise QueryValidationError(f"Invalid date format: {exc}") from exc

        start_period = f"{start_dt.year:04d}-{start_dt.month:02d}"
        end_period = f"{end_dt.year:04d}-{end_dt.month:02d}"

        raw_paths: list[Path] = []

        # If SQLite control plane is available, query parquet_manifest for active partitions
        if self.db is not None and hasattr(self.db, "execute_query"):
            try:
                rows = self.db.execute_query(
                    """
                    SELECT file_path FROM parquet_manifest
                    WHERE organization_id = ?
                      AND status = 'ACTIVE'
                      AND partition_date >= ?
                      AND partition_date <= ?;
                    """,
                    (organization_id, start_period, end_period),
                )
                for r in rows:
                    p = Path(r["file_path"])
                    full_p = p if p.is_absolute() else self.conn_mgr.data_root / p
                    if full_p.exists() and full_p.stat().st_size > 0:
                        raw_paths.append(full_p)
            except Exception as exc:
                logger.debug("Failed manifest lookup via SQLite, using filesystem: %s", exc)

        # Fallback: Filesystem directory crawler
        if not raw_paths:
            base_dir = (
                self.conn_mgr.data_root / "organizations" / organization_id / "parquet" / "billing"
            )
            if base_dir.exists():
                for year_dir in base_dir.glob("year=*"):
                    if not year_dir.is_dir():
                        continue
                    try:
                        y_val = int(year_dir.name.split("=")[1])
                    except ValueError:
                        continue

                    for month_dir in year_dir.glob("month=*"):
                        if not month_dir.is_dir():
                            continue
                        try:
                            m_val = int(month_dir.name.split("=")[1])
                        except ValueError:
                            continue

                        period_key = f"{y_val:04d}-{m_val:02d}"
                        if start_period <= period_key <= end_period:
                            for parquet_file in month_dir.glob("*.parquet"):
                                if parquet_file.is_file() and parquet_file.stat().st_size > 0:
                                    raw_paths.append(parquet_file)

        # Verify strict tenant containment and absence of symlinks for all resolved paths
        sanitized_paths: list[Path] = []
        for p in raw_paths:
            resolved_p = p.resolve()
            if not resolved_p.is_relative_to(tenant_base):
                raise QueryValidationError(
                    f"Cross-tenant isolation violation: partition '{p}' is outside tenant boundary."
                )
            if p.is_symlink():
                raise QueryValidationError(
                    f"Symlink security violation: partition '{p}' is a symlink."
                )
            sanitized_paths.append(resolved_p)

        return sorted(sanitized_paths)

    @staticmethod
    def _validate_tag_key(raw_dim: str) -> str:
        """Strictly validate tag keys to prevent DuckDB SQL injection via Tags.* expressions."""
        tag_key = raw_dim[5:].strip()
        if not _VALID_TAG_KEY_RE.fullmatch(tag_key):
            raise QueryValidationError(f"Invalid tag key in dimension or filter: {raw_dim}")
        return tag_key

    def execute_query(
        self,
        organization_id: str,
        request: CostExplorerQueryRequest,
    ) -> CostExplorerQueryResponse:
        """Execute validated analytical query over pruned partitions with currency awareness."""
        t_start = time.perf_counter()

        # 1. Resolve and prune partitions
        partition_paths = self.resolve_pruned_partitions(
            organization_id=organization_id,
            start_date=request.start_date,
            end_date=request.end_date,
        )

        # 2. Validate dimensions and metrics
        sanitized_dims: list[tuple[str, str]] = []  # (sql_expr, alias)
        for dim in request.dimensions:
            if dim.startswith("Tags."):
                tag_key = self._validate_tag_key(dim)
                alias = f"tag_{tag_key.replace('-', '_')}"
                sanitized_dims.append((f"COALESCE(Tags['{tag_key}'], '(Untagged)')", alias))
            elif dim in ALLOWED_DIMENSIONS:
                sanitized_dims.append((f"COALESCE({dim}, '(Unspecified)')", dim))
            else:
                raise QueryValidationError(f"Unauthorized or unknown dimension: {dim}")

        sanitized_metrics: list[str] = []
        for metric in request.metrics:
            if metric in ALLOWED_METRICS:
                sanitized_metrics.append(metric)
            else:
                raise QueryValidationError(f"Unauthorized or unknown metric: {metric}")

        if not sanitized_metrics:
            sanitized_metrics = ["EffectiveCost", "BilledCost"]

        # 3. Determine time axis expression
        time_col = (
            "ChargePeriodStart"
            if request.time_basis == TimeBasis.CHARGE_PERIOD
            else "BillingPeriodStart"
        )

        select_time_clause = ""
        if request.granularity == Granularity.DAILY:
            select_time_clause = f"CAST(DATE_TRUNC('day', {time_col}) AS DATE) AS date"
        elif request.granularity == Granularity.WEEKLY:
            select_time_clause = f"CAST(DATE_TRUNC('week', {time_col}) AS DATE) AS date"
        elif request.granularity == Granularity.MONTHLY:
            select_time_clause = f"CAST(DATE_TRUNC('month', {time_col}) AS DATE) AS date"

        # 4. Construct Filter Predicates
        where_clauses: list[str] = []
        params: list[Any] = []

        # Time range filter (enforce [start, end] inclusive/exclusive)
        where_clauses.append(f"{time_col} >= ?::TIMESTAMPTZ")
        params.append(f"{request.start_date}T00:00:00Z")
        where_clauses.append(f"{time_col} <= ?::TIMESTAMPTZ")
        params.append(f"{request.end_date}T23:59:59Z")

        for f in request.filters:
            dim_name = f.dimension
            if dim_name.startswith("Tags."):
                tag_key = self._validate_tag_key(dim_name)
                col_expr = f"Tags['{tag_key}']"
            elif dim_name in ALLOWED_DIMENSIONS:
                col_expr = dim_name
            else:
                raise QueryValidationError(f"Invalid filter dimension: {dim_name}")

            if f.operator == FilterOperator.EQUALS:
                where_clauses.append(f"{col_expr} = ?")
                params.append(str(f.value))
            elif f.operator == FilterOperator.NOT_EQUALS:
                where_clauses.append(f"({col_expr} IS NULL OR {col_expr} != ?)")
                params.append(str(f.value))
            elif f.operator == FilterOperator.CONTAINS:
                where_clauses.append(f"{col_expr} ILIKE ?")
                params.append(f"%{f.value}%")
            elif f.operator == FilterOperator.GREATER_THAN:
                where_clauses.append(f"{col_expr} > ?")
                params.append(str(f.value))
            elif f.operator == FilterOperator.LESS_THAN:
                where_clauses.append(f"{col_expr} < ?")
                params.append(str(f.value))
            elif f.operator == FilterOperator.IN and isinstance(f.value, list) and f.value:
                placeholders = ", ".join(["?"] * len(f.value))
                where_clauses.append(f"{col_expr} IN ({placeholders})")
                params.extend([str(v) for v in f.value])

        where_sql = " AND ".join(where_clauses)

        # 5. Build full SQL statement
        select_parts: list[str] = []
        group_parts: list[str] = []

        if select_time_clause:
            select_parts.append(select_time_clause)
            group_parts.append("1")

        for expr, alias in sanitized_dims:
            select_parts.append(f"{expr} AS {alias}")
            group_parts.append(str(len(select_parts)))

        for m in sanitized_metrics:
            target_type = ALLOWED_METRICS[m]
            select_parts.append(f"CAST(SUM({m}) AS {target_type}) AS {m}")

        group_by_sql = f"GROUP BY {', '.join(group_parts)}" if group_parts else ""

        # Sort clause
        sort_by = request.sort_by or (
            sanitized_metrics[0] if sanitized_metrics else "EffectiveCost"
        )
        dim_aliases = [a for _, a in sanitized_dims]
        if sort_by not in ALLOWED_METRICS and sort_by not in dim_aliases and sort_by != "date":
            sort_by = sanitized_metrics[0]
        sort_order = "DESC" if request.sort_order.upper() == "DESC" else "ASC"
        order_sql = f"ORDER BY {sort_by} {sort_order}"

        query_sql = f"""
        SELECT {", ".join(select_parts)}
        FROM v_billing_charges
        WHERE {where_sql}
        {group_by_sql}
        {order_sql}
        LIMIT {request.limit};
        """

        # Top-line total query grouped by BillingCurrency to prevent cross-currency aggregation
        total_selects = [
            f"CAST(SUM({m}) AS {ALLOWED_METRICS[m]}) AS {m}" for m in sanitized_metrics
        ]
        total_sql = f"""
        SELECT
            COALESCE(BillingCurrency, 'USD') AS BillingCurrency,
            {", ".join(total_selects)},
            COUNT(*) AS total_rows
        FROM v_billing_charges
        WHERE {where_sql}
        GROUP BY 1;
        """

        # 6. Execute via DuckDB Connection Manager
        with self.conn_mgr.read_connection(organization_id) as conn:
            # Check analytical view cache validity
            if not self.conn_mgr.is_cache_valid(organization_id, partition_paths):
                with self.conn_mgr.get_tenant_lock(organization_id):
                    register_analytical_views(conn, partition_paths)
                    self.conn_mgr.update_cache_state(organization_id, partition_paths)

            # Execute top-line total
            total_cur = conn.cursor()
            try:
                total_cur.execute(total_sql, params)
                total_rows = total_cur.fetchall()
            finally:
                total_cur.close()

            # Process currency-aware totals
            totals_by_currency: dict[str, dict[str, str]] = {}
            total_scanned = 0
            primary_totals: dict[str, str] = dict.fromkeys(sanitized_metrics, "0.000000")
            primary_currency = "USD"

            if total_rows:
                for t_row in total_rows:
                    curr = str(t_row[0])
                    curr_totals: dict[str, str] = {}
                    for idx, m in enumerate(sanitized_metrics):
                        val = t_row[idx + 1]
                        curr_totals[m] = f"{Decimal(str(val if val is not None else 0)):.6f}"
                    totals_by_currency[curr] = curr_totals
                    total_scanned += int(t_row[len(sanitized_metrics) + 1] or 0)

                # Set primary totals
                primary_currency = total_rows[0][0]
                primary_totals = totals_by_currency[primary_currency]

            # If multi-currency, report MULTI
            currency_code = primary_currency if len(totals_by_currency) <= 1 else "MULTI"

            # Execute multi-dimensional breakdown query
            cur = conn.cursor()
            try:
                cur.execute(query_sql, params)
                rows = cur.fetchall()
                col_names = [desc[0] for desc in cur.description] if cur.description else []
            finally:
                cur.close()

        # 7. Format result rows
        result_data: list[dict[str, Any]] = []
        breakdown_effective_sum = Decimal("0.000000")

        for r in rows:
            row_dict: dict[str, Any] = {}
            for col_idx, col_name in enumerate(col_names):
                val = r[col_idx]
                if isinstance(val, Decimal):
                    row_dict[col_name] = f"{val:.6f}"
                elif isinstance(val, datetime):
                    row_dict[col_name] = val.strftime("%Y-%m-%d")
                elif val is None:
                    row_dict[col_name] = "0.000000" if col_name in ALLOWED_METRICS else "(None)"
                else:
                    row_dict[col_name] = str(val)

            if "EffectiveCost" in row_dict:
                breakdown_effective_sum += Decimal(row_dict["EffectiveCost"])

            result_data.append(row_dict)

        t_end = time.perf_counter()
        execution_time_ms = round((t_end - t_start) * 1000.0, 2)

        # 8. Check mathematical conservation (for single-currency or within limit)
        is_conserved = True
        if (
            len(totals_by_currency) <= 1
            and "EffectiveCost" in primary_totals
            and len(result_data) < request.limit
        ):
            top_eff = Decimal(primary_totals["EffectiveCost"])
            if abs(top_eff - breakdown_effective_sum) > Decimal("0.000010"):
                is_conserved = False
                logger.warning(
                    "Reconciliation variance detected: top_line=%s, breakdown_sum=%s",
                    top_eff,
                    breakdown_effective_sum,
                )

        return CostExplorerQueryResponse(
            execution_time_ms=execution_time_ms,
            rows_scanned=total_scanned,
            currency=currency_code,
            total=primary_totals,
            totals_by_currency=totals_by_currency if len(totals_by_currency) > 1 else None,
            data=result_data,
            reconciliation_conserved=is_conserved,
        )
