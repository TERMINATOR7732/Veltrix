import axios, { AxiosError } from 'axios';
import {
  BinPackingPlan,
  CanonicalResource,
  CostAnomaly,
  CounterfactualComputeResult,
  DailySpendPoint,
  FinancialBridge,
  IngestionJob,
  KPISummary,
  LedgerCheckpoint,
  LedgerEvent,
  LedgerReplayAuditResult,
  LoginResponse,
  Organization,
  OrphanFinding,
  RightsizingRecommendation,
  SavingsVerification,
  ServiceSpendBreakdown,
  SessionContext,
  SimulationScenario,
  SpendForecast,
  UtilizationProfile,
} from '../types';
import {
  computeDemoBinPacking,
  computeDemoCounterfactual,
  DEMO_ANOMALIES,
  DEMO_BRIDGES,
  DEMO_DAILY_SPEND,
  DEMO_FORECAST,
  DEMO_INGESTION_JOBS,
  DEMO_KPI_SUMMARY,
  DEMO_LEDGER_EVENTS,
  DEMO_ORG,
  DEMO_ORPHANS,
  DEMO_RECOMMENDATIONS,
  DEMO_RESOURCES,
  DEMO_SERVICE_SPEND,
  DEMO_SESSION,
  DEMO_VERIFICATIONS,
} from '../demo/demoFixtures';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '';

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  withCredentials: true,
  headers: {
    'Content-Type': 'application/json',
  },
  timeout: 30000,
});

// In-memory token storage (never localStorage for raw credentials)
let currentToken: string | null = null;
let currentOrgId: string | null = null;
let demoModeActive = false;

export function setDemoMode(enabled: boolean): void {
  demoModeActive = enabled;
}

export function isDemoModeActive(): boolean {
  return demoModeActive;
}

export function setApiAuth(token: string | null, orgId?: string | null): void {
  currentToken = token;
  if (orgId !== undefined) {
    currentOrgId = orgId;
  }
}

export function getActiveOrgId(): string | null {
  return currentOrgId;
}

// Interceptor: block backend HTTP traffic in Static Demo Mode, inject org-id and auth token
apiClient.interceptors.request.use((config) => {
  if (demoModeActive) {
    return Promise.reject(
      new Error('Static Demo Preview Mode: backend API requests are disabled.')
    );
  }
  if (currentToken) {
    config.headers.Authorization = `Bearer ${currentToken}`;
  }
  if (currentOrgId) {
    config.headers['X-Veltrix-Org-Id'] = currentOrgId;
  }
  config.headers['X-Correlation-ID'] = `req-${Date.now()}-${Math.random().toString(36).substring(2, 7)}`;
  return config;
});

// Interceptor: error normalization
apiClient.interceptors.response.use(
  (response) => response,
  (error: AxiosError<{ detail?: string; error?: string; message?: string }>) => {
    if (error.response?.status === 401) {
      window.dispatchEvent(new CustomEvent('veltrix:auth_expired'));
    }
    const message =
      error.response?.data?.message ||
      error.response?.data?.detail ||
      error.response?.data?.error ||
      error.message ||
      'An unexpected communication error occurred.';
    return Promise.reject(new Error(message));
  }
);

// --- Typed API Methods ---

