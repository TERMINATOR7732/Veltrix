-- Migration: 007_ms09_savings_verification_and_ledger.sql
-- Subsystem: Scientific Savings Verification & Cryptographic Ledger
-- Milestone: MS-09

-- 1. Immutable Savings Baselines
CREATE TABLE IF NOT EXISTS savings_baselines (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    recommendation_id TEXT REFERENCES rightsizing_recommendations(id) ON DELETE SET NULL,
    target_resource_crn TEXT NOT NULL,
    workload_class TEXT NOT NULL,
    baseline_status TEXT NOT NULL DEFAULT 'ACCUMULATING',
    current_version INTEGER NOT NULL DEFAULT 1,
    frozen_at TIMESTAMP,
    evidence_manifest_sha256 TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_baseline_rec UNIQUE(organization_id, recommendation_id)
);

CREATE INDEX IF NOT EXISTS idx_baselines_org ON savings_baselines(organization_id);
CREATE INDEX IF NOT EXISTS idx_baselines_crn ON savings_baselines(organization_id, target_resource_crn);
CREATE INDEX IF NOT EXISTS idx_baselines_status ON savings_baselines(organization_id, baseline_status);

-- 2. Baseline Versions (Immutable historical observation snapshots)
CREATE TABLE IF NOT EXISTS baseline_versions (
    id TEXT PRIMARY KEY,
    baseline_id TEXT NOT NULL REFERENCES savings_baselines(id) ON DELETE CASCADE,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL,
    window_start_utc TIMESTAMP NOT NULL,
    window_end_utc TIMESTAMP NOT NULL,
    total_observation_hours INTEGER NOT NULL,
    cost_basis TEXT NOT NULL DEFAULT 'EFFECTIVE_COST',
    native_currency TEXT NOT NULL DEFAULT 'USD',
    mean_hourly_cost_micros INTEGER NOT NULL,
    peak_hourly_cost_micros INTEGER NOT NULL,
    version_hash_sha256 TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_baseline_version UNIQUE(baseline_id, version_number)
);

CREATE INDEX IF NOT EXISTS idx_baseline_versions_lookup ON baseline_versions(baseline_id, version_number);
CREATE INDEX IF NOT EXISTS idx_baseline_versions_org ON baseline_versions(organization_id);

