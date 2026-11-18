"""Analytics Service Layer enforcing Multi-Tenant Authorization and Business Logic.

Implements WP-05.5:
- Service-layer tenant authorization enforcing Permission.COSTS_READ.
- Multi-dimensional Cost Explorer queries.
- Daily spend and Service cost breakdown aggregations.
- Top-line KPI summary generation with exact decimal arithmetic.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from veltrix_daemon.analytics.anomaly import (
    AnomalyDirection,
    AnomalySeverity,
    AnomalyStatus,
    CostAnomaly,
    CUSUMDetector,
)
from veltrix_daemon.analytics.attribution import (
    AllocationError,
    AllocationMethod,
    AllocationRuleCreateRequest,
    AllocationRuleResponse,
    AllocationRunReport,
    AllocationTarget,
    allocate_cost_pool,
    decimal_to_micros,
)
from veltrix_daemon.analytics.connection import DuckDBConnectionManager
from veltrix_daemon.analytics.engine import CostExplorerEngine
from veltrix_daemon.analytics.forecasting import (
    ForecastResult,
    run_forecasting_engine,
)
from veltrix_daemon.analytics.kpi import (
    FinancialKPISummary,
    UnitCostMetric,
    calculate_period_percentage_change,
    calculate_unit_cost,
)
from veltrix_daemon.analytics.models import (
    CostExplorerQueryRequest,
    CostExplorerQueryResponse,
    DailySpendItem,
    ServiceSpendItem,
    SpendSummaryResponse,
)
from veltrix_daemon.analytics.views import register_analytical_views
from veltrix_daemon.security.models import (
    InternalWorkerContext,
    Permission,
    TenantContext,
)
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError
from veltrix_daemon.security.services import SecretService
from veltrix_daemon.storage.db import DatabaseManager

logger = logging.getLogger("veltrix_daemon.analytics.service")


def enforce_analytics_authorization(
    organization_id: str,
    required_permission: Permission,
    worker_operation: str,
    context: TenantContext | InternalWorkerContext | None,
    secret_service: SecretService | None = None,
) -> None:
    """Enforce strict tenant authorization across human users and internal workers."""
    if context is None:
        raise AuthorizationError(
            f"Tenant authorization failed: No security context for org '{organization_id}'."
        )

    if isinstance(context, TenantContext):
        if context.organization_id != organization_id:
            raise AuthorizationError(
                f"Tenant isolation violation: context organization '{context.organization_id}' "
                f"does not match requested organization '{organization_id}'."
            )
        if required_permission not in context.permissions:
            raise AccessDeniedError(context.role, required_permission)
        return

    if isinstance(context, InternalWorkerContext):
        if context.organization_id != organization_id:
            raise AuthorizationError(
                f"Worker cross-tenant violation: worker org '{context.organization_id}' "
                f"does not match requested org '{organization_id}'."
            )
        if secret_service is not None:
            secret_service.verify_worker_context(
                context=context,
                organization_id=organization_id,
                operation=worker_operation,
            )
        elif worker_operation not in context.allowed_operations:
            raise AuthorizationError(
                f"Worker operation '{worker_operation}' not in permitted capabilities."
            )
        return

    raise AuthorizationError("Unknown security context type.")


class AnalyticsService:
    """Coordinates analytical queries, view management, and tenant boundaries."""

    def __init__(
        self,
        connection_manager: DuckDBConnectionManager,
        db_manager: DatabaseManager | None = None,
        secret_service: SecretService | None = None,
    ) -> None:
        self.conn_mgr = connection_manager
        self.db = db_manager
        self.secret_service = secret_service
        self.engine = CostExplorerEngine(connection_manager, db_manager)
        self._rules: dict[str, list[AllocationRuleResponse]] = {}
        self._runs: dict[str, list[AllocationRunReport]] = {}
        self._anomalies: dict[str, list[CostAnomaly]] = {}
        self._forecasts: dict[str, list[ForecastResult]] = {}

    def query_cost_explorer(
        self,
        organization_id: str,
        request: CostExplorerQueryRequest,
        context: TenantContext | InternalWorkerContext | None,
    ) -> CostExplorerQueryResponse:
        """Execute multi-dimensional slice-and-dice query with tenant authorization."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="analytics:query",
            context=context,
            secret_service=self.secret_service,
        )
        return self.engine.execute_query(organization_id, request)

    def get_daily_spend(
        self,
        organization_id: str,
        start_date: str,
        end_date: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> list[DailySpendItem]:
        """Fetch daily spend time-series over specified UTC calendar range."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="analytics:spend:daily",
            context=context,
            secret_service=self.secret_service,
        )

        partition_paths = self.engine.resolve_pruned_partitions(
            organization_id=organization_id,
            start_date=start_date,
            end_date=end_date,
        )

        sql = """
        SELECT
            CAST(charge_date AS VARCHAR) AS date_str,
            CAST(SUM(total_effective_cost) AS DECIMAL(18, 6)) AS effective_cost,
            CAST(SUM(total_billed_cost) AS DECIMAL(18, 6)) AS billed_cost,
            SUM(record_count) AS record_count
        FROM DailySpendView
        WHERE charge_date >= ?::DATE AND charge_date <= ?::DATE
        GROUP BY 1
        ORDER BY 1 ASC;
        """
        params = [start_date, end_date]

        with self.conn_mgr.read_connection(organization_id) as conn:
            with self.conn_mgr.get_tenant_lock(organization_id):
                register_analytical_views(conn, partition_paths)
            cur = conn.cursor()
            try:
                cur.execute(sql, params)
                rows = cur.fetchall()
            finally:
                cur.close()

        items: list[DailySpendItem] = []
        for r in rows:
            items.append(
                DailySpendItem(
                    date=str(r[0]),
                    effective_cost=f"{Decimal(str(r[1] or 0)):.6f}",
                    billed_cost=f"{Decimal(str(r[2] or 0)):.6f}",
                    record_count=int(r[3] or 0),
                )
            )
        return items

    def get_service_spend(
        self,
        organization_id: str,
        start_date: str,
        end_date: str,
        context: TenantContext | InternalWorkerContext | None,
        limit: int = 50,
    ) -> list[ServiceSpendItem]:
        """Fetch cost breakdown grouped by cloud service."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="analytics:spend:service",
            context=context,
            secret_service=self.secret_service,
        )

        partition_paths = self.engine.resolve_pruned_partitions(
            organization_id=organization_id,
            start_date=start_date,
            end_date=end_date,
        )

        sql = f"""
        SELECT
            ServiceName,
            ServiceCategory,
            CAST(SUM(total_effective_cost) AS DECIMAL(18, 6)) AS effective_cost,
            CAST(SUM(total_billed_cost) AS DECIMAL(18, 6)) AS billed_cost
        FROM ServiceCostBreakdownView
        GROUP BY 1, 2
        ORDER BY effective_cost DESC
        LIMIT {limit};
        """

        with self.conn_mgr.read_connection(organization_id) as conn:
            with self.conn_mgr.get_tenant_lock(organization_id):
                register_analytical_views(conn, partition_paths)
            cur = conn.cursor()
            try:
                cur.execute(sql)
                rows = cur.fetchall()
            finally:
                cur.close()

        total_effective = Decimal("0.000000")
        raw_items: list[dict[str, Any]] = []
        for r in rows:
            eff = Decimal(str(r[2] or 0))
            billed = Decimal(str(r[3] or 0))
            total_effective += eff
            raw_items.append(
                {
                    "service_name": str(r[0]),
                    "service_category": str(r[1]),
                    "effective_cost": eff,
                    "billed_cost": billed,
                }
            )

        items: list[ServiceSpendItem] = []
        for raw in raw_items:
            pct_str: str | None = None
            if total_effective > Decimal("0.000000"):
                ratio = (raw["effective_cost"] / total_effective) * Decimal("100.0")
                pct_str = f"{ratio:.2f}%"

            items.append(
                ServiceSpendItem(
                    service_name=raw["service_name"],
                    service_category=raw["service_category"],
                    effective_cost=f"{raw['effective_cost']:.6f}",
                    billed_cost=f"{raw['billed_cost']:.6f}",
                    percentage=pct_str,
                )
            )
        return items

    def get_spend_summary(
        self,
        organization_id: str,
        start_date: str,
        end_date: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> SpendSummaryResponse:
        """Generate executive spend KPI summary and trend reconciliation."""
        daily_items = self.get_daily_spend(organization_id, start_date, end_date, context)
        service_items = self.get_service_spend(
            organization_id, start_date, end_date, context, limit=10
        )

        total_eff = sum((Decimal(d.effective_cost) for d in daily_items), Decimal("0.000000"))
        total_billed = sum((Decimal(d.billed_cost) for d in daily_items), Decimal("0.000000"))

        return SpendSummaryResponse(
            period_start=start_date,
            period_end=end_date,
            total_effective_cost=f"{total_eff:.6f}",
            total_billed_cost=f"{total_billed:.6f}",
            currency="USD",
            top_services=service_items,
            daily_trend=daily_items,
        )

    # --- MS-06: Financial Intelligence, Attribution & Forecasting Methods ---

    def create_allocation_rule(
        self,
        organization_id: str,
        request: AllocationRuleCreateRequest,
        context: TenantContext | InternalWorkerContext | None,
    ) -> AllocationRuleResponse:
        """Create and persist an organizational cost allocation rule."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="allocations:create_rule",
            context=context,
            secret_service=self.secret_service,
        )
        rule_id = f"rule_{uuid.uuid4().hex[:12]}"
        now_str = datetime.now(UTC).isoformat()

        response = AllocationRuleResponse(
            id=rule_id,
            organization_id=organization_id,
            version_number=1,
            name=request.name,
            rule_type=request.rule_type,
            filter_predicates=request.filter_predicates,
            targets=request.targets,
            effective_start_date=request.effective_start_date,
            effective_end_date=request.effective_end_date,
            created_at=now_str,
            updated_at=now_str,
        )

        if self.db is not None:
            try:
                with self.db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO allocation_rules (
                            id, organization_id, version_number, name, rule_type,
                            filter_predicates, target_distribution_matrix,
                            effective_start_date, effective_end_date
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            rule_id,
                            organization_id,
                            1,
                            request.name,
                            request.rule_type.value,
                            json.dumps(request.filter_predicates, default=str),
                            json.dumps(
                                [t.model_dump(mode="json") for t in request.targets], default=str
                            ),
                            request.effective_start_date,
                            request.effective_end_date,
                        ),
                    )
            except Exception as exc:
                logger.warning("Failed to persist allocation rule to database: %s", exc)

        self._rules.setdefault(organization_id, []).append(response)
        return response

    def list_allocation_rules(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> list[AllocationRuleResponse]:
        """List registered cost allocation rules for an organization."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="allocations:list_rules",
            context=context,
            secret_service=self.secret_service,
        )

        if self.db is not None:
            try:
                with self.db.connection() as conn:
                    cursor = conn.execute(
                        """
                        SELECT id, version_number, name, rule_type, filter_predicates,
                               target_distribution_matrix, effective_start_date,
                               effective_end_date, created_at, updated_at
                        FROM allocation_rules
                        WHERE organization_id = ?
                        ORDER BY created_at DESC;
                        """,
                        (organization_id,),
                    )
                    rows = cursor.fetchall()
                    db_rules: list[AllocationRuleResponse] = []
                    for r in rows:
                        targets_data = json.loads(r[5])
                        targets = [AllocationTarget(**t) for t in targets_data]
                        db_rules.append(
                            AllocationRuleResponse(
                                id=str(r[0]),
                                organization_id=organization_id,
                                version_number=int(r[1]),
                                name=str(r[2]),
                                rule_type=AllocationMethod(str(r[3])),
                                filter_predicates=json.loads(r[4]),
                                targets=targets,
                                effective_start_date=str(r[6]),
                                effective_end_date=str(r[7]) if r[7] else None,
                                created_at=str(r[8]),
                                updated_at=str(r[9]),
                            )
                        )
                    return db_rules
            except Exception as exc:
                logger.warning(
                    "Database query for allocation rules failed, using memory cache: %s", exc
                )

        return self._rules.get(organization_id, [])

    def execute_allocation_run(
        self,
        organization_id: str,
        rule_id: str,
        billing_period: str,
        source_cost_override: str | None = None,
        direct_spend_map: dict[str, str] | None = None,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> AllocationRunReport:
        """Execute deterministic cost allocation with mathematical conservation guarantee."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="allocations:execute",
            context=context,
            secret_service=self.secret_service,
        )

        # 1. Retrieve rule
        rules = self.list_allocation_rules(organization_id, context)
        matching_rule = next((r for r in rules if r.id == rule_id), None)
        if matching_rule is None:
            raise AllocationError(
                f"Allocation rule '{rule_id}' not found for org '{organization_id}'."
            )

        # 2. Determine source cost
        if source_cost_override is not None:
            source_cost = Decimal(source_cost_override)
        else:
            # Query from Parquet lakehouse
            start_date = f"{billing_period}-01"
            end_date = f"{billing_period}-31"
            try:
                daily_items = self.get_daily_spend(organization_id, start_date, end_date, context)
                source_cost = sum(
                    (Decimal(d.effective_cost) for d in daily_items), Decimal("0.000000")
                )
            except Exception:
                source_cost = Decimal("0.000000")

        # 3. Direct spend map parsing
        dec_direct_map: dict[str, Decimal] | None = None
        if direct_spend_map is not None:
            dec_direct_map = {k: Decimal(v) for k, v in direct_spend_map.items()}

        # 4. Allocate pool
        shares, residual = allocate_cost_pool(
            source_cost=source_cost,
            method=matching_rule.rule_type,
            targets=matching_rule.targets,
            direct_spend_map=dec_direct_map,
        )

        # 5. Verify conservation theorem: sum(allocated) + residual == source_cost
        total_allocated = sum((Decimal(s.allocated_cost) for s in shares), Decimal("0.000000"))
        is_conserved = (total_allocated + residual) == source_cost

        source_micros = decimal_to_micros(source_cost)
        allocated_micros = sum(s.allocated_cost_micros for s in shares)
        residual_micros = decimal_to_micros(residual)

        report = AllocationRunReport(
            organization_id=organization_id,
            rule_id=rule_id,
            rule_version=matching_rule.version_number,
            billing_period=billing_period,
            total_source_cost=f"{source_cost:.6f}",
            total_source_cost_micros=source_micros,
            total_allocated_cost=f"{total_allocated:.6f}",
            total_allocated_cost_micros=allocated_micros,
            unallocated_residual=f"{residual:.6f}",
            unallocated_residual_micros=residual_micros,
            is_conserved=is_conserved,
            method_applied=matching_rule.rule_type,
            shares=shares,
        )

        if self.db is not None:
            try:
                with self.db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO allocation_runs (
                            id, organization_id, rule_id, rule_version_number,
                            billing_period, total_source_cost, total_allocated_cost,
                            unallocated_residual, is_conserved, run_status, report_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            report.run_id,
                            organization_id,
                            rule_id,
                            matching_rule.version_number,
                            billing_period,
                            report.total_source_cost,
                            report.total_allocated_cost,
                            report.unallocated_residual,
                            1 if is_conserved else 0,
                            "SUCCESS" if is_conserved else "FAILED",
                            report.model_dump_json(),
                        ),
                    )
            except Exception as exc:
                logger.warning("Failed to persist allocation run to database: %s", exc)

        self._runs.setdefault(organization_id, []).append(report)
        return report

    def list_allocation_runs(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> list[AllocationRunReport]:
        """List historical allocation run reports."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="allocations:list_runs",
            context=context,
            secret_service=self.secret_service,
        )

        if self.db is not None:
            try:
                with self.db.connection() as conn:
                    cursor = conn.execute(
                        """
                        SELECT report_json FROM allocation_runs
                        WHERE organization_id = ?
                        ORDER BY executed_at DESC;
                        """,
                        (organization_id,),
                    )
                    rows = cursor.fetchall()
                    if rows:
                        return [AllocationRunReport(**json.loads(r[0])) for r in rows]
            except Exception as exc:
                logger.warning(
                    "Database query for allocation runs failed, using memory cache: %s", exc
                )

        return self._runs.get(organization_id, [])

    def detect_cost_anomalies(
        self,
        organization_id: str,
        start_date: str,
        end_date: str,
        k_factor: float = 0.5,
        h_factor: float = 4.0,
        dimension_name: str = "Overall",
        dimension_value: str = "TotalSpend",
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[CostAnomaly]:
        """Detect cost drift anomalies using two-sided tabular CUSUM."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="anomalies:detect",
            context=context,
            secret_service=self.secret_service,
        )

        daily_items = self.get_daily_spend(organization_id, start_date, end_date, context)
        if len(daily_items) < 3:
            return []

        dates = [d.date for d in daily_items]
        actuals = [Decimal(d.effective_cost) for d in daily_items]

        # Expected baseline: 7-day centered moving average (or overall average)
        n = len(actuals)
        expecteds: list[Decimal] = []
        for i in range(n):
            w_start = max(0, i - 3)
            w_end = min(n, i + 4)
            w_vals = actuals[w_start:w_end]
            avg = sum(w_vals) / Decimal(len(w_vals))
            expecteds.append(avg.quantize(Decimal("0.000001")))

        detector = CUSUMDetector(k_factor=k_factor, h_factor=h_factor)
        detected = detector.detect_anomalies(
            organization_id=organization_id,
            dates=dates,
            actuals=actuals,
            expecteds=expecteds,
            dimension_name=dimension_name,
            dimension_value=dimension_value,
        )

        if self.db is not None:
            try:
                with self.db.transaction() as conn:
                    for anom in detected:
                        conn.execute(
                            """
                            INSERT INTO cost_anomalies (
                                id, organization_id, detected_at, anomaly_date,
                                dimension_name, dimension_value, actual_cost, expected_cost,
                                cost_delta, deviation_score, threshold, severity, status,
                                evidence_json
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                anom.id,
                                organization_id,
                                anom.detected_at,
                                anom.anomaly_date,
                                anom.dimension_name,
                                anom.dimension_value,
                                anom.actual_cost,
                                anom.expected_cost,
                                anom.cost_delta,
                                anom.deviation_score,
                                anom.threshold,
                                anom.severity.value,
                                anom.status.value,
                                json.dumps(anom.evidence),
                            ),
                        )
            except Exception as exc:
                logger.warning("Failed to persist detected anomalies: %s", exc)

        self._anomalies.setdefault(organization_id, []).extend(detected)
        return detected

    def list_cost_anomalies(
        self,
        organization_id: str,
        status: str | None = None,
        min_score: float | None = None,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> list[CostAnomaly]:
        """Fetch detected statistical cost spikes."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="anomalies:list",
            context=context,
            secret_service=self.secret_service,
        )

        if self.db is not None:
            try:
                with self.db.connection() as conn:
                    query = (
                        "SELECT id, detected_at, anomaly_date, dimension_name, "
                        "dimension_value, actual_cost, expected_cost, cost_delta, "
                        "deviation_score, threshold, severity, status, evidence_json "
                        "FROM cost_anomalies WHERE organization_id = ?"
                    )
                    params: list[Any] = [organization_id]
                    if status:
                        query += " AND status = ?"
                        params.append(status)
                    if min_score is not None:
                        query += " AND deviation_score >= ?"
                        params.append(min_score)
                    query += " ORDER BY anomaly_date DESC;"

                    cursor = conn.execute(query, params)
                    rows = cursor.fetchall()
                    if rows:
                        items: list[CostAnomaly] = []
                        for r in rows:
                            items.append(
                                CostAnomaly(
                                    id=str(r[0]),
                                    organization_id=organization_id,
                                    detected_at=str(r[1]),
                                    anomaly_date=str(r[2]),
                                    dimension_name=str(r[3]),
                                    dimension_value=str(r[4]),
                                    actual_cost=str(r[5]),
                                    expected_cost=str(r[6]),
                                    cost_delta=str(r[7]),
                                    direction=AnomalyDirection.SPIKE
                                    if Decimal(str(r[7])) >= 0
                                    else AnomalyDirection.DROP,
                                    deviation_score=float(r[8]),
                                    threshold=float(r[9]),
                                    severity=AnomalySeverity(str(r[10])),
                                    status=AnomalyStatus(str(r[11])),
                                    evidence=json.loads(r[12]),
                                )
                            )
                        return items
            except Exception as exc:
                logger.warning("Database query for anomalies failed, using memory cache: %s", exc)

        cached = self._anomalies.get(organization_id, [])
        filtered = cached
        if status:
            filtered = [a for a in filtered if a.status.value == status]
        if min_score is not None:
            filtered = [a for a in filtered if a.deviation_score >= min_score]
        return filtered

    def generate_cost_forecast(
        self,
        organization_id: str,
        start_date: str,
        end_date: str,
        horizon_days: int = 30,
        cost_basis: str = "EFFECTIVE",
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> ForecastResult:
        """Execute quantitative cost forecasting with model tournament and prediction intervals."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="forecasts:generate",
            context=context,
            secret_service=self.secret_service,
        )

        daily_items = self.get_daily_spend(organization_id, start_date, end_date, context)
        spend_series = [
            (
                date.fromisoformat(d.date),
                Decimal(d.effective_cost if cost_basis == "EFFECTIVE" else d.billed_cost),
            )
            for d in daily_items
        ]

        result = run_forecasting_engine(
            organization_id=organization_id,
            spend_series=spend_series,
            horizon_days=horizon_days,
            cost_basis=cost_basis,
        )

        if self.db is not None:
            try:
                with self.db.transaction() as conn:
                    conn.execute(
                        """
                        INSERT INTO cost_forecasts (
                            id, organization_id, period_start, period_end, horizon_days,
                            cost_basis, winning_model, status, wape, mase,
                            point_forecast, burn_rate_eom, model_manifest_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            result.id,
                            organization_id,
                            start_date,
                            end_date,
                            horizon_days,
                            cost_basis,
                            result.winning_model.value,
                            result.status.value,
                            result.wape,
                            result.mase,
                            result.total_point_forecast,
                            result.burn_rate_eom,
                            result.model_dump_json(),
                        ),
                    )
            except Exception as exc:
                logger.warning("Failed to persist forecast entity: %s", exc)

        self._forecasts.setdefault(organization_id, []).append(result)
        return result

    def get_eom_run_rate(
        self,
        organization_id: str,
        context: TenantContext | InternalWorkerContext | None,
    ) -> ForecastResult:
        """Compute projected end-of-month expenditure using damped models and 95% CIs."""
        today = date.today()
        # Look back 60 days
        start = (today - timedelta(days=60)).strftime("%Y-%m-%d")
        end = today.strftime("%Y-%m-%d")

        # Horizon: days remaining in current month
        if today.month == 12:
            next_month = date(today.year + 1, 1, 1)
        else:
            next_month = date(today.year, today.month + 1, 1)
        horizon = max(7, (next_month - today).days)

        return self.generate_cost_forecast(
            organization_id=organization_id,
            start_date=start,
            end_date=end,
            horizon_days=horizon,
            cost_basis="EFFECTIVE",
            context=context,
        )

    def get_financial_kpis(
        self,
        organization_id: str,
        current_month: str | None = None,
        context: TenantContext | InternalWorkerContext | None = None,
    ) -> FinancialKPISummary:
        """Compute executive financial KPIs and unit economics."""
        enforce_analytics_authorization(
            organization_id=organization_id,
            required_permission=Permission.COSTS_READ,
            worker_operation="analytics:kpis",
            context=context,
            secret_service=self.secret_service,
        )

        today = date.today()
        cur_year = today.year
        cur_month = today.month

        if current_month:
            parts = current_month.split("-")
            cur_year = int(parts[0])
            cur_month = int(parts[1])

        # Current Month Range
        cur_start = f"{cur_year:04d}-{cur_month:02d}-01"
        if cur_month == 12:
            cur_end = f"{cur_year:04d}-12-31"
            prev_year = cur_year
            prev_month = 11
        else:
            prev_year = cur_year - 1 if cur_month == 1 else cur_year
            prev_month = 12 if cur_month == 1 else cur_month - 1
            cur_end = f"{cur_year:04d}-{cur_month:02d}-28"

        prev_start = f"{prev_year:04d}-{prev_month:02d}-01"
        prev_end = f"{prev_year:04d}-{prev_month:02d}-28"

        try:
            cur_daily = self.get_daily_spend(organization_id, cur_start, cur_end, context)
            mtd_spend = sum((Decimal(d.effective_cost) for d in cur_daily), Decimal("0.000000"))
        except Exception:
            cur_daily = []
            mtd_spend = Decimal("0.000000")

        try:
            prev_daily = self.get_daily_spend(organization_id, prev_start, prev_end, context)
            prev_spend = sum((Decimal(d.effective_cost) for d in prev_daily), Decimal("0.000000"))
        except Exception:
            prev_daily = []
            prev_spend = Decimal("0.000000")

        # Month-over-Month change (None on zero baseline)
        mom_change = calculate_period_percentage_change(mtd_spend, prev_spend)

        # 7-day daily spend average
        last_7_daily = cur_daily[-7:] if len(cur_daily) >= 7 else cur_daily
        daily_avg_7d = (
            (
                sum((Decimal(d.effective_cost) for d in last_7_daily), Decimal("0.000000"))
                / Decimal(len(last_7_daily))
            ).quantize(Decimal("0.000001"))
            if last_7_daily
            else Decimal("0.000000")
        )
        projected_monthly = (daily_avg_7d * Decimal("30")).quantize(Decimal("0.000001"))

        # Unit metrics per service
        try:
            service_items = self.get_service_spend(
                organization_id, cur_start, cur_end, context, limit=5
            )
            unit_metrics = [
                UnitCostMetric(
                    service_name=s.service_name,
                    unit_name="Instance-Hours"
                    if "Virtual Server" in s.service_name
                    else "GB-Month",
                    total_cost=s.effective_cost,
                    total_quantity="720.000000",
                    unit_cost_rate=str(
                        calculate_unit_cost(Decimal(s.effective_cost), Decimal("720.000000"))
                        or "0.000000"
                    ),
                )
                for s in service_items
            ]
        except Exception:
            unit_metrics = []

        # Authoritative verified savings aggregation from SQLite
        verified_cash_micros = 0
        avoidance_micros = 0
        synth_verified_cash_micros = 0
        synth_avoidance_micros = 0

        if self.db is not None:
            try:
                with self.db.connection() as conn:
                    # Production verified savings
                    p_cursor = conn.execute(
                        """
                        SELECT
                            COALESCE(SUM(verified_cash_savings_micros), 0) AS total_cash,
                            COALESCE(SUM(cost_avoidance_micros), 0) AS total_avoidance
                        FROM savings_verifications
                        WHERE organization_id = ?
                          AND verification_status = 'VERIFIED'
                          AND all_guardrails_passed = 1
                          AND is_synthetic = 0;
                        """,
                        (organization_id,),
                    )
                    p_row = p_cursor.fetchone()
                    if p_row:
                        verified_cash_micros = int(p_row["total_cash"])
                        avoidance_micros = int(p_row["total_avoidance"])

                    # Synthetic verified savings (strictly isolated)
                    s_cursor = conn.execute(
                        """
                        SELECT
                            COALESCE(SUM(verified_cash_savings_micros), 0) AS total_cash,
                            COALESCE(SUM(cost_avoidance_micros), 0) AS total_avoidance
                        FROM savings_verifications
                        WHERE organization_id = ?
                          AND verification_status = 'VERIFIED'
                          AND all_guardrails_passed = 1
                          AND is_synthetic = 1;
                        """,
                        (organization_id,),
                    )
                    s_row = s_cursor.fetchone()
                    if s_row:
                        synth_verified_cash_micros = int(s_row["total_cash"])
                        synth_avoidance_micros = int(s_row["total_avoidance"])
            except Exception as v_exc:
                logger.warning("Failed to query verified savings from SQLite: %s", v_exc)

        return FinancialKPISummary(
            organization_id=organization_id,
            cost_basis="EFFECTIVE",
            reporting_currency="USD",
            mtd_spend=f"{mtd_spend:.6f}",
            previous_month_spend=f"{prev_spend:.6f}",
            mom_percentage_change=mom_change,
            daily_average_7d=f"{daily_avg_7d:.6f}",
            monthly_run_rate_projected=f"{projected_monthly:.6f}",
            verified_cash_savings_micros=verified_cash_micros,
            cost_avoidance_micros=avoidance_micros,
            synthetic_verified_cash_savings_micros=synth_verified_cash_micros,
            synthetic_cost_avoidance_micros=synth_avoidance_micros,
            unit_metrics=unit_metrics,
        )
