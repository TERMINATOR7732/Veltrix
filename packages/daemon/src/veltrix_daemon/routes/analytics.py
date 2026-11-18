"""Analytics, Cost Explorer, Financial Intelligence & Forecast REST Endpoints.

Implements Domains:
- Domain 8: Cost Explorer (WP-05.5)
- Domain 11: Cost Anomalies (WP-06.2)
- Domain 12: Forecasting & Run-Rates (WP-06.4, WP-06.5)
- Cost Allocation & Unit Economics (WP-06.1, WP-06.6)
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status

from veltrix_daemon.analytics.anomaly import CostAnomaly
from veltrix_daemon.analytics.attribution import (
    AllocationError,
    AllocationExecuteRequest,
    AllocationRuleCreateRequest,
    AllocationRuleResponse,
    AllocationRunReport,
)
from veltrix_daemon.analytics.engine import QueryValidationError
from veltrix_daemon.analytics.forecasting import ForecastResult
from veltrix_daemon.analytics.kpi import FinancialKPISummary
from veltrix_daemon.analytics.models import (
    CostExplorerQueryRequest,
    CostExplorerQueryResponse,
    DailySpendItem,
    ServiceSpendItem,
    SpendSummaryResponse,
)
from veltrix_daemon.api.dependencies import (
    AnalyticsServiceDep,
    require_permission,
)
from veltrix_daemon.security.models import Permission, TenantContext
from veltrix_daemon.security.rbac import AccessDeniedError, AuthorizationError

logger = logging.getLogger("veltrix_daemon.routes.analytics")

router = APIRouter(tags=["Analytics & Financial Intelligence"])

CostsReadDep = Annotated[TenantContext, Depends(require_permission(Permission.COSTS_READ))]


def _verify_org_match(path_org_id: str, context: TenantContext) -> None:
    """Enforce path parameter organization matches authenticated tenant context."""
    if context.organization_id != path_org_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Tenant isolation error: active context org '{context.organization_id}' "
                f"does not match path org '{path_org_id}'."
            ),
        )


# --- 1. Multi-Dimensional Cost Explorer Query ---


@router.post(
    "/api/v1/analytics/cost-explorer/query",
    response_model=CostExplorerQueryResponse,
    summary="Execute multi-dimensional Cost Explorer analytical query",
)
def query_cost_explorer(
    request: CostExplorerQueryRequest,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> CostExplorerQueryResponse:
    try:
        return service.query_cost_explorer(
            organization_id=context.organization_id,
            request=request,
            context=context,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{organization_id}/analytics/cost-explorer/query",
    response_model=CostExplorerQueryResponse,
    summary="Execute multi-dimensional Cost Explorer query (hierarchical)",
)
def query_cost_explorer_org(
    organization_id: str,
    request: CostExplorerQueryRequest,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> CostExplorerQueryResponse:
    _verify_org_match(organization_id, context)
    try:
        return service.query_cost_explorer(
            organization_id=organization_id,
            request=request,
            context=context,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 2. Daily Spend Series ---


@router.get(
    "/api/v1/analytics/spend/daily",
    response_model=list[DailySpendItem],
    summary="Get daily spend time-series over date range",
)
def get_daily_spend(
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> list[DailySpendItem]:
    try:
        return service.get_daily_spend(
            organization_id=context.organization_id,
            start_date=start_date,
            end_date=end_date,
            context=context,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/analytics/spend/daily",
    response_model=list[DailySpendItem],
    summary="Get daily spend time-series (hierarchical)",
)
def get_daily_spend_org(
    organization_id: str,
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> list[DailySpendItem]:
    _verify_org_match(organization_id, context)
    try:
        return service.get_daily_spend(
            organization_id=organization_id,
            start_date=start_date,
            end_date=end_date,
            context=context,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 3. Service Spend Breakdown ---


@router.get(
    "/api/v1/analytics/spend/service",
    response_model=list[ServiceSpendItem],
    summary="Get cost breakdown grouped by cloud service",
)
def get_service_spend(
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    limit: Annotated[int, Query(description="Maximum services to return", ge=1, le=100)] = 50,
) -> list[ServiceSpendItem]:
    try:
        return service.get_service_spend(
            organization_id=context.organization_id,
            start_date=start_date,
            end_date=end_date,
            context=context,
            limit=limit,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/analytics/spend/service",
    response_model=list[ServiceSpendItem],
    summary="Get cost breakdown by service (hierarchical)",
)
def get_service_spend_org(
    organization_id: str,
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    limit: Annotated[int, Query(description="Maximum services to return", ge=1, le=100)] = 50,
) -> list[ServiceSpendItem]:
    _verify_org_match(organization_id, context)
    try:
        return service.get_service_spend(
            organization_id=organization_id,
            start_date=start_date,
            end_date=end_date,
            context=context,
            limit=limit,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 4. Executive Spend Summary ---


@router.get(
    "/api/v1/analytics/spend/summary",
    response_model=SpendSummaryResponse,
    summary="Get executive spend KPI summary and trend reconciliation",
)
def get_spend_summary(
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> SpendSummaryResponse:
    try:
        return service.get_spend_summary(
            organization_id=context.organization_id,
            start_date=start_date,
            end_date=end_date,
            context=context,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/analytics/spend/summary",
    response_model=SpendSummaryResponse,
    summary="Get executive spend KPI summary (hierarchical)",
)
def get_spend_summary_org(
    organization_id: str,
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> SpendSummaryResponse:
    _verify_org_match(organization_id, context)
    try:
        return service.get_spend_summary(
            organization_id=organization_id,
            start_date=start_date,
            end_date=end_date,
            context=context,
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 5. Cost Allocation Rules & Execution (WP-06.1) ---


@router.post(
    "/api/v1/analytics/allocations/rules",
    response_model=AllocationRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create organizational cost allocation rule",
)
def create_allocation_rule(
    request: AllocationRuleCreateRequest,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> AllocationRuleResponse:
    try:
        return service.create_allocation_rule(
            organization_id=context.organization_id,
            request=request,
            context=context,
        )
    except AllocationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{organization_id}/analytics/allocations/rules",
    response_model=AllocationRuleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create organizational cost allocation rule (hierarchical)",
)
def create_allocation_rule_org(
    organization_id: str,
    request: AllocationRuleCreateRequest,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> AllocationRuleResponse:
    _verify_org_match(organization_id, context)
    try:
        return service.create_allocation_rule(
            organization_id=organization_id,
            request=request,
            context=context,
        )
    except AllocationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/analytics/allocations/rules",
    response_model=list[AllocationRuleResponse],
    summary="List organizational cost allocation rules",
)
def list_allocation_rules(
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> list[AllocationRuleResponse]:
    try:
        return service.list_allocation_rules(
            organization_id=context.organization_id,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/analytics/allocations/rules",
    response_model=list[AllocationRuleResponse],
    summary="List organizational cost allocation rules (hierarchical)",
)
def list_allocation_rules_org(
    organization_id: str,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> list[AllocationRuleResponse]:
    _verify_org_match(organization_id, context)
    try:
        return service.list_allocation_rules(
            organization_id=organization_id,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/analytics/allocations/execute",
    response_model=AllocationRunReport,
    summary="Execute cost allocation run with mathematical conservation proof",
)
def execute_allocation_run(
    request: AllocationExecuteRequest,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> AllocationRunReport:
    try:
        return service.execute_allocation_run(
            organization_id=context.organization_id,
            rule_id=request.rule_id,
            billing_period=request.billing_period,
            source_cost_override=request.source_cost_override,
            direct_spend_map=request.direct_spend_map,
            context=context,
        )
    except AllocationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{organization_id}/analytics/allocations/execute",
    response_model=AllocationRunReport,
    summary="Execute cost allocation run (hierarchical)",
)
def execute_allocation_run_org(
    organization_id: str,
    request: AllocationExecuteRequest,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> AllocationRunReport:
    _verify_org_match(organization_id, context)
    try:
        return service.execute_allocation_run(
            organization_id=organization_id,
            rule_id=request.rule_id,
            billing_period=request.billing_period,
            source_cost_override=request.source_cost_override,
            direct_spend_map=request.direct_spend_map,
            context=context,
        )
    except AllocationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/analytics/allocations/runs",
    response_model=list[AllocationRunReport],
    summary="List historical allocation run reports",
)
def list_allocation_runs(
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> list[AllocationRunReport]:
    try:
        return service.list_allocation_runs(
            organization_id=context.organization_id,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/analytics/allocations/runs",
    response_model=list[AllocationRunReport],
    summary="List historical allocation run reports (hierarchical)",
)
def list_allocation_runs_org(
    organization_id: str,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> list[AllocationRunReport]:
    _verify_org_match(organization_id, context)
    try:
        return service.list_allocation_runs(
            organization_id=organization_id,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 6. Cost Anomalies (Domain 11 & WP-06.2) ---


@router.get(
    "/api/v1/anomalies",
    response_model=list[CostAnomaly],
    summary="Fetch detected statistical cost spikes with deviation scores",
)
@router.get(
    "/api/v1/analytics/anomalies",
    response_model=list[CostAnomaly],
    summary="Fetch detected statistical cost spikes (analytics alias)",
)
def list_anomalies(
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    anomaly_status: Annotated[
        str | None, Query(alias="status", description="Filter by anomaly status")
    ] = None,
    min_score: Annotated[float | None, Query(description="Minimum deviation score")] = None,
) -> list[CostAnomaly]:
    try:
        return service.list_cost_anomalies(
            organization_id=context.organization_id,
            status=anomaly_status,
            min_score=min_score,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/anomalies",
    response_model=list[CostAnomaly],
    summary="Fetch detected cost spikes (hierarchical)",
)
@router.get(
    "/api/v1/organizations/{organization_id}/analytics/anomalies",
    response_model=list[CostAnomaly],
    summary="Fetch detected cost spikes (hierarchical alias)",
)
def list_anomalies_org(
    organization_id: str,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    anomaly_status: Annotated[
        str | None, Query(alias="status", description="Filter by anomaly status")
    ] = None,
    min_score: Annotated[float | None, Query(description="Minimum deviation score")] = None,
) -> list[CostAnomaly]:
    _verify_org_match(organization_id, context)
    try:
        return service.list_cost_anomalies(
            organization_id=organization_id,
            status=anomaly_status,
            min_score=min_score,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/anomalies/detect",
    response_model=list[CostAnomaly],
    summary="Trigger CUSUM cost drift anomaly detection over date range",
)
@router.post(
    "/api/v1/analytics/anomalies/detect",
    response_model=list[CostAnomaly],
    summary="Trigger CUSUM cost drift anomaly detection (analytics alias)",
)
def detect_anomalies(
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    k_factor: Annotated[float, Query(description="CUSUM reference allowance k")] = 0.5,
    h_factor: Annotated[float, Query(description="CUSUM decision boundary h")] = 4.0,
) -> list[CostAnomaly]:
    try:
        return service.detect_cost_anomalies(
            organization_id=context.organization_id,
            start_date=start_date,
            end_date=end_date,
            k_factor=k_factor,
            h_factor=h_factor,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{organization_id}/anomalies/detect",
    response_model=list[CostAnomaly],
    summary="Trigger CUSUM cost drift anomaly detection (hierarchical)",
)
@router.post(
    "/api/v1/organizations/{organization_id}/analytics/anomalies/detect",
    response_model=list[CostAnomaly],
    summary="Trigger CUSUM cost drift anomaly detection (hierarchical alias)",
)
def detect_anomalies_org(
    organization_id: str,
    start_date: Annotated[str, Query(description="Start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="End date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    k_factor: Annotated[float, Query(description="CUSUM reference allowance k")] = 0.5,
    h_factor: Annotated[float, Query(description="CUSUM decision boundary h")] = 4.0,
) -> list[CostAnomaly]:
    _verify_org_match(organization_id, context)
    try:
        return service.detect_cost_anomalies(
            organization_id=organization_id,
            start_date=start_date,
            end_date=end_date,
            k_factor=k_factor,
            h_factor=h_factor,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 7. Forecasting & Run-Rates (Domain 12 & WP-06.4/WP-06.5) ---


@router.get(
    "/api/v1/forecasts/run-rate",
    response_model=ForecastResult,
    summary="Compute projected end-of-month expenditure using damped models and 95% CIs",
)
@router.get(
    "/api/v1/analytics/forecasts/run-rate",
    response_model=ForecastResult,
    summary="Compute projected end-of-month expenditure (analytics alias)",
)
def get_run_rate(
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> ForecastResult:
    try:
        return service.get_eom_run_rate(
            organization_id=context.organization_id,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/forecasts/run-rate",
    response_model=ForecastResult,
    summary="Compute projected end-of-month expenditure (hierarchical)",
)
@router.get(
    "/api/v1/organizations/{organization_id}/analytics/forecasts/run-rate",
    response_model=ForecastResult,
    summary="Compute projected end-of-month expenditure (hierarchical alias)",
)
def get_run_rate_org(
    organization_id: str,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
) -> ForecastResult:
    _verify_org_match(organization_id, context)
    try:
        return service.get_eom_run_rate(
            organization_id=organization_id,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/forecasts/generate",
    response_model=ForecastResult,
    summary="Generate multi-step cost forecast with rolling-origin model selection",
)
@router.post(
    "/api/v1/analytics/forecasts/generate",
    response_model=ForecastResult,
    summary="Generate multi-step cost forecast (analytics alias)",
)
def generate_forecast(
    start_date: Annotated[str, Query(description="Historical start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="Historical end date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    horizon_days: Annotated[int, Query(description="Forecast horizon in days", ge=1, le=90)] = 30,
    cost_basis: Annotated[str, Query(description="Cost basis (EFFECTIVE or BILLED)")] = "EFFECTIVE",
) -> ForecastResult:
    try:
        return service.generate_cost_forecast(
            organization_id=context.organization_id,
            start_date=start_date,
            end_date=end_date,
            horizon_days=horizon_days,
            cost_basis=cost_basis,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post(
    "/api/v1/organizations/{organization_id}/forecasts/generate",
    response_model=ForecastResult,
    summary="Generate multi-step cost forecast (hierarchical)",
)
@router.post(
    "/api/v1/organizations/{organization_id}/analytics/forecasts/generate",
    response_model=ForecastResult,
    summary="Generate multi-step cost forecast (hierarchical alias)",
)
def generate_forecast_org(
    organization_id: str,
    start_date: Annotated[str, Query(description="Historical start date (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="Historical end date (YYYY-MM-DD)")],
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    horizon_days: Annotated[int, Query(description="Forecast horizon in days", ge=1, le=90)] = 30,
    cost_basis: Annotated[str, Query(description="Cost basis (EFFECTIVE or BILLED)")] = "EFFECTIVE",
) -> ForecastResult:
    _verify_org_match(organization_id, context)
    try:
        return service.generate_cost_forecast(
            organization_id=organization_id,
            start_date=start_date,
            end_date=end_date,
            horizon_days=horizon_days,
            cost_basis=cost_basis,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


# --- 8. Financial KPIs & Unit Economics (WP-06.6) ---


@router.get(
    "/api/v1/analytics/kpi",
    response_model=FinancialKPISummary,
    summary="Get executive financial KPIs, unit economics and MTD metrics",
)
def get_financial_kpis(
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    current_month: Annotated[str | None, Query(description="Target month (YYYY-MM)")] = None,
) -> FinancialKPISummary:
    try:
        return service.get_financial_kpis(
            organization_id=context.organization_id,
            current_month=current_month,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.get(
    "/api/v1/organizations/{organization_id}/analytics/kpi",
    response_model=FinancialKPISummary,
    summary="Get executive financial KPIs (hierarchical)",
)
def get_financial_kpis_org(
    organization_id: str,
    context: CostsReadDep,
    service: AnalyticsServiceDep,
    current_month: Annotated[str | None, Query(description="Target month (YYYY-MM)")] = None,
) -> FinancialKPISummary:
    _verify_org_match(organization_id, context)
    try:
        return service.get_financial_kpis(
            organization_id=organization_id,
            current_month=current_month,
            context=context,
        )
    except (AuthorizationError, AccessDeniedError) as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
