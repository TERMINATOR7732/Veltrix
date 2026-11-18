-- Rollback: U001__drop_initial_catalog.sql
-- Reverses V001__initial_catalog_schema.sql in strict foreign-key dependency order.
-- WARNING: Destructive DDL! Rollback runner blocks execution when tenant rows exist
-- unless explicit destructive override authorization is supplied.
-- Preserves schema_migrations table so rollback history / version tracking remains inspectable.

DROP TABLE IF EXISTS audit_ledger;
DROP TABLE IF EXISTS financial_records;
DROP TABLE IF EXISTS dataset_manifests;
DROP TABLE IF EXISTS ingestion_jobs;
DROP TABLE IF EXISTS sources;
DROP TABLE IF EXISTS organization_memberships;
DROP TABLE IF EXISTS users;
DROP TABLE IF EXISTS organizations;