-- 3. Optimization Implementation Events (Audit proof of configuration changes)
CREATE TABLE IF NOT EXISTS optimization_implementation_events (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    recommendation_id TEXT REFERENCES rightsizing_recommendations(id) ON DELETE SET NULL,
    target_resource_crn TEXT NOT NULL,
    implementation_state TEXT NOT NULL DEFAULT 'CONFIRMED',
    detected_at_utc TIMESTAMP NOT NULL,
    pre_change_config_snapshot TEXT NOT NULL DEFAULT '{}',
    post_change_config_snapshot TEXT NOT NULL DEFAULT '{}',
    pre_change_config_hash TEXT NOT NULL,
    post_change_config_hash TEXT NOT NULL,
    evidence_package_sha256 TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_impl_events_org ON optimization_implementation_events(organization_id);
CREATE INDEX IF NOT EXISTS idx_impl_events_crn ON optimization_implementation_events(organization_id, target_resource_crn);

-- 4. Savings Verifications (Econometric attribution certificates)
CREATE TABLE IF NOT EXISTS savings_verifications (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    recommendation_id TEXT REFERENCES rightsizing_recommendations(id) ON DELETE SET NULL,
    implementation_event_id TEXT REFERENCES optimization_implementation_events(id) ON DELETE SET NULL,
    baseline_version_id TEXT REFERENCES baseline_versions(id) ON DELETE SET NULL,
    verification_status TEXT NOT NULL,
    evidence_grade TEXT NOT NULL,
    savings_classification TEXT NOT NULL DEFAULT 'VERIFIED',
    primary_attribution_method TEXT NOT NULL,
    observation_period_start TIMESTAMP NOT NULL,
    observation_period_end TIMESTAMP NOT NULL,
    observation_hours INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    counterfactual_spend_micros INTEGER NOT NULL,
    observed_spend_micros INTEGER NOT NULL,
    gross_efficiency_savings_micros INTEGER NOT NULL,
    verified_cash_savings_micros INTEGER NOT NULL,
    cost_avoidance_micros INTEGER NOT NULL DEFAULT 0,
    commitment_protected_savings_micros INTEGER NOT NULL DEFAULT 0,
    implementation_cost_micros INTEGER NOT NULL DEFAULT 0,
    payback_period_months REAL,
    economic_roi_12m_percent REAL,
    all_guardrails_passed INTEGER NOT NULL DEFAULT 1,
    econometric_diagnostics TEXT NOT NULL DEFAULT '{}',
    manifest_sha256 TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_verification_rec UNIQUE(organization_id, recommendation_id)
);

CREATE INDEX IF NOT EXISTS idx_verif_org ON savings_verifications(organization_id);
CREATE INDEX IF NOT EXISTS idx_verif_status ON savings_verifications(organization_id, verification_status);
CREATE INDEX IF NOT EXISTS idx_verif_grade ON savings_verifications(organization_id, evidence_grade);

-- 5. 16-Component Financial Reconciliation Bridges
CREATE TABLE IF NOT EXISTS financial_bridges (
    id TEXT PRIMARY KEY,
    verification_id TEXT NOT NULL REFERENCES savings_verifications(id) ON DELETE CASCADE,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    baseline_spend_micros INTEGER NOT NULL,
    workload_volume_variance_micros INTEGER NOT NULL DEFAULT 0,
    workload_mix_variance_micros INTEGER NOT NULL DEFAULT 0,
    vendor_rate_variance_micros INTEGER NOT NULL DEFAULT 0,
    fx_variance_micros INTEGER NOT NULL DEFAULT 0,
    commitment_lock_variance_micros INTEGER NOT NULL DEFAULT 0,
    vendor_credits_variance_micros INTEGER NOT NULL DEFAULT 0,
    statutory_taxes_variance_micros INTEGER NOT NULL DEFAULT 0,
    support_charges_variance_micros INTEGER NOT NULL DEFAULT 0,
    shared_transit_variance_micros INTEGER NOT NULL DEFAULT 0,
    persistent_storage_variance_micros INTEGER NOT NULL DEFAULT 0,
    persistent_ip_variance_micros INTEGER NOT NULL DEFAULT 0,
    migration_overlap_variance_micros INTEGER NOT NULL DEFAULT 0,
    implementation_cost_variance_micros INTEGER NOT NULL DEFAULT 0,
    restated_billing_variance_micros INTEGER NOT NULL DEFAULT 0,
    attributed_efficiency_savings_micros INTEGER NOT NULL,
    final_observed_spend_micros INTEGER NOT NULL,
    reconciliation_remainder_micros INTEGER NOT NULL DEFAULT 0,
    is_fully_conserved INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_bridge_verif ON financial_bridges(verification_id);
CREATE INDEX IF NOT EXISTS idx_bridge_org ON financial_bridges(organization_id);

-- 6. Append-Only Cryptographic Savings Ledger Events
CREATE TABLE IF NOT EXISTS savings_ledger_events (
    ledger_sequence INTEGER NOT NULL,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    event_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    related_verification_id TEXT REFERENCES savings_verifications(id) ON DELETE SET NULL,
    related_recommendation_id TEXT REFERENCES rightsizing_recommendations(id) ON DELETE SET NULL,
    occurred_at_utc TIMESTAMP NOT NULL,
    canonical_payload_json TEXT NOT NULL,
    canonical_payload_hash TEXT NOT NULL,
    previous_event_hash TEXT NOT NULL,
    current_event_hash TEXT NOT NULL,
    hash_algorithm TEXT NOT NULL DEFAULT 'SHA-256',
    canonicalization_version TEXT NOT NULL DEFAULT 'VELTRIX-JCS-1.0',
    appended_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (organization_id, ledger_sequence),
    CONSTRAINT uq_ledger_event_id UNIQUE(organization_id, event_id)
);

CREATE INDEX IF NOT EXISTS idx_ledger_hash ON savings_ledger_events(organization_id, current_event_hash);
CREATE INDEX IF NOT EXISTS idx_ledger_event_type ON savings_ledger_events(organization_id, event_type);

-- 7. Periodic Detached Ledger Checkpoints
CREATE TABLE IF NOT EXISTS ledger_checkpoints (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    checkpoint_sequence INTEGER NOT NULL,
    up_to_ledger_sequence INTEGER NOT NULL,
    root_ledger_hash TEXT NOT NULL,
    event_count INTEGER NOT NULL,
    cumulative_verified_cash_micros INTEGER NOT NULL,
    cumulative_cost_avoidance_micros INTEGER NOT NULL,
    checkpoint_manifest_sha256 TEXT NOT NULL,
    detached_signature_b64 TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_checkpoint_seq UNIQUE(organization_id, checkpoint_sequence)
);

CREATE INDEX IF NOT EXISTS idx_checkpoint_org ON ledger_checkpoints(organization_id);
