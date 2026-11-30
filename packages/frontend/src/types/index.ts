/**
 * Authoritative TypeScript Data Contracts for Veltrix Workstation.
 * Strictly reflects backend Pydantic models from MS-01 through MS-09.
 */

// --- Authentication & Multi-Tenancy ---

export interface User {
  id: string;
  email: string;
  display_name: string;
  is_active: boolean;
}

export interface Organization {
  id: string;
  name: string;
  slug: string;
  base_currency: string;
  created_at?: string;
}

export interface SessionContext {
  user: User;
  active_organization: Organization;
  organizations: Organization[];
  roles: string[];
  permissions: string[];
}

export interface LoginResponse {
  session_token: string;
  role?: string;
  permissions?: string[];
  user: {
    id: string;
    email: string;
    full_name?: string;
    display_name?: string;
    is_platform_admin?: boolean;
    is_active?: boolean;
    roles?: string[];
  };
  active_organization?: {
    id: string;
    name: string;
    slug: string;
    default_currency?: string;
    base_currency?: string;
    status?: string;
  };
  organization?: Organization;
}

// --- Analytics & Financial Intelligence (MS-05 / MS-06) ---

export interface DailySpendPoint {
  date: string;
  invoiced_spend_micros: number;
  invoiced_spend: number;
  currency: string;
  cost_basis: string;
}

export interface ServiceSpendBreakdown {
  service_name: string;
  invoiced_spend_micros: number;
  invoiced_spend: number;
  share_percent: number;
}

export type AnomalySeverity = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
export type AnomalyStatus = 'NEW' | 'INVESTIGATING' | 'CONFIRMED' | 'DISMISSED' | 'RESOLVED';

export interface CostAnomaly {
  anomaly_id: string;
  detected_date: string;
  service_name: string;
  expected_spend_micros: number;
  actual_spend_micros: number;
  z_score: number;
  severity: AnomalySeverity;
  materiality_micros: number;
  status: AnomalyStatus;
  explanation: string;
}

export interface SpendForecast {
  model_name: string;
  forecast_dates: string[];
  point_forecast_micros: number[];
  lower_80_micros: number[];
  upper_80_micros: number[];
  lower_95_micros: number[];
  upper_95_micros: number[];
}

export interface KPISummary {
  mtd_spend_micros: number;
  forecasted_month_end_micros: number;
  verified_cash_savings_micros: number;
  cost_avoidance_micros: number;
  synthetic_verified_cash_savings_micros?: number;
  synthetic_cost_avoidance_micros?: number;
  mom_percentage_change?: number | null;
  open_anomalies_count?: number | null;
  active_recommendations_count?: number | null;
  currency: string;
}

// --- Resource Intelligence & Rightsizing (MS-07) ---

export type ResourceType =
  | 'VPC_VSI'
  | 'BARE_METAL'
  | 'BLOCK_STORAGE'
  | 'OBJECT_STORAGE'
  | 'FLOATING_IP'
  | 'LOAD_BALANCER'
  | 'KUBERNETES_CLUSTER';

export interface CanonicalResource {
  resource_id: string;
  crn: string;
  resource_name: string;
  resource_type: ResourceType;
  service_name: string;
  region: string;
  account_id: string;
  tags: Record<string, string>;
  is_orphaned: boolean;
  status: string;
}

export interface UtilizationProfile {
  resource_id: string;
  cpu_p99: number;
  cpu_peak: number;
  cpu_median: number;
  memory_working_set_gib?: number;
  memory_telemetry_verified: boolean;
  storage_iops_utilization?: number;
  is_bursty: boolean;
}

export type RecommendationClass =
  | 'REC_01_DELETE_UNATTACHED_STORAGE'
  | 'REC_02_RELEASE_UNASSOCIATED_IP'
  | 'REC_03_DOWNSIZE_COMPUTE'
  | 'REC_04_UPSIZE_COMPUTE_LATENCY'
  | 'REC_05_RETIER_STORAGE'
  | 'REC_06_CONSOLIDATE_VPC'
  | 'REC_07_PACK_CONTAINERS'
  | 'REC_08_SCHEDULE_AUTOSLEEP'
  | 'REC_09_PURGE_OBSOLETE_SNAPSHOTS'
  | 'REC_10_EXCHANGE_COMMITMENT';

export type RecommendationStatus = 'GENERATED' | 'APPROVED' | 'EXECUTING' | 'VERIFIED' | 'REJECTED' | 'ROLLED_BACK';

export interface RightsizingRecommendation {
  recommendation_id: string;
  resource_id: string;
  resource_name: string;
  resource_type: ResourceType;
  recommendation_class: RecommendationClass;
  current_vcpus?: number;
  current_ram_gib?: number;
  proposed_vcpus?: number;
  proposed_ram_gib?: number;
  current_monthly_cost: number;
  proposed_monthly_cost: number;
  projected_monthly_savings_micros: number;
  headroom_p99_percent: number;
  status: RecommendationStatus;
  confidence_score: number;
  rationale: string;
}

