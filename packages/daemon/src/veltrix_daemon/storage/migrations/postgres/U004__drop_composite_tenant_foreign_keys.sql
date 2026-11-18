-- Rollback: U004__drop_composite_tenant_foreign_keys.sql
-- Reverses V004__composite_tenant_foreign_keys.sql non-destructively (no table drops).
-- Restores the original V001 single-column foreign keys before removing parent unique keys.

ALTER TABLE financial_records
    DROP CONSTRAINT IF EXISTS fk_financial_records_org_dataset;

ALTER TABLE dataset_manifests
    DROP CONSTRAINT IF EXISTS fk_dataset_manifests_org_import;

ALTER TABLE ingestion_jobs
    DROP CONSTRAINT IF EXISTS fk_ingestion_jobs_org_source;

-- Restore V001 single-column FKs cleanly
ALTER TABLE ingestion_jobs
    DROP CONSTRAINT IF EXISTS ingestion_jobs_source_id_fkey,
    ADD CONSTRAINT ingestion_jobs_source_id_fkey
        FOREIGN KEY (source_id) REFERENCES sources (id) ON DELETE SET NULL;

ALTER TABLE dataset_manifests
    DROP CONSTRAINT IF EXISTS dataset_manifests_import_id_fkey,
    ADD CONSTRAINT dataset_manifests_import_id_fkey
        FOREIGN KEY (import_id) REFERENCES ingestion_jobs (id) ON DELETE CASCADE;

ALTER TABLE financial_records
    DROP CONSTRAINT IF EXISTS financial_records_dataset_version_id_fkey,
    ADD CONSTRAINT financial_records_dataset_version_id_fkey
        FOREIGN KEY (dataset_version_id) REFERENCES dataset_manifests (id) ON DELETE CASCADE;

DROP INDEX IF EXISTS idx_financial_records_org_dataset;
DROP INDEX IF EXISTS idx_dataset_manifests_org_import;
DROP INDEX IF EXISTS idx_ingestion_jobs_org_source;

ALTER TABLE dataset_manifests
    DROP CONSTRAINT IF EXISTS uq_dataset_manifests_org_id;

ALTER TABLE ingestion_jobs
    DROP CONSTRAINT IF EXISTS uq_ingestion_jobs_org_id;

ALTER TABLE sources
    DROP CONSTRAINT IF EXISTS uq_sources_org_id;
