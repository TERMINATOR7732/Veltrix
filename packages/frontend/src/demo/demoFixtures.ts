import {
  BinPackingPlan,
  CanonicalResource,
  CostAnomaly,
  CounterfactualComputeResult,
  DailySpendPoint,
  FinancialBridge,
  IngestionJob,
  KPISummary,
  LedgerEvent,
  Organization,
  OrphanFinding,
  RightsizingRecommendation,
  SavingsVerification,
  ServiceSpendBreakdown,
  SessionContext,
  SpendForecast,
  User,
} from '../types';

/**
 * Deterministic, clearly fictional static demo fixtures for GitHub Pages preview.
 * All records are explicitly labeled as [DEMO] / demonstration fixtures.
 * Simulated or estimated demo savings are NEVER classified as verified or realized cash savings.
 */

export const DEMO_ORG: Organization = {
  id: '00000000-0000-0000-0000-000000000001',
  name: 'Acme Demo FinOps Corp [DEMO DATA]',
  slug: 'acme-demo-sandbox',
  base_currency: 'USD',
};

export const DEMO_USER: User = {
  id: 'demo-user-001',
  email: 'evaluator@demo.veltrix.local',
  display_name: 'Guest Operator (Demo Mode)',
  is_active: true,
};

export const DEMO_SESSION: SessionContext = {
  user: DEMO_USER,
  active_organization: DEMO_ORG,
  organizations: [DEMO_ORG],
  roles: ['DEMO_VIEWER'],
  permissions: ['read:demo'],
};

export const DEMO_KPI_SUMMARY: KPISummary = {
  mtd_spend_micros: 40_000_000_000, // $40,000.00 demo estate MTD spend
  forecasted_month_end_micros: 42_600_000_000, // $42,600.00 projected demo run-rate
  verified_cash_savings_micros: 0, // Strictly $0.00: demo scenarios are NOT verified realized savings
  cost_avoidance_micros: 0,
  synthetic_verified_cash_savings_micros: 1_480_000_000, // $1,480.00/mo illustrative simulated opportunity
  synthetic_cost_avoidance_micros: 320_000_000, // $320.00/mo illustrative orphan waste estimate
  mom_percentage_change: -8.4,
  open_anomalies_count: 2,
  active_recommendations_count: 5,
  currency: 'USD',
};

