-- Migration: 006_ms08_simulation_and_optimization.sql
-- Subsystem: Counterfactual Simulation, Container Bin-Packing Sandbox & Rightsizing Execution Framework
-- Milestone: MS-08

-- 1. Counterfactual Simulation Scenarios (What-If Hypothetical State Analysis)
CREATE TABLE IF NOT EXISTS simulation_scenarios (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    scenario_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT',
    target_resource_ids TEXT NOT NULL DEFAULT '[]',
    parameters_json TEXT NOT NULL DEFAULT '{}',
    baseline_snapshot_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    sha256_digest TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    completed_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_sim_org ON simulation_scenarios(organization_id);
CREATE INDEX IF NOT EXISTS idx_sim_status ON simulation_scenarios(organization_id, status);
CREATE INDEX IF NOT EXISTS idx_sim_type ON simulation_scenarios(organization_id, scenario_type);

-- 2. Optimization Actions & Recommendation Execution State Machine
CREATE TABLE IF NOT EXISTS optimization_actions (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    recommendation_id TEXT NOT NULL REFERENCES rightsizing_recommendations(id) ON DELETE CASCADE,
    resource_id TEXT NOT NULL REFERENCES resources(id) ON DELETE CASCADE,
    state TEXT NOT NULL DEFAULT 'GENERATED',
    dry_run INTEGER NOT NULL DEFAULT 1,
    execution_lock TEXT,
    intervention_timestamp TIMESTAMP,
    post_intervention_window_days INTEGER NOT NULL DEFAULT 14,
    rollback_reason TEXT,
    rollback_triggered INTEGER NOT NULL DEFAULT 0,
    manifest_json TEXT NOT NULL DEFAULT '{}',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_opt_actions_org ON optimization_actions(organization_id);
CREATE INDEX IF NOT EXISTS idx_opt_actions_state ON optimization_actions(organization_id, state);
CREATE INDEX IF NOT EXISTS idx_opt_actions_rec ON optimization_actions(recommendation_id);
CREATE INDEX IF NOT EXISTS idx_opt_actions_res ON optimization_actions(resource_id);

-- 3. Container Bin-Packing Placement Plans
CREATE TABLE IF NOT EXISTS binpacking_placement_plans (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    cluster_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPTIMIZED',
    initial_nodes_count INTEGER NOT NULL,
    optimized_nodes_count INTEGER NOT NULL,
    removable_node_ids TEXT NOT NULL DEFAULT '[]',
    placements_json TEXT NOT NULL DEFAULT '[]',
    unplaced_pods_json TEXT NOT NULL DEFAULT '[]',
    monthly_savings_usd TEXT NOT NULL DEFAULT '0.00',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_binpacking_org ON binpacking_placement_plans(organization_id);
CREATE INDEX IF NOT EXISTS idx_binpacking_cluster ON binpacking_placement_plans(organization_id, cluster_id);
