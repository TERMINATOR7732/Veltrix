-- Migration: V004__composite_tenant_foreign_keys.sql
-- Subsystem: Tenant-Aware Composite Foreign Keys (Cross-Tenant Referential Integrity)
-- Stage: Phase 7.3 / Stage A (PR A2.2 Remediation for SEC-F01)
--
-- Security & integrity guarantees:
-- 1. Eliminates cross-tenant UUID existence oracles where single-column FK triggers
--    bypass RLS internally in PostgreSQL.
-- 2. Enforces composite (org_id, child_fk) -> (org_id, parent_id) integrity on:
--    - ingestion_jobs(org_id, source_id) -> sources(org_id, id)
--    - dataset_manifests(org_id, import_id) -> ingestion_jobs(org_id, id)
--    - financial_records(org_id, dataset_version_id) -> dataset_manifests(org_id, id)
-- 3. Uses PostgreSQL 15+ column-scoped ON DELETE SET NULL (source_id) so deleting a
--    source clears only source_id while preserving ingestion_jobs.org_id NOT NULL.
-- 4. Preserves existing primary keys and approved relationships cleanly.

-- 1. Parent composite unique keys supporting tenant-scoped foreign keys
ALTER TABLE sources
    DROP CONSTRAINT IF EXISTS uq_sources_org_id,
    ADD CONSTRAINT uq_sources_org_id UNIQUE (org_id, id);

ALTER TABLE ingestion_jobs
    DROP CONSTRAINT IF EXISTS uq_ingestion_jobs_org_id,
    ADD CONSTRAINT uq_ingestion_jobs_org_id UNIQUE (org_id, id);

ALTER TABLE dataset_manifests
    DROP CONSTRAINT IF EXISTS uq_dataset_manifests_org_id,
    ADD CONSTRAINT uq_dataset_manifests_org_id UNIQUE (org_id, id);

-- 2. Drop legacy single-column foreign keys on child tenant tables dynamically
DO $$
DECLARE
    fk_rec RECORD;
BEGIN
    FOR fk_rec IN
        SELECT conrelid::regclass::text AS tbl_name, conname
        FROM pg_constraint
        WHERE contype = 'f'
          AND connamespace = 'public'::regnamespace
          AND array_length(conkey, 1) = 1
          AND (
              (conrelid = 'public.ingestion_jobs'::regclass AND confrelid = 'public.sources'::regclass)
              OR (conrelid = 'public.dataset_manifests'::regclass AND confrelid = 'public.ingestion_jobs'::regclass)
              OR (conrelid = 'public.financial_records'::regclass AND confrelid = 'public.dataset_manifests'::regclass)
          )
    LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT IF EXISTS %I;', fk_rec.tbl_name, fk_rec.conname);
    END LOOP;
END $$;

-- 3. Enforce tenant-aware composite foreign keys
ALTER TABLE ingestion_jobs
    DROP CONSTRAINT IF EXISTS fk_ingestion_jobs_org_source,
    ADD CONSTRAINT fk_ingestion_jobs_org_source
        FOREIGN KEY (org_id, source_id)
        REFERENCES sources (org_id, id)
        ON DELETE SET NULL (source_id);

ALTER TABLE dataset_manifests
    DROP CONSTRAINT IF EXISTS fk_dataset_manifests_org_import,
    ADD CONSTRAINT fk_dataset_manifests_org_import
        FOREIGN KEY (org_id, import_id)
        REFERENCES ingestion_jobs (org_id, id)
        ON DELETE CASCADE;

ALTER TABLE financial_records
    DROP CONSTRAINT IF EXISTS fk_financial_records_org_dataset,
    ADD CONSTRAINT fk_financial_records_org_dataset
        FOREIGN KEY (org_id, dataset_version_id)
        REFERENCES dataset_manifests (org_id, id)
        ON DELETE CASCADE;

-- 4. Indexes on child composite referencing columns for efficient FK checks & cascades
CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_org_source
    ON ingestion_jobs (org_id, source_id)
    WHERE source_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_dataset_manifests_org_import
    ON dataset_manifests (org_id, import_id);

CREATE INDEX IF NOT EXISTS idx_financial_records_org_dataset
    ON financial_records (org_id, dataset_version_id);
