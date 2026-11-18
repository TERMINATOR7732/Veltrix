-- Migration: 005_ms07_resource_intelligence.sql
-- Subsystem: Resource Intelligence, Topology, Metrics Ingestion & Rightsizing
-- Milestone: MS-07

-- 1. Canonical Resource Inventory (API-Discovered & Inferred Assets)
CREATE TABLE IF NOT EXISTS resources (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    cloud_account_id TEXT,
    crn TEXT NOT NULL,
    provider_native_id TEXT NOT NULL,
    name TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    region TEXT NOT NULL,
    zone TEXT,
    status TEXT NOT NULL,
    discovery_state TEXT NOT NULL DEFAULT 'ACTIVE',
    attachment_state TEXT NOT NULL DEFAULT 'NOT_APPLICABLE',
    utilization_state TEXT NOT NULL DEFAULT 'UNKNOWN_UTILIZATION',
    sizing_state TEXT NOT NULL DEFAULT 'UNVERIFIED',
    billing_state TEXT NOT NULL DEFAULT 'BILLED_AND_DISCOVERED',
    configuration_json TEXT NOT NULL DEFAULT '{}',
    tags_json TEXT NOT NULL DEFAULT '{}',
    first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    is_deleted_from_provider INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_resources_org ON resources(organization_id);
CREATE INDEX IF NOT EXISTS idx_resources_crn ON resources(organization_id, crn);
CREATE INDEX IF NOT EXISTS idx_resources_type ON resources(organization_id, resource_type);
CREATE INDEX IF NOT EXISTS idx_resources_states ON resources(organization_id, discovery_state, attachment_state);

-- 2. Resource Relationship Topology (Directed Acyclic Graph Edges)
CREATE TABLE IF NOT EXISTS resource_relationships (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    source_resource_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    target_resource_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    relationship_type TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    observed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_rel_org ON resource_relationships(organization_id);
CREATE INDEX IF NOT EXISTS idx_rel_source ON resource_relationships(source_resource_id);
CREATE INDEX IF NOT EXISTS idx_rel_target ON resource_relationships(target_resource_id);
CREATE INDEX IF NOT EXISTS idx_rel_type ON resource_relationships(organization_id, relationship_type);

-- 3. Raw Resource Metric Samples (High-Frequency Observation Feed)
CREATE TABLE IF NOT EXISTS resource_metric_samples (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    resource_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    metric_name TEXT NOT NULL,
    timestamp TIMESTAMP NOT NULL,
    value REAL NOT NULL,
    unit TEXT NOT NULL,
    provenance TEXT NOT NULL DEFAULT 'PROVIDER_NATIVE'
);

CREATE INDEX IF NOT EXISTS idx_metric_samples_org_res ON resource_metric_samples(organization_id, resource_id);
CREATE INDEX IF NOT EXISTS idx_metric_samples_ts ON resource_metric_samples(timestamp);
CREATE INDEX IF NOT EXISTS idx_metric_samples_query ON resource_metric_samples(resource_id, metric_name, timestamp);

-- 4. 15-Minute Metric Rollups (Aggregated Time-Series for Fast Querying)
CREATE TABLE IF NOT EXISTS resource_metric_rollups_15m (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    resource_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    metric_name TEXT NOT NULL,
    bucket_start TIMESTAMP NOT NULL,
    min_value REAL NOT NULL,
    max_value REAL NOT NULL,
    avg_value REAL NOT NULL,
    sample_count INTEGER NOT NULL,
    sum_value REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_rollups_org_res ON resource_metric_rollups_15m(organization_id, resource_id);
CREATE INDEX IF NOT EXISTS idx_rollups_bucket ON resource_metric_rollups_15m(bucket_start);
CREATE INDEX IF NOT EXISTS idx_rollups_lookup ON resource_metric_rollups_15m(resource_id, metric_name, bucket_start);

-- 5. Orphaned Resource Detections (Multi-Poll Evidence & Exposure)
CREATE TABLE IF NOT EXISTS orphaned_resources (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    resource_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    category TEXT NOT NULL,
    orphan_state TEXT NOT NULL,
    observation_window_hours REAL NOT NULL,
    polls_observed INTEGER NOT NULL,
    gross_run_rate_usd TEXT NOT NULL,
    net_avoidable_savings_usd TEXT NOT NULL,
    has_commitment_lock INTEGER NOT NULL DEFAULT 0,
    evidence_json TEXT NOT NULL,
    detected_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    status TEXT NOT NULL DEFAULT 'NEW'
);

CREATE INDEX IF NOT EXISTS idx_orphans_org ON orphaned_resources(organization_id);
CREATE INDEX IF NOT EXISTS idx_orphans_state ON orphaned_resources(organization_id, orphan_state);

-- 6. Rightsizing Recommendations & Headroom Evidence
CREATE TABLE IF NOT EXISTS rightsizing_recommendations (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    resource_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    current_profile TEXT NOT NULL,
    recommended_profile TEXT NOT NULL,
    workload_class TEXT NOT NULL,
    risk_tier TEXT NOT NULL,
    current_cost_monthly TEXT NOT NULL,
    projected_cost_monthly TEXT NOT NULL,
    net_monthly_savings TEXT NOT NULL,
    cpu_headroom REAL NOT NULL,
    ram_headroom REAL NOT NULL,
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'GENERATED',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_recs_org ON rightsizing_recommendations(organization_id);
CREATE INDEX IF NOT EXISTS idx_recs_risk ON rightsizing_recommendations(organization_id, risk_tier);
