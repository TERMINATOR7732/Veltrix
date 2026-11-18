-- Migration: 008_ms11_synthetic_provenance.sql
-- Subsystem: Savings Verification Provenance & Synthetic Data Isolation
-- Milestone: MS-11

-- Add explicit boolean synthetic indicator with safe default (0 = non-synthetic / production)
ALTER TABLE savings_verifications ADD COLUMN is_synthetic INTEGER NOT NULL DEFAULT 0;
ALTER TABLE savings_ledger_events ADD COLUMN is_synthetic INTEGER NOT NULL DEFAULT 0;

-- Backfill pre-existing synthetic benchmark test fixtures created in prior synthetic milestones.
-- Identified via synthetic CRN prefixes/patterns across baselines or implementation events.
UPDATE savings_verifications
SET is_synthetic = 1
WHERE id IN (
    SELECT v.id FROM savings_verifications v
    LEFT JOIN optimization_implementation_events o ON v.implementation_event_id = o.id
    LEFT JOIN baseline_versions bv ON v.baseline_version_id = bv.id
    LEFT JOIN savings_baselines b ON bv.baseline_id = b.id
    WHERE o.target_resource_crn LIKE '%vsi-prod-db-01%'
       OR o.target_resource_crn LIKE '%res-vsi-db-01%'
       OR o.target_resource_crn LIKE '%test%'
       OR b.target_resource_crn LIKE '%vsi-prod-db-01%'
       OR b.target_resource_crn LIKE '%res-vsi-db-01%'
       OR b.target_resource_crn LIKE '%test%'
);

-- Synchronize ledger events with verification provenance
UPDATE savings_ledger_events
SET is_synthetic = 1
WHERE related_verification_id IN (
    SELECT id FROM savings_verifications WHERE is_synthetic = 1
)
OR canonical_payload_json LIKE '%res-vsi-db-01%'
OR canonical_payload_json LIKE '%vsi-prod-db-01%';

CREATE INDEX IF NOT EXISTS idx_verif_synthetic ON savings_verifications(organization_id, is_synthetic);
CREATE INDEX IF NOT EXISTS idx_ledger_synthetic ON savings_ledger_events(organization_id, is_synthetic);