export interface OrphanFinding {
  finding_id: string;
  resource_id: string;
  resource_name: string;
  resource_type: ResourceType;
  monthly_waste_micros: number;
  days_orphaned: number;
  reason: string;
}

// --- Counterfactual Simulation & Bin Packing (MS-08) ---

export interface SimulationScenario {
  id: string;
  organization_id: string;
  name: string;
  scenario_type: string;
  target_resource_ids: string[];
  parameters: Record<string, unknown>;
  created_at: string;
  evidence_sha256?: string;
}

export interface CounterfactualComputeResult {
  scenario_id: string;
  resource_id: string;
  current_monthly_cost: number;
  projected_monthly_cost: number;
  proposed_monthly_cost?: number;
  projected_monthly_savings: number;
  p99_headroom_percent: number;
  saturation_probability: number | string;
  oom_violation: boolean;
  safety_grade: 'SAFE' | 'CAUTION' | 'UNSAFE';
  simulated_peak?: number;
  sha256_manifest?: string;
}

export interface WorkerNode {
  node_id: string;
  zone: string;
  capacity_vcpus: number;
  capacity_ram_gib: number;
  monthly_cost: number;
}

export interface PodRequest {
  pod_id: string;
  required_vcpus: number;
  required_ram_gib: number;
  zone_affinity?: string;
}

export interface BinPackingPlan {
  cluster_id: string;
  initial_worker_nodes: number;
  optimized_worker_nodes: number;
  removable_node_ids: string[];
  monthly_savings: number;
}

// --- Scientific Savings Verification & Cryptographic Ledger (MS-09) ---

export type VerificationStatus =
  | 'VERIFIED'
  | 'VERIFIED_WITH_LIMITATIONS'
  | 'PROVISIONAL'
  | 'INSUFFICIENT_EVIDENCE'
  | 'FAILED'
  | 'NEGATIVE_OUTCOME';
export type EvidenceGrade = 'G-01' | 'G-02' | 'G-03' | 'G-04' | 'G-05' | 'G-06';
export type SavingsClassification = 'SIMULATED' | 'ESTIMATED' | 'VERIFIED' | 'REALIZED';

export interface SavingsVerification {
  id: string;
  organization_id: string;
  recommendation_id: string;
  verification_status: VerificationStatus;
  evidence_grade: EvidenceGrade;
  savings_classification: SavingsClassification;
  primary_attribution_method: string;
  currency: string;
  counterfactual_spend_micros: number;
  observed_spend_micros: number;
  gross_efficiency_savings_micros: number;
  verified_cash_savings_micros: number;
  cost_avoidance_micros: number;
  payback_period_months?: number;
  economic_roi_12m_percent: number;
  all_guardrails_passed: boolean;
  manifest_sha256: string;
  is_synthetic?: boolean;
  created_at: string;
}

export interface FinancialBridge {
  baseline_spend_micros: number;
  workload_volume_variance_micros: number;
  workload_mix_variance_micros: number;
  vendor_rate_variance_micros: number;
  fx_variance_micros: number;
  commitment_lock_variance_micros: number;
  vendor_credits_variance_micros: number;
  statutory_taxes_variance_micros: number;
  support_charges_variance_micros: number;
  shared_transit_variance_micros: number;
  persistent_storage_variance_micros: number;
  persistent_ip_variance_micros: number;
  migration_overlap_variance_micros: number;
  implementation_cost_variance_micros: number;
  restated_billing_variance_micros: number;
  attributed_efficiency_savings_micros: number;
  final_observed_spend_micros: number;
  reconciliation_remainder_micros: number;
  is_fully_conserved: boolean;
  payback_period_months?: number | null;
  economic_roi_12m_percent?: number | null;
  roi_status_text?: string;
}

export interface LedgerEvent {
  ledger_sequence: number;
  organization_id: string;
  event_id: string;
  event_type: string;
  related_verification_id?: string | null;
  related_recommendation_id?: string | null;
  occurred_at_utc: string;
  canonical_payload_hash: string;
  previous_event_hash: string;
  current_event_hash: string;
  hash_algorithm: string;
  is_synthetic?: boolean;
}

export interface LedgerReplayAuditResult {
  organization_id: string;
  events_audited: number;
  is_continuous: boolean;
  head_sequence: number;
  head_event_hash: string;
  tamper_detected: boolean;
  error_code?: string | null;
  error_message?: string | null;
}

export interface LedgerCheckpoint {
  id: string;
  organization_id: string;
  checkpoint_sequence: number;
  up_to_ledger_sequence: number;
  root_ledger_hash: string;
  event_count: number;
  cumulative_verified_cash_micros: number;
  cumulative_cost_avoidance_micros: number;
  checkpoint_manifest_sha256: string;
  detached_signature_b64?: string | null;
  public_key_b64?: string | null;
}

// --- Data Ingestion Jobs (MS-03 / MS-04) ---

export interface IngestionJob {
  job_id: string;
  source_id: string;
  file_name: string;
  file_sha256: string;
  status: 'QUEUED' | 'RUNNING' | 'COMPLETED' | 'FAILED';
  records_processed: number;
  bytes_processed: number;
  created_at: string;
  completed_at?: string;
  error_message?: string;
}
