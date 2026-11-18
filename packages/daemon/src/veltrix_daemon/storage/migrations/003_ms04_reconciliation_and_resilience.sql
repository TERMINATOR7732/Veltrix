-- Migration: 003_ms04_reconciliation_and_resilience.sql
-- Subsystem: Billing Periods, Reconciliation Reports & Ingestion Checkpoints
-- Milestone: MS-04

-- 1. Billing Periods & Closed-Period Governance (ADR-009 / ADR-011)
CREATE TABLE IF NOT EXISTS billing_periods (
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    period_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    closed_at TIMESTAMP,
    closed_by TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (organization_id, period_key)
);

CREATE INDEX IF NOT EXISTS idx_billing_periods_org ON billing_periods(organization_id);

-- 2. Reconciliation Reports (Delta Manifests Between Import Versions)
CREATE TABLE IF NOT EXISTS reconciliation_reports (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    base_import_id TEXT NOT NULL REFERENCES billing_imports(id) ON DELETE CASCADE,
    restated_import_id TEXT NOT NULL REFERENCES billing_imports(id) ON DELETE CASCADE,
    billing_period TEXT NOT NULL,
    new_records_count INTEGER NOT NULL DEFAULT 0,
    removed_records_count INTEGER NOT NULL DEFAULT 0,
    changed_records_count INTEGER NOT NULL DEFAULT 0,
    unchanged_records_count INTEGER NOT NULL DEFAULT 0,
    total_base_cost TEXT NOT NULL,
    total_restated_cost TEXT NOT NULL,
    net_cost_delta TEXT NOT NULL,
    is_conserved INTEGER NOT NULL DEFAULT 1,
    report_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_recon_reports_org ON reconciliation_reports(organization_id);
CREATE INDEX IF NOT EXISTS idx_recon_reports_period ON reconciliation_reports(organization_id, billing_period);

-- 3. Ingestion Checkpoints (For Resilient Streaming & Pagination Recovery)
CREATE TABLE IF NOT EXISTS ingestion_checkpoints (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    import_id TEXT NOT NULL REFERENCES billing_imports(id) ON DELETE CASCADE,
    cursor TEXT,
    page_index INTEGER NOT NULL DEFAULT 0,
    records_processed INTEGER NOT NULL DEFAULT 0,
    state_data TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_checkpoints_import ON ingestion_checkpoints(import_id);
CREATE INDEX IF NOT EXISTS idx_checkpoints_org ON ingestion_checkpoints(organization_id);
