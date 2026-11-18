-- Migration: 004_ms06_financial_intelligence.sql
-- Subsystem: Cost Allocation, CUSUM Anomalies & Forecasting State
-- Milestone: MS-06

-- 1. Cost Allocation Rules (Rule Definitions & Versioning)
CREATE TABLE IF NOT EXISTS allocation_rules (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL DEFAULT 1,
    name TEXT NOT NULL,
    rule_type TEXT NOT NULL,
    filter_predicates TEXT NOT NULL,
    target_distribution_matrix TEXT NOT NULL,
    effective_start_date TEXT NOT NULL,
    effective_end_date TEXT,
    created_by_user_id TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_alloc_rules_org ON allocation_rules(organization_id);

-- 2. Cost Allocation Runs (Executed Allocation Runs & Conservation Audits)
CREATE TABLE IF NOT EXISTS allocation_runs (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    rule_id TEXT NOT NULL REFERENCES allocation_rules(id) ON DELETE CASCADE,
    rule_version_number INTEGER NOT NULL,
    billing_period TEXT NOT NULL,
    total_source_cost TEXT NOT NULL,
    total_allocated_cost TEXT NOT NULL,
    unallocated_residual TEXT NOT NULL,
    is_conserved INTEGER NOT NULL DEFAULT 1,
    run_status TEXT NOT NULL,
    report_json TEXT NOT NULL,
    executed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_alloc_runs_org ON allocation_runs(organization_id);
CREATE INDEX IF NOT EXISTS idx_alloc_runs_rule ON allocation_runs(rule_id);
CREATE INDEX IF NOT EXISTS idx_alloc_runs_period ON allocation_runs(organization_id, billing_period);

-- 3. Cost Anomalies (CUSUM Drift & Cost Spike Detections)
CREATE TABLE IF NOT EXISTS cost_anomalies (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    detected_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    anomaly_date TEXT NOT NULL,
    dimension_name TEXT NOT NULL,
    dimension_value TEXT NOT NULL,
    actual_cost TEXT NOT NULL,
    expected_cost TEXT NOT NULL,
    cost_delta TEXT NOT NULL,
    deviation_score REAL NOT NULL,
    threshold REAL NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'NEW',
    evidence_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_anomalies_org ON cost_anomalies(organization_id);
CREATE INDEX IF NOT EXISTS idx_anomalies_date ON cost_anomalies(organization_id, anomaly_date);
CREATE INDEX IF NOT EXISTS idx_anomalies_status ON cost_anomalies(organization_id, status);

-- 4. Cost Forecast Runs (Historical Forecast Ledger & Manifests)
CREATE TABLE IF NOT EXISTS cost_forecasts (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    generated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    horizon_days INTEGER NOT NULL,
    cost_basis TEXT NOT NULL DEFAULT 'EFFECTIVE',
    winning_model TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'STATUS_SUFFICIENT',
    wape REAL,
    mase REAL,
    point_forecast TEXT NOT NULL,
    lower_band_80 TEXT,
    upper_band_80 TEXT,
    lower_band_95 TEXT,
    upper_band_95 TEXT,
    burn_rate_eom TEXT,
    model_manifest_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_forecasts_org ON cost_forecasts(organization_id);
