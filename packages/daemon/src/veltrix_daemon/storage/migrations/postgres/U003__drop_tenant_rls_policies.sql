-- Rollback: U003__drop_tenant_rls_policies.sql
-- Reverses V003__enable_tenant_rls_policies.sql cleanly across all tenant-owned tables.
-- WARNING: Disables kernel-level tenant isolation; only run during controlled maintenance rollback.

DROP POLICY IF EXISTS tenant_isolation_policy ON audit_ledger;
ALTER TABLE audit_ledger NO FORCE ROW LEVEL SECURITY;
ALTER TABLE audit_ledger DISABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation_policy ON financial_records;
ALTER TABLE financial_records NO FORCE ROW LEVEL SECURITY;
ALTER TABLE financial_records DISABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation_policy ON dataset_manifests;
ALTER TABLE dataset_manifests NO FORCE ROW LEVEL SECURITY;
ALTER TABLE dataset_manifests DISABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation_policy ON ingestion_jobs;
ALTER TABLE ingestion_jobs NO FORCE ROW LEVEL SECURITY;
ALTER TABLE ingestion_jobs DISABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation_policy ON sources;
ALTER TABLE sources NO FORCE ROW LEVEL SECURITY;
ALTER TABLE sources DISABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS tenant_isolation_policy ON organization_memberships;
ALTER TABLE organization_memberships NO FORCE ROW LEVEL SECURITY;
ALTER TABLE organization_memberships DISABLE ROW LEVEL SECURITY;