export const api = {
  // Authentication
  auth: {
    login: async (email: string, password: string): Promise<LoginResponse> => {
      if (demoModeActive) {
        throw new Error('Operator authentication is disabled in Static Demo Preview Mode.');
      }
      const res = await apiClient.post<LoginResponse>('/api/v1/auth/login', {
        email,
        password,
      });
      return res.data;
    },
    logout: async (): Promise<void> => {
      if (demoModeActive) {
        return;
      }
      await apiClient.post('/api/v1/auth/logout');
    },
    getSession: async (): Promise<SessionContext> => {
      if (demoModeActive) {
        return { ...DEMO_SESSION };
      }
      const res = await apiClient.get<SessionContext>('/api/v1/auth/me');
      return res.data;
    },
  },

  // Organizations
  organizations: {
    list: async (): Promise<Organization[]> => {
      if (demoModeActive) {
        return [{ ...DEMO_ORG }];
      }
      const res = await apiClient.get<Organization[]>('/api/v1/organizations');
      return res.data;
    },
    get: async (orgId: string): Promise<Organization> => {
      if (demoModeActive) {
        return { ...DEMO_ORG };
      }
      const res = await apiClient.get<Organization>(`/api/v1/organizations/${orgId}`);
      return res.data;
    },
  },

  // Analytics & Financial Intelligence (MS-05 / MS-06)
  analytics: {
    getKPIs: async (orgId: string): Promise<KPISummary> => {
      if (demoModeActive) {
        return { ...DEMO_KPI_SUMMARY };
      }
      const res = await apiClient.get<any>(`/api/v1/organizations/${orgId}/analytics/kpi`);
      const data = res.data;
      // Display-only: backend authoritative values are exact Decimal strings;
      // micros conversion is for UI rendering only. Financial precision is preserved at the API layer.
      const mtdVal = parseFloat(data?.mtd_spend || '0');
      const runRateVal = parseFloat(data?.monthly_run_rate_projected || data?.mtd_spend || '0');
      const verifiedCash = typeof data?.verified_cash_savings_micros === 'number'
        ? data.verified_cash_savings_micros
        : 0;
      const costAvoidance = typeof data?.cost_avoidance_micros === 'number'
        ? data.cost_avoidance_micros
        : 0;
      const synthVerifiedCash = typeof data?.synthetic_verified_cash_savings_micros === 'number'
        ? data.synthetic_verified_cash_savings_micros
        : 0;
      const synthCostAvoidance = typeof data?.synthetic_cost_avoidance_micros === 'number'
        ? data.synthetic_cost_avoidance_micros
        : 0;
      return {
        mtd_spend_micros: Math.round(mtdVal * 1_000_000),
        forecasted_month_end_micros: Math.round(runRateVal * 1_000_000),
        verified_cash_savings_micros: verifiedCash,
        cost_avoidance_micros: costAvoidance,
        synthetic_verified_cash_savings_micros: synthVerifiedCash,
        synthetic_cost_avoidance_micros: synthCostAvoidance,
        mom_percentage_change:
          typeof data?.mom_percentage_change === 'number' ? data.mom_percentage_change : null,
        open_anomalies_count:
          typeof data?.open_anomalies_count === 'number' ? data.open_anomalies_count : null,
        active_recommendations_count:
          typeof data?.active_recommendations_count === 'number'
            ? data.active_recommendations_count
            : null,
        currency: data?.reporting_currency || 'USD',
      };
    },
    getDailySpend: async (orgId: string, startDate = '2026-10-01', endDate = '2026-10-31'): Promise<DailySpendPoint[]> => {
      if (demoModeActive) {
        return DEMO_DAILY_SPEND.map((item) => ({ ...item }));
      }
      const res = await apiClient.get<any[]>(
        `/api/v1/organizations/${orgId}/analytics/spend/daily`,
        { params: { start_date: startDate, end_date: endDate } }
      );
      return (res.data || []).map((item: any) => {
        const spend = parseFloat(item.effective_cost ?? item.billed_cost ?? '0');
        return {
          date: item.date,
          invoiced_spend_micros: Math.round(spend * 1_000_000),
          invoiced_spend: Math.round(spend),
          currency: 'USD',
          cost_basis: 'Effective Cost',
        };
      });
    },
    getServiceSpend: async (orgId: string, startDate = '2026-10-01', endDate = '2026-10-31'): Promise<ServiceSpendBreakdown[]> => {
      if (demoModeActive) {
        return DEMO_SERVICE_SPEND.map((item) => ({ ...item }));
      }
      const res = await apiClient.get<any[]>(
        `/api/v1/organizations/${orgId}/analytics/spend/service`,
        { params: { start_date: startDate, end_date: endDate } }
      );
      const totalSpend = (res.data || []).reduce(
        (acc: number, item: any) => acc + parseFloat(item.effective_cost || item.billed_cost || '0'),
        0
      );
      return (res.data || []).map((item: any) => {
        const val = parseFloat(item.effective_cost || item.billed_cost || '0');
        return {
          service_name: item.service_name || 'Cloud Service',
          invoiced_spend_micros: Math.round(val * 1_000_000),
          invoiced_spend: Math.round(val),
          share_percent: totalSpend > 0 ? (val / totalSpend) * 100 : 0,
        };
      });
    },
    getAnomalies: async (orgId: string): Promise<CostAnomaly[]> => {
      if (demoModeActive) {
        return DEMO_ANOMALIES.map((item) => ({ ...item }));
      }
      const res = await apiClient.get<any[]>(
        `/api/v1/organizations/${orgId}/analytics/anomalies`
      );
      return (res.data || []).map((item: any) => ({
        anomaly_id: item.id || item.anomaly_id,
        detected_date: item.detected_at || item.detected_date || item.anomaly_date || new Date().toISOString(),
        service_name: item.dimension_value || item.service_name || 'Virtual Servers for VPC',
        expected_spend_micros: Math.round(parseFloat(item.expected_cost || '0') * 1_000_000),
        actual_spend_micros: Math.round(parseFloat(item.actual_cost || '0') * 1_000_000),
        z_score: item.deviation_score ?? item.z_score ?? 0,
        severity: item.severity || 'HIGH',
        materiality_micros: Math.round(parseFloat(item.cost_delta || '0') * 1_000_000),
        status: item.status || 'NEW',
        explanation: item.evidence?.explanation || item.explanation || `Statistically significant deviation in ${item.dimension_value || 'resource'}.`,
      }));
    },
    getForecast: async (orgId: string, days = 30, startDate = '2026-10-01', endDate = '2026-10-31'): Promise<SpendForecast> => {
      if (demoModeActive) {
        return {
          ...DEMO_FORECAST,
          forecast_dates: [...DEMO_FORECAST.forecast_dates],
          point_forecast_micros: [...DEMO_FORECAST.point_forecast_micros],
          lower_80_micros: [...DEMO_FORECAST.lower_80_micros],
          upper_80_micros: [...DEMO_FORECAST.upper_80_micros],
          lower_95_micros: [...DEMO_FORECAST.lower_95_micros],
          upper_95_micros: [...DEMO_FORECAST.upper_95_micros],
        };
      }
      const res = await apiClient.post<any>(
        `/api/v1/organizations/${orgId}/analytics/forecasts/generate`,
        null,
        { params: { horizon_days: days, start_date: startDate, end_date: endDate } }
      );
      const data = res.data;
      const daily = Array.isArray(data?.daily_forecasts) ? data.daily_forecasts : [];
      return {
        model_name: data?.winning_model || 'GARDNER_MCKENZIE',
        forecast_dates: daily.map((d: any) => d.date),
        point_forecast_micros: daily.map((d: any) => Math.round(parseFloat(d.point_forecast || '0') * 1_000_000)),
        lower_80_micros: daily.map((d: any) => Math.round(parseFloat(d.lower_band_80 || d.point_forecast || '0') * 1_000_000)),
        upper_80_micros: daily.map((d: any) => Math.round(parseFloat(d.upper_band_80 || d.point_forecast || '0') * 1_000_000)),
        lower_95_micros: daily.map((d: any) => Math.round(parseFloat(d.lower_band_95 || d.lower_band_80 || d.point_forecast || '0') * 1_000_000)),
        upper_95_micros: daily.map((d: any) => Math.round(parseFloat(d.upper_band_95 || d.upper_band_80 || d.point_forecast || '0') * 1_000_000)),
      };
    },
  },

  // Resources & Rightsizing (MS-07)
  resources: {
    list: async (orgId: string): Promise<CanonicalResource[]> => {
      if (demoModeActive) {
        return DEMO_RESOURCES.map((r) => ({ ...r, tags: { ...r.tags } }));
      }
      const res = await apiClient.get<any[]>(
        `/api/v1/organizations/${orgId}/resources`
      );
      return (res.data || []).map((r: any) => ({
        resource_id: r.id || r.resource_id,
        crn: r.crn,
        resource_name: r.name || r.resource_name,
        resource_type: r.resource_type,
        service_name: r.resource_type === 'VPC_VSI' ? 'Virtual Servers for VPC' : r.resource_type === 'BLOCK_STORAGE' ? 'VPC Block Storage Volumes' : 'IBM Cloud Resource',
        region: r.region,
        account_id: r.cloud_account_id || 'acc-ibm-core-01',
        tags: r.tags || {},
        is_orphaned: r.attachment_state === 'UNATTACHED',
        status: r.status,
      }));
    },
    getProfile: async (resourceId: string): Promise<UtilizationProfile> => {
      if (demoModeActive) {
        return {
          resource_id: resourceId,
          cpu_p99: 0.42,
          cpu_peak: 0.48,
          cpu_median: 0.28,
          memory_working_set_gib: 24.5,
          memory_telemetry_verified: false,
          is_bursty: false,
        };
      }
      const res = await apiClient.get<UtilizationProfile>(
        `/api/v1/resources/${resourceId}/profile`
      );
      return res.data;
    },
    getOrphans: async (orgId: string): Promise<OrphanFinding[]> => {
      if (demoModeActive) {
        return DEMO_ORPHANS.map((o) => ({ ...o }));
      }
      const res = await apiClient.get<any[]>(
        `/api/v1/organizations/${orgId}/resources/orphans`
      );
      return (res.data || []).map((o: any) => ({
        finding_id: o.id || o.finding_id,
        resource_id: o.resource_id,
        resource_name: o.resource_name,
        resource_type: o.resource_type,
        monthly_waste_micros: Math.round(parseFloat(o.net_avoidable_savings_usd || '0') * 1_000_000),
        days_orphaned: Math.round((o.observation_window_hours || 0) / 24),
        reason: o.evidence?.reason || o.category || 'Unattached resource with zero active I/O',
      }));
    },
    getRightsizing: async (orgId: string, resourceId: string): Promise<RightsizingRecommendation> => {
      if (demoModeActive) {
        const match = DEMO_RECOMMENDATIONS.find((r) => r.resource_id === resourceId) || DEMO_RECOMMENDATIONS[0];
        return { ...match };
      }
      const res = await apiClient.get<any>(
        `/api/v1/organizations/${orgId}/resources/${resourceId}/rightsizing`
      );
      const data = res.data;
      const curCost = parseFloat(data.current_cost_monthly || '0');
      const propCost = parseFloat(data.projected_cost_monthly || '0');
      const savings = parseFloat(data.net_monthly_savings || '0');
      return {
        recommendation_id: data.id || `rec-${resourceId}`,
        resource_id: data.resource_id,
        resource_name: data.resource_name,
        resource_type: 'VPC_VSI',
        recommendation_class: 'REC_03_DOWNSIZE_COMPUTE',
        current_monthly_cost: curCost,
        proposed_monthly_cost: propCost,
        projected_monthly_savings_micros: Math.round(savings * 1_000_000),
        headroom_p99_percent: Math.round(data.cpu_headroom * 100),
        status: data.status || 'GENERATED',
        confidence_score: 0.95,
        rationale: data.evidence?.rationale || `Safe downsize from ${data.current_profile} to ${data.recommended_profile}.`,
      };
    },
    getRecommendations: async (orgId: string): Promise<RightsizingRecommendation[]> => {
      if (demoModeActive) {
        return DEMO_RECOMMENDATIONS.map((r) => ({ ...r }));
      }
      // Query rightsizing for known resources or empty
      try {
        const resources = await api.resources.list(orgId);
        const vsiList = resources.filter((r) => r.resource_type === 'VPC_VSI');
        const recPromises = vsiList.map((vsi) =>
          api.resources.getRightsizing(orgId, vsi.resource_id).catch(() => null)
        );
        const resolved = await Promise.all(recPromises);
        return resolved.filter((r): r is RightsizingRecommendation => r !== null);
      } catch {
        return [];
      }
    },
  },

  // Simulation & Optimization (MS-08)
  simulation: {
    createScenario: async (
      orgId: string,
      payload: { name: string; scenario_type: string; target_resource_ids: string[]; parameters?: Record<string, unknown> }
    ): Promise<SimulationScenario> => {
      if (demoModeActive) {
        return {
          id: 'demo-scen-001',
          organization_id: DEMO_ORG.id,
          name: `${payload.name} [DEMO]`,
          scenario_type: payload.scenario_type,
          target_resource_ids: payload.target_resource_ids,
          parameters: payload.parameters || {},
          created_at: '2026-10-14T12:00:00Z',
          evidence_sha256: 'demo0000scenario000000000000000000000000000000000000000000000000',
        };
      }
      const res = await apiClient.post<SimulationScenario>(
        `/api/v1/organizations/${orgId}/simulations/scenarios`,
        payload
      );
      return res.data;
    },
    computeCounterfactual: async (
      orgId: string,
      payload: Record<string, unknown>
    ): Promise<CounterfactualComputeResult> => {
      if (demoModeActive) {
        return computeDemoCounterfactual(payload);
      }
      interface BackendCounterfactualResult {
        scenario_code?: string;
        resource_id?: string;
        projected_headroom?: number;
        simulated_peak?: number;
        is_safe?: boolean;
        oom_violation?: boolean;
        saturation_probability?: number | string;
        financial_impact_monthly_usd?: string | number;
        sha256_manifest?: string;
        // Or if already formatted by frontend mock
        p99_headroom_percent?: number;
        projected_monthly_savings?: number;
        safety_grade?: 'SAFE' | 'CAUTION' | 'UNSAFE';
        current_monthly_cost?: number;
        proposed_monthly_cost?: number;
      }

      const res = await apiClient.post<BackendCounterfactualResult>(
        `/api/v1/organizations/${orgId}/simulations/counterfactual/compute`,
        payload
      );
      const data = res.data;

      const currCost = typeof data.current_monthly_cost === 'number'
        ? data.current_monthly_cost
        : Number(payload.current_monthly_cost ?? 0);

      const propCost = typeof data.proposed_monthly_cost === 'number'
        ? data.proposed_monthly_cost
        : Number(payload.proposed_monthly_cost ?? 0);

      const savings = typeof data.projected_monthly_savings === 'number'
        ? data.projected_monthly_savings
        : typeof data.financial_impact_monthly_usd === 'string'
        ? parseFloat(data.financial_impact_monthly_usd)
        : Number(data.financial_impact_monthly_usd ?? (currCost - propCost));

      const headroom = typeof data.p99_headroom_percent === 'number'
        ? data.p99_headroom_percent
        : typeof data.projected_headroom === 'number'
        ? Math.round(data.projected_headroom * 1000) / 10
        : 0;

      const safetyGrade: 'SAFE' | 'CAUTION' | 'UNSAFE' = data.safety_grade
        ? data.safety_grade
        : data.is_safe
        ? 'SAFE'
        : 'CAUTION';

      return {
        scenario_id: (payload.scenario_id as string) || data.scenario_code || 'scen-whatif',
        resource_id: (payload.resource_id as string) || data.resource_id || 'res-vsi-us-south-1',
        current_monthly_cost: currCost,
        projected_monthly_cost: propCost,
        proposed_monthly_cost: propCost,
        projected_monthly_savings: savings,
        p99_headroom_percent: headroom,
        saturation_probability: data.saturation_probability ?? 0.0,
        oom_violation: Boolean(data.oom_violation),
        safety_grade: safetyGrade,
        simulated_peak: data.simulated_peak,
        sha256_manifest: data.sha256_manifest,
      };
    },
    runBinPacking: async (
      orgId: string,
      payload: Record<string, unknown>
    ): Promise<BinPackingPlan> => {
      if (demoModeActive) {
        return computeDemoBinPacking(payload);
      }
      interface BackendBinPackingPlan {
        cluster_id?: string;
        initial_nodes_count?: number;
        optimized_nodes_count?: number;
        removable_node_ids?: string[];
        monthly_savings_usd?: string | number;
        // Or if already formatted by frontend mock
        initial_worker_nodes?: number;
        optimized_worker_nodes?: number;
        monthly_savings?: number;
      }

      const res = await apiClient.post<BackendBinPackingPlan>(
        `/api/v1/organizations/${orgId}/simulations/binpacking`,
        payload
      );
      const data = res.data;
      const initialCount = data.initial_worker_nodes ?? data.initial_nodes_count ?? (Array.isArray(payload.nodes) ? payload.nodes.length : 6);
      const optCount = data.optimized_worker_nodes ?? data.optimized_nodes_count ?? Math.max(2, Math.ceil(initialCount * 0.6));
      const savings = typeof data.monthly_savings === 'number'
        ? data.monthly_savings
        : typeof data.monthly_savings_usd === 'string'
        ? parseFloat(data.monthly_savings_usd)
        : Number(data.monthly_savings_usd ?? 0);

      return {
        cluster_id: data.cluster_id || (payload.cluster_id as string) || 'iks-prod-us-south',
        initial_worker_nodes: initialCount,
        optimized_worker_nodes: optCount,
        removable_node_ids: data.removable_node_ids ?? [],
        monthly_savings: savings,
      };
    },
    dryRunAction: async (
      orgId: string,
      recommendation: RightsizingRecommendation
    ): Promise<{ action_id: string; dry_run: boolean; plan: string }> => {
      if (demoModeActive) {
        return {
          action_id: `demo-dryrun-${recommendation.recommendation_id}`,
          dry_run: true,
          plan: `Static Demo Preview plan for ${recommendation.resource_name} (no backend connected; zero cloud resources modified)`,
        };
      }
      const res = await apiClient.post<{ action_id: string; dry_run: boolean; plan: string }>(
        `/api/v1/organizations/${orgId}/optimizer/actions/dry-run`,
        { recommendation }
      );
      return res.data;
    },
    rollbackAction: async (
      orgId: string,
      actionId: string,
      anomalyReason: string
    ): Promise<{ action_id: string; status: string }> => {
      if (demoModeActive) {
        throw new Error('Live rollback execution and concurrency mutex guards require the local Veltrix daemon.');
      }
      const res = await apiClient.post<{ action_id: string; status: string }>(
        `/api/v1/organizations/${orgId}/optimizer/actions/${actionId}/rollback`,
        { anomaly_reason: anomalyReason }
      );
      return res.data;
    },
  },

  // Savings Verification & Cryptographic Ledger (MS-09)
  savings: {
    createBaseline: async (
      orgId: string,
      payload: { recommendation_id: string; resource_id: string; observation_start_utc: string }
    ): Promise<{ baseline_id: string; status: string }> => {
      if (demoModeActive) {
        throw new Error('Creating persistent verification baselines requires the local Veltrix daemon.');
      }
      const res = await apiClient.post<{ baseline_id: string; status: string }>(
        `/api/v1/organizations/${orgId}/savings/baselines`,
        payload
      );
      return res.data;
    },
    freezeBaseline: async (
      orgId: string,
      baselineId: string,
      payload: { frozen_configuration_hash: string }
    ): Promise<{ baseline_id: string; baseline_version_id: string; status: string }> => {
      if (demoModeActive) {
        throw new Error('Freezing verification baselines requires the local Veltrix daemon.');
      }
      const res = await apiClient.post<{ baseline_id: string; baseline_version_id: string; status: string }>(
        `/api/v1/organizations/${orgId}/savings/baselines/${baselineId}/freeze`,
        payload
      );
      return res.data;
    },
    runVerification: async (
      orgId: string,
      payload: Record<string, unknown>
    ): Promise<SavingsVerification> => {
      if (demoModeActive) {
        throw new Error('Executing causal SCM verification requires the local Veltrix daemon.');
      }
      const res = await apiClient.post<SavingsVerification>(
        `/api/v1/organizations/${orgId}/savings/verifications`,
        payload
      );
      return res.data;
    },
    listVerifications: async (orgId: string): Promise<SavingsVerification[]> => {
      if (demoModeActive) {
        return DEMO_VERIFICATIONS.map((v) => ({ ...v }));
      }
      const res = await apiClient.get<any[]>(
        `/api/v1/organizations/${orgId}/savings/verifications`
      );
      return (res.data || []).map((v) => ({
        id: v.verification_id || v.id,
        organization_id: v.organization_id,
        recommendation_id: v.recommendation_id ?? '',
        verification_status: v.verification_status,
        evidence_grade: v.evidence_grade,
        savings_classification: v.savings_classification,
        primary_attribution_method: v.primary_attribution_method,
        currency: v.currency || 'USD',
        counterfactual_spend_micros: v.counterfactual_spend_micros ?? 0,
        observed_spend_micros: v.observed_spend_micros ?? 0,
        gross_efficiency_savings_micros: v.gross_efficiency_savings_micros ?? 0,
        verified_cash_savings_micros: v.verified_cash_savings_micros ?? 0,
        cost_avoidance_micros: v.cost_avoidance_micros ?? 0,
        payback_period_months: v.payback_period_months,
        economic_roi_12m_percent: v.economic_roi_12m_percent,
        all_guardrails_passed: Boolean(v.all_guardrails_passed),
        manifest_sha256: v.manifest_sha256,
        is_synthetic: Boolean(v.is_synthetic),
        created_at: v.created_at || '',
      }));
    },
    getVerification: async (orgId: string, verificationId: string): Promise<SavingsVerification> => {
      if (demoModeActive) {
        const match = DEMO_VERIFICATIONS.find((v) => v.id === verificationId) || DEMO_VERIFICATIONS[0];
        return { ...match };
      }
      const res = await apiClient.get<any>(
        `/api/v1/organizations/${orgId}/savings/verifications/${verificationId}`
      );
      const v = res.data;
      return {
        ...v,
        id: v.id || v.verification_id,
        recommendation_id: v.recommendation_id ?? '',
        currency: v.currency || 'USD',
        all_guardrails_passed: Boolean(v.all_guardrails_passed),
        is_synthetic: Boolean(v.is_synthetic),
      };
    },
    getBridge: async (orgId: string, verificationId: string): Promise<FinancialBridge> => {
      if (demoModeActive) {
        const match = DEMO_BRIDGES[verificationId] || DEMO_BRIDGES['demo-verif-001'];
        return { ...match };
      }
      const res = await apiClient.get<FinancialBridge>(
        `/api/v1/organizations/${orgId}/savings/verifications/${verificationId}/bridge`
      );
      return res.data;
    },
    listLedgerEvents: async (orgId: string): Promise<LedgerEvent[]> => {
      if (demoModeActive) {
        return DEMO_LEDGER_EVENTS.map((evt) => ({ ...evt }));
      }
      const res = await apiClient.get<LedgerEvent[]>(
        `/api/v1/organizations/${orgId}/savings/ledger/events`
      );
      return (res.data || []).map((evt) => ({
        ...evt,
        is_synthetic: Boolean(evt.is_synthetic),
      }));
    },
    verifyLedger: async (orgId: string): Promise<LedgerReplayAuditResult> => {
      if (demoModeActive) {
        throw new Error('Live cryptographic ledger replay verification requires the local Veltrix daemon.');
      }
      const res = await apiClient.post<LedgerReplayAuditResult>(
        `/api/v1/organizations/${orgId}/savings/ledger/verify`
      );
      return res.data;
    },
    createCheckpoint: async (orgId: string): Promise<LedgerCheckpoint> => {
      if (demoModeActive) {
        throw new Error('Ed25519 checkpoint signing requires the local Veltrix daemon keystore.');
      }
      const res = await apiClient.post<LedgerCheckpoint>(
        `/api/v1/organizations/${orgId}/savings/ledger/checkpoints`
      );
      return res.data;
    },
  },

  // Data Ingestion & System Health
  ingestion: {
    listJobs: async (orgId?: string): Promise<IngestionJob[]> => {
      if (demoModeActive) {
        return DEMO_INGESTION_JOBS.map((job) => ({ ...job }));
      }
      const activeOrg = orgId || getActiveOrgId();
      const res = await apiClient.get<any[]>(`/api/v1/organizations/${activeOrg}/ingest/jobs`);
      return (res.data || []).map((job) => ({
        job_id: job.id || job.job_id,
        source_id: job.source_id || 'src-manual-upload',
        file_name: job.filename || job.file_name || 'unknown.csv',
        file_sha256: job.sha256 || job.file_sha256 || '',
        status: job.status || 'COMPLETED',
        records_processed: job.row_count ?? job.records_processed ?? 0,
        bytes_processed: job.byte_count ?? job.bytes_processed ?? 0,
        created_at: job.created_at || new Date().toISOString(),
        completed_at: job.completed_at || new Date().toISOString(),
      }));
    },
    uploadFile: async (file: File, orgId?: string): Promise<IngestionJob> => {
      if (demoModeActive) {
        throw new Error('FOCUS 1.2 file ingestion into DuckDB requires the local Veltrix daemon.');
      }
      const activeOrg = orgId || getActiveOrgId();
      const formData = new FormData();
      formData.append('file', file);
      const res = await apiClient.post<any>(
        `/api/v1/organizations/${activeOrg}/ingest/upload`,
        formData,
        {
          headers: { 'Content-Type': 'multipart/form-data' },
        }
      );
      const data = res.data;
      return {
        job_id: data.id || data.job_id,
        source_id: data.source_id || 'src-manual-upload',
        file_name: data.filename || file.name,
        file_sha256: data.sha256 || '',
        status: data.status || 'COMPLETED',
        records_processed: data.row_count ?? 0,
        bytes_processed: data.byte_count ?? file.size,
        created_at: data.created_at || new Date().toISOString(),
        completed_at: data.completed_at || new Date().toISOString(),
      };
    },
    getHealth: async (): Promise<{ status: string; is_alive: boolean; is_ready: boolean }> => {
      if (demoModeActive) {
        return { status: 'demo-preview', is_alive: false, is_ready: false };
      }
      const res = await apiClient.get<{ status: string; is_alive: boolean; is_ready: boolean }>('/healthz');
      return res.data;
    },
  },

  // Cloud Sources (MS-04)
  sources: {
    listAccounts: async (orgId: string): Promise<any[]> => {
      if (demoModeActive) {
        return [];
      }
      const res = await apiClient.get<any[]>(`/api/v1/organizations/${orgId}/sources`);
      return res.data;
    },
  },
};