export const DEMO_DAILY_SPEND: DailySpendPoint[] = [
  { date: '2026-10-01', invoiced_spend_micros: 1_480_000_000, invoiced_spend: 1480, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-02', invoiced_spend_micros: 1_520_000_000, invoiced_spend: 1520, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-03', invoiced_spend_micros: 1_490_000_000, invoiced_spend: 1490, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-04', invoiced_spend_micros: 1_510_000_000, invoiced_spend: 1510, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-05', invoiced_spend_micros: 1_530_000_000, invoiced_spend: 1530, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-06', invoiced_spend_micros: 1_470_000_000, invoiced_spend: 1470, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-07', invoiced_spend_micros: 1_500_000_000, invoiced_spend: 1500, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-08', invoiced_spend_micros: 1_220_000_000, invoiced_spend: 1220, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-09', invoiced_spend_micros: 1_190_000_000, invoiced_spend: 1190, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-10', invoiced_spend_micros: 1_210_000_000, invoiced_spend: 1210, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-11', invoiced_spend_micros: 1_180_000_000, invoiced_spend: 1180, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-12', invoiced_spend_micros: 1_200_000_000, invoiced_spend: 1200, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-13', invoiced_spend_micros: 1_195_000_000, invoiced_spend: 1195, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
  { date: '2026-10-14', invoiced_spend_micros: 1_205_000_000, invoiced_spend: 1205, currency: 'USD', cost_basis: 'Effective Cost [DEMO]' },
];

export const DEMO_SERVICE_SPEND: ServiceSpendBreakdown[] = [
  {
    service_name: 'Demo Compute Virtual Servers [DEMO]',
    invoiced_spend_micros: 18_400_000_000,
    invoiced_spend: 18400,
    share_percent: 46.0,
  },
  {
    service_name: 'Demo Managed Kubernetes [DEMO]',
    invoiced_spend_micros: 11_200_000_000,
    invoiced_spend: 11200,
    share_percent: 28.0,
  },
  {
    service_name: 'Demo Block Storage Volumes [DEMO]',
    invoiced_spend_micros: 5_600_000_000,
    invoiced_spend: 5600,
    share_percent: 14.0,
  },
  {
    service_name: 'Demo Object Storage Lakehouse [DEMO]',
    invoiced_spend_micros: 3_200_000_000,
    invoiced_spend: 3200,
    share_percent: 8.0,
  },
  {
    service_name: 'Demo VPC Networking & Gateways [DEMO]',
    invoiced_spend_micros: 1_600_000_000,
    invoiced_spend: 1600,
    share_percent: 4.0,
  },
];

export const DEMO_ANOMALIES: CostAnomaly[] = [
  {
    anomaly_id: 'demo-anom-01',
    detected_date: '2026-10-13T08:15:00Z',
    service_name: 'Demo Compute Virtual Servers [DEMO]',
    expected_spend_micros: 480_000_000,
    actual_spend_micros: 790_000_000,
    z_score: 3.42,
    severity: 'HIGH',
    materiality_micros: 310_000_000,
    status: 'NEW',
    explanation:
      '[DEMO FIXTURE] Illustrative unscheduled compute scale-out in demo-us-south (sample spike scenario, non-production).',
  },
  {
    anomaly_id: 'demo-anom-02',
    detected_date: '2026-10-14T03:40:00Z',
    service_name: 'Demo Block Storage Volumes [DEMO]',
    expected_spend_micros: 160_000_000,
    actual_spend_micros: 255_000_000,
    z_score: 2.65,
    severity: 'MEDIUM',
    materiality_micros: 95_000_000,
    status: 'INVESTIGATING',
    explanation:
      '[DEMO FIXTURE] Illustrative orphaned snapshot retention following simulated staging teardown (sample scenario only).',
  },
];

export const DEMO_FORECAST: SpendForecast = {
  model_name: 'Gardner-McKenzie Damped-Trend (φ=0.95) [DEMO FIXTURE]',
  forecast_dates: [
    '2026-11-01',
    '2026-11-02',
    '2026-11-03',
    '2026-11-04',
    '2026-11-05',
    '2026-11-06',
    '2026-11-07',
    '2026-11-08',
    '2026-11-09',
    '2026-11-10',
    '2026-11-11',
    '2026-11-12',
    '2026-11-13',
    '2026-11-14',
  ],
  point_forecast_micros: [
    1_210_000_000, 1_214_000_000, 1_218_000_000, 1_221_000_000, 1_224_000_000, 1_227_000_000, 1_230_000_000,
    1_232_000_000, 1_235_000_000, 1_237_000_000, 1_239_000_000, 1_241_000_000, 1_243_000_000, 1_245_000_000,
  ],
  lower_80_micros: [
    1_150_000_000, 1_148_000_000, 1_146_000_000, 1_144_000_000, 1_142_000_000, 1_140_000_000, 1_138_000_000,
    1_136_000_000, 1_135_000_000, 1_133_000_000, 1_132_000_000, 1_130_000_000, 1_129_000_000, 1_128_000_000,
  ],
  upper_80_micros: [
    1_270_000_000, 1_280_000_000, 1_290_000_000, 1_298_000_000, 1_306_000_000, 1_314_000_000, 1_322_000_000,
    1_328_000_000, 1_335_000_000, 1_341_000_000, 1_346_000_000, 1_352_000_000, 1_357_000_000, 1_362_000_000,
  ],
  lower_95_micros: [
    1_115_000_000, 1_110_000_000, 1_105_000_000, 1_100_000_000, 1_096_000_000, 1_092_000_000, 1_088_000_000,
    1_084_000_000, 1_080_000_000, 1_077_000_000, 1_074_000_000, 1_071_000_000, 1_068_000_000, 1_065_000_000,
  ],
  upper_95_micros: [
    1_305_000_000, 1_318_000_000, 1_331_000_000, 1_342_000_000, 1_352_000_000, 1_362_000_000, 1_372_000_000,
    1_380_000_000, 1_390_000_000, 1_397_000_000, 1_404_000_000, 1_411_000_000, 1_418_000_000, 1_425_000_000,
  ],
};

export const DEMO_RESOURCES: CanonicalResource[] = [
  {
    resource_id: 'demo-res-vsi-01',
    crn: 'crn:v1:demo:public:is:demo-us-south:a/demo0001::instance:demo-res-vsi-01',
    resource_name: 'demo-app-api-node-01 [DEMO]',
    resource_type: 'VPC_VSI',
    service_name: 'Demo Compute Virtual Servers [DEMO]',
    region: 'demo-us-south',
    account_id: 'demo-acct-01',
    tags: { env: 'demo-sandbox', team: 'demo-platform', fixture: 'true' },
    is_orphaned: false,
    status: 'DEMO_SAMPLE',
  },
  {
    resource_id: 'demo-res-vsi-02',
    crn: 'crn:v1:demo:public:is:demo-eu-de:a/demo0001::instance:demo-res-vsi-02',
    resource_name: 'demo-batch-worker-02 [DEMO]',
    resource_type: 'VPC_VSI',
    service_name: 'Demo Compute Virtual Servers [DEMO]',
    region: 'demo-eu-de',
    account_id: 'demo-acct-01',
    tags: { env: 'demo-sandbox', workload: 'demo-etl', fixture: 'true' },
    is_orphaned: false,
    status: 'DEMO_SAMPLE',
  },
  {
    resource_id: 'demo-res-iks-01',
    crn: 'crn:v1:demo:public:containers-kubernetes:demo-us-south:a/demo0001::cluster:demo-res-iks-01',
    resource_name: 'demo-k8s-cluster-alpha [DEMO]',
    resource_type: 'KUBERNETES_CLUSTER',
    service_name: 'Demo Managed Kubernetes [DEMO]',
    region: 'demo-us-south',
    account_id: 'demo-acct-01',
    tags: { env: 'demo-sandbox', orchestrator: 'kubernetes', fixture: 'true' },
    is_orphaned: false,
    status: 'DEMO_SAMPLE',
  },
  {
    resource_id: 'demo-res-vol-01',
    crn: 'crn:v1:demo:public:is:demo-us-south:a/demo0001::volume:demo-res-vol-01',
    resource_name: 'demo-orphan-backup-vol-01 [DEMO]',
    resource_type: 'BLOCK_STORAGE',
    service_name: 'Demo Block Storage Volumes [DEMO]',
    region: 'demo-us-south',
    account_id: 'demo-acct-01',
    tags: { env: 'demo-sandbox', state: 'unattached', fixture: 'true' },
    is_orphaned: true,
    status: 'DEMO_ORPHAN',
  },
  {
    resource_id: 'demo-res-vol-02',
    crn: 'crn:v1:demo:public:is:demo-us-east:a/demo0001::volume:demo-res-vol-02',
    resource_name: 'demo-orphan-staging-vol-02 [DEMO]',
    resource_type: 'BLOCK_STORAGE',
    service_name: 'Demo Block Storage Volumes [DEMO]',
    region: 'demo-us-east',
    account_id: 'demo-acct-01',
    tags: { env: 'demo-sandbox', state: 'unattached', fixture: 'true' },
    is_orphaned: true,
    status: 'DEMO_ORPHAN',
  },
  {
    resource_id: 'demo-res-ip-01',
    crn: 'crn:v1:demo:public:is:demo-eu-de:a/demo0001::floating-ip:demo-res-ip-01',
    resource_name: 'demo-orphan-fip-01 [DEMO]',
    resource_type: 'FLOATING_IP',
    service_name: 'Demo VPC Networking & Gateways [DEMO]',
    region: 'demo-eu-de',
    account_id: 'demo-acct-01',
    tags: { env: 'demo-sandbox', state: 'unassociated', fixture: 'true' },
    is_orphaned: true,
    status: 'DEMO_ORPHAN',
  },
];

export const DEMO_ORPHANS: OrphanFinding[] = [
  {
    finding_id: 'demo-orph-01',
    resource_id: 'demo-res-vol-01',
    resource_name: 'demo-orphan-backup-vol-01 [DEMO]',
    resource_type: 'BLOCK_STORAGE',
    monthly_waste_micros: 185_000_000,
    days_orphaned: 42,
    reason: '[DEMO FIXTURE] Unattached sample block volume (1000 GiB Tier-3) with zero simulated I/O.',
  },
  {
    finding_id: 'demo-orph-02',
    resource_id: 'demo-res-vol-02',
    resource_name: 'demo-orphan-staging-vol-02 [DEMO]',
    resource_type: 'BLOCK_STORAGE',
    monthly_waste_micros: 95_000_000,
    days_orphaned: 28,
    reason: '[DEMO FIXTURE] Unattached sample staging volume retained after simulated teardown.',
  },
  {
    finding_id: 'demo-orph-03',
    resource_id: 'demo-res-ip-01',
    resource_name: 'demo-orphan-fip-01 [DEMO]',
    resource_type: 'FLOATING_IP',
    monthly_waste_micros: 40_000_000,
    days_orphaned: 19,
    reason: '[DEMO FIXTURE] Unassociated sample floating IP address in demo-eu-de.',
  },
];

export const DEMO_RECOMMENDATIONS: RightsizingRecommendation[] = [
  {
    recommendation_id: 'demo-rec-01',
    resource_id: 'demo-res-vsi-01',
    resource_name: 'demo-app-api-node-01 [DEMO]',
    resource_type: 'VPC_VSI',
    recommendation_class: 'REC_03_DOWNSIZE_COMPUTE',
    current_vcpus: 16,
    current_ram_gib: 64,
    proposed_vcpus: 8,
    proposed_ram_gib: 32,
    current_monthly_cost: 480,
    proposed_monthly_cost: 240,
    projected_monthly_savings_micros: 240_000_000,
    headroom_p99_percent: 42.5,
    status: 'GENERATED',
    confidence_score: 0.94,
    rationale:
      '[DEMO SCENARIO — UNVERIFIED] Simulated downsize from 16 to 8 vCPUs preserves >= 25% P99 headroom under sample load.',
  },
  {
    recommendation_id: 'demo-rec-02',
    resource_id: 'demo-res-vsi-02',
    resource_name: 'demo-batch-worker-02 [DEMO]',
    resource_type: 'VPC_VSI',
    recommendation_class: 'REC_03_DOWNSIZE_COMPUTE',
    current_vcpus: 32,
    current_ram_gib: 128,
    proposed_vcpus: 16,
    proposed_ram_gib: 64,
    current_monthly_cost: 640,
    proposed_monthly_cost: 320,
    projected_monthly_savings_micros: 320_000_000,
    headroom_p99_percent: 38.0,
    status: 'GENERATED',
    confidence_score: 0.91,
    rationale:
      '[DEMO SCENARIO — UNVERIFIED] Simulated batch profile reduction from 32 to 16 vCPUs with 38.0% headroom margin.',
  },
  {
    recommendation_id: 'demo-rec-03',
    resource_id: 'demo-res-iks-01',
    resource_name: 'demo-k8s-cluster-alpha [DEMO]',
    resource_type: 'KUBERNETES_CLUSTER',
    recommendation_class: 'REC_07_PACK_CONTAINERS',
    current_vcpus: 96,
    current_ram_gib: 384,
    proposed_vcpus: 64,
    proposed_ram_gib: 256,
    current_monthly_cost: 1920,
    proposed_monthly_cost: 1280,
    projected_monthly_savings_micros: 640_000_000,
    headroom_p99_percent: 31.2,
    status: 'GENERATED',
    confidence_score: 0.89,
    rationale:
      '[DEMO SCENARIO — UNVERIFIED] Simulated BFD-Lex node consolidation from 6 to 4 demo worker nodes.',
  },
  {
    recommendation_id: 'demo-rec-04',
    resource_id: 'demo-res-vol-01',
    resource_name: 'demo-orphan-backup-vol-01 [DEMO]',
    resource_type: 'BLOCK_STORAGE',
    recommendation_class: 'REC_01_DELETE_UNATTACHED_STORAGE',
    current_monthly_cost: 185,
    proposed_monthly_cost: 0,
    projected_monthly_savings_micros: 185_000_000,
    headroom_p99_percent: 100.0,
    status: 'GENERATED',
    confidence_score: 0.99,
    rationale:
      '[DEMO SCENARIO — UNVERIFIED] Sample unattached block volume deletion candidate (read-only demo preview).',
  },
  {
    recommendation_id: 'demo-rec-05',
    resource_id: 'demo-res-vol-02',
    resource_name: 'demo-orphan-staging-vol-02 [DEMO]',
    resource_type: 'BLOCK_STORAGE',
    recommendation_class: 'REC_01_DELETE_UNATTACHED_STORAGE',
    current_monthly_cost: 95,
    proposed_monthly_cost: 0,
    projected_monthly_savings_micros: 95_000_000,
    headroom_p99_percent: 100.0,
    status: 'GENERATED',
    confidence_score: 0.98,
    rationale:
      '[DEMO SCENARIO — UNVERIFIED] Sample unattached staging volume deletion candidate (read-only demo preview).',
  },
];

export const DEMO_VERIFICATIONS: SavingsVerification[] = [
  {
    id: 'demo-verif-001',
    organization_id: DEMO_ORG.id,
    recommendation_id: 'demo-rec-01',
    verification_status: 'PROVISIONAL',
    evidence_grade: 'G-05',
    savings_classification: 'SIMULATED',
    primary_attribution_method: 'DEMO_STATIC_FIXTURE (LOCAL DAEMON REQUIRED FOR SCM)',
    currency: 'USD',
    counterfactual_spend_micros: 480_000_000,
    observed_spend_micros: 240_000_000,
    gross_efficiency_savings_micros: 240_000_000,
    verified_cash_savings_micros: 0,
    cost_avoidance_micros: 0,
    economic_roi_12m_percent: 0,
    all_guardrails_passed: false,
    manifest_sha256: 'demo000000000000000000000000000000000000000000000000000000000001',
    is_synthetic: true,
    created_at: '2026-10-14T12:00:00Z',
  },
  {
    id: 'demo-verif-002',
    organization_id: DEMO_ORG.id,
    recommendation_id: 'demo-rec-03',
    verification_status: 'INSUFFICIENT_EVIDENCE',
    evidence_grade: 'G-06',
    savings_classification: 'ESTIMATED',
    primary_attribution_method: 'DEMO_STATIC_FIXTURE (DONOR POOL J < 19)',
    currency: 'USD',
    counterfactual_spend_micros: 1_920_000_000,
    observed_spend_micros: 1_280_000_000,
    gross_efficiency_savings_micros: 640_000_000,
    verified_cash_savings_micros: 0,
    cost_avoidance_micros: 0,
    economic_roi_12m_percent: 0,
    all_guardrails_passed: false,
    manifest_sha256: 'demo000000000000000000000000000000000000000000000000000000000002',
    is_synthetic: true,
    created_at: '2026-10-14T12:30:00Z',
  },
];

export const DEMO_BRIDGES: Record<string, FinancialBridge> = {
  'demo-verif-001': {
    baseline_spend_micros: 480_000_000,
    workload_volume_variance_micros: 0,
    workload_mix_variance_micros: 0,
    vendor_rate_variance_micros: 0,
    fx_variance_micros: 0,
    commitment_lock_variance_micros: 0,
    vendor_credits_variance_micros: 0,
    statutory_taxes_variance_micros: 0,
    support_charges_variance_micros: 0,
    shared_transit_variance_micros: 0,
    persistent_storage_variance_micros: 0,
    persistent_ip_variance_micros: 0,
    migration_overlap_variance_micros: 0,
    implementation_cost_variance_micros: 0,
    restated_billing_variance_micros: 0,
    attributed_efficiency_savings_micros: 240_000_000,
    final_observed_spend_micros: 240_000_000,
    reconciliation_remainder_micros: 0,
    is_fully_conserved: true,
    payback_period_months: 0,
    economic_roi_12m_percent: 0,
    roi_status_text: 'Simulated Demo Preview (Not Realized Cash)',
  },
  'demo-verif-002': {
    baseline_spend_micros: 1_920_000_000,
    workload_volume_variance_micros: 0,
    workload_mix_variance_micros: 0,
    vendor_rate_variance_micros: 0,
    fx_variance_micros: 0,
    commitment_lock_variance_micros: 0,
    vendor_credits_variance_micros: 0,
    statutory_taxes_variance_micros: 0,
    support_charges_variance_micros: 0,
    shared_transit_variance_micros: 0,
    persistent_storage_variance_micros: 0,
    persistent_ip_variance_micros: 0,
    migration_overlap_variance_micros: 0,
    implementation_cost_variance_micros: 0,
    restated_billing_variance_micros: 0,
    attributed_efficiency_savings_micros: 640_000_000,
    final_observed_spend_micros: 1_280_000_000,
    reconciliation_remainder_micros: 0,
    is_fully_conserved: true,
    payback_period_months: 0,
    economic_roi_12m_percent: 0,
    roi_status_text: 'Simulated Demo Preview (Not Realized Cash)',
  },
};

export const DEMO_LEDGER_EVENTS: LedgerEvent[] = [
  {
    ledger_sequence: 1,
    organization_id: DEMO_ORG.id,
    event_id: 'demo-evt-001',
    event_type: 'DEMO_FIXTURE_INITIALIZED',
    related_recommendation_id: 'demo-rec-01',
    occurred_at_utc: '2026-10-14T11:00:00Z',
    canonical_payload_hash: 'demo1111aaaa2222bbbb3333cccc4444dddd5555eeee6666ffff777788889999',
    previous_event_hash: '0000000000000000000000000000000000000000000000000000000000000000',
    current_event_hash: 'demoaaaa1111bbbb2222cccc3333dddd4444eeee5555ffff6666777788889999',
    hash_algorithm: 'SHA-256 (DEMO)',
    is_synthetic: true,
  },
  {
    ledger_sequence: 2,
    organization_id: DEMO_ORG.id,
    event_id: 'demo-evt-002',
    event_type: 'DEMO_SIMULATION_PREVIEW',
    related_verification_id: 'demo-verif-001',
    related_recommendation_id: 'demo-rec-01',
    occurred_at_utc: '2026-10-14T12:00:00Z',
    canonical_payload_hash: 'demo2222aaaa3333bbbb4444cccc5555dddd6666eeee7777ffff888899990000',
    previous_event_hash: 'demoaaaa1111bbbb2222cccc3333dddd4444eeee5555ffff6666777788889999',
    current_event_hash: 'demobbbb2222cccc3333dddd4444eeee5555ffff666677778888999900001111',
    hash_algorithm: 'SHA-256 (DEMO)',
    is_synthetic: true,
  },
  {
    ledger_sequence: 3,
    organization_id: DEMO_ORG.id,
    event_id: 'demo-evt-003',
    event_type: 'DEMO_PROVISIONAL_CLAIM',
    related_verification_id: 'demo-verif-002',
    related_recommendation_id: 'demo-rec-03',
    occurred_at_utc: '2026-10-14T12:30:00Z',
    canonical_payload_hash: 'demo3333aaaa4444bbbb5555cccc6666dddd7777eeee8888ffff999900001111',
    previous_event_hash: 'demobbbb2222cccc3333dddd4444eeee5555ffff666677778888999900001111',
    current_event_hash: 'democccc3333dddd4444eeee5555ffff6666777788889999000011112222aaaa',
    hash_algorithm: 'SHA-256 (DEMO)',
    is_synthetic: true,
  },
];

export const DEMO_INGESTION_JOBS: IngestionJob[] = [
  {
    job_id: 'demo-job-001',
    source_id: 'demo-src-static',
    file_name: 'demo_fictional_focus_1_2_sample.csv [DEMO]',
    file_sha256: 'demo0000focus12sample0000000000000000000000000000000000000000001',
    status: 'COMPLETED',
    records_processed: 1420,
    bytes_processed: 384200,
    created_at: '2026-10-14T10:00:00Z',
    completed_at: '2026-10-14T10:00:04Z',
  },
];

export function computeDemoCounterfactual(payload: Record<string, unknown>): CounterfactualComputeResult {
  const currentVcpus = Number(payload.current_vcpus ?? 16);
  const currentRam = Number(payload.current_ram_gib ?? 64);
  const proposedVcpus = Math.max(1, Number(payload.proposed_vcpus ?? 8));
  const proposedRam = Math.max(1, Number(payload.proposed_ram_gib ?? 32));
  const surgeMultiplier = Number(payload.surge_multiplier ?? 1.2);
  const currentMonthlyCost = Number(payload.current_monthly_cost ?? 480);
  const proposedMonthlyCost = Number(payload.proposed_monthly_cost ?? 240);

  const cpuDemandPeak = 0.42 * currentVcpus * surgeMultiplier;
  const ramDemandPeak = 0.54 * currentRam * surgeMultiplier;
  const simCpuPeak = cpuDemandPeak / proposedVcpus;
  const simRamPeak = ramDemandPeak / proposedRam;
  const bottleneckPeak = Math.max(simCpuPeak, simRamPeak);
  const p99Headroom = Math.round(Math.max(-50, (1.0 - bottleneckPeak) * 100) * 10) / 10;
  const oomViolation = simRamPeak > 1.0;
  const isSafe = !oomViolation && bottleneckPeak <= 1.0 && p99Headroom >= 25.0;
  const savings = Math.max(0, currentMonthlyCost - proposedMonthlyCost);

  return {
    scenario_id: String(payload.scenario_id || 'demo-scen-whatif'),
    resource_id: String(payload.resource_id || 'demo-res-vsi-01'),
    current_monthly_cost: currentMonthlyCost,
    projected_monthly_cost: proposedMonthlyCost,
    proposed_monthly_cost: proposedMonthlyCost,
    projected_monthly_savings: savings,
    p99_headroom_percent: Math.max(0, p99Headroom),
    saturation_probability: p99Headroom > 25 ? 0.0004 : 0.082,
    oom_violation: oomViolation,
    safety_grade: isSafe ? 'SAFE' : p99Headroom > 0 && !oomViolation ? 'CAUTION' : 'UNSAFE',
    simulated_peak: bottleneckPeak,
    sha256_manifest: 'demo0000counterfactual000000000000000000000000000000000000000000',
  };
}

export function computeDemoBinPacking(payload: Record<string, unknown>): BinPackingPlan {
  const initialCount = Array.isArray(payload.nodes) ? payload.nodes.length : 6;
  const optimizedCount = Math.max(2, Math.ceil(initialCount * 0.6));
  const removableCount = Math.max(0, initialCount - optimizedCount);
  const removableIds = Array.from({ length: removableCount }).map(
    (_, i) => `demo-node-${initialCount - i}`
  );

  return {
    cluster_id: String(payload.cluster_id || 'demo-iks-cluster-alpha'),
    initial_worker_nodes: initialCount,
    optimized_worker_nodes: optimizedCount,
    removable_node_ids: removableIds,
    monthly_savings: removableCount * 320.0,
  };
}
