-- Migration: V003__enable_tenant_rls_policies.sql
-- Subsystem: PostgreSQL Kernel-Level Row Level Security (Default-Deny Tenant Isolation)
-- Stage: Phase 7.3 / Stage A (PR A2)
--
-- Security design guarantees:
-- 1. ENABLE ROW LEVEL SECURITY + FORCE ROW LEVEL SECURITY on every tenant-owned table.
-- 2. Default-deny: NULLIF(current_setting('app.current_org_id', true), '')::uuid evaluates
--    to NULL when unset or empty, denying all rows cleanly across SELECT/INSERT/UPDATE/DELETE.
-- 3. Bidirectional enforcement via both USING (reads/updates/deletes) and WITH CHECK (writes).
-- 4. IMPORTANT CAVEAT: Roles with BYPASSRLS or SUPERUSER attributes (including privileged
--    owner roles such as neondb_owner if granted BYPASSRLS) bypass RLS policies even under
--    FORCE ROW LEVEL SECURITY. Runtime traffic MUST connect exclusively as veltrix_app
--    (NOBYPASSRLS, NOSUPERUSER), and PR A3 middleware MUST execute
--    SELECT set_config('app.current_org_id', %s, true) inside each explicit transaction.
-- 5. Global directories (organizations, users) and migration metadata (schema_migrations)
--    do not carry org_id and are intentionally excluded from org_id RLS; PR A3 enforces
--    authorization/membership scoping on directory lookups before setting app.current_org_id.

-- 1. organization_memberships
ALTER TABLE organization_memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE organization_memberships FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_policy ON organization_memberships;
CREATE POLICY tenant_isolation_policy ON organization_memberships
    FOR ALL
    USING (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

-- 2. sources
ALTER TABLE sources ENABLE ROW LEVEL SECURITY;
ALTER TABLE sources FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_policy ON sources;
CREATE POLICY tenant_isolation_policy ON sources
    FOR ALL
    USING (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

-- 3. ingestion_jobs
ALTER TABLE ingestion_jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingestion_jobs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_policy ON ingestion_jobs;
CREATE POLICY tenant_isolation_policy ON ingestion_jobs
    FOR ALL
    USING (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

-- 4. dataset_manifests
ALTER TABLE dataset_manifests ENABLE ROW LEVEL SECURITY;
ALTER TABLE dataset_manifests FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_policy ON dataset_manifests;
CREATE POLICY tenant_isolation_policy ON dataset_manifests
    FOR ALL
    USING (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

-- 5. financial_records
ALTER TABLE financial_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE financial_records FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_policy ON financial_records;
CREATE POLICY tenant_isolation_policy ON financial_records
    FOR ALL
    USING (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);

-- 6. audit_ledger
ALTER TABLE audit_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_ledger FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation_policy ON audit_ledger;
CREATE POLICY tenant_isolation_policy ON audit_ledger
    FOR ALL
    USING (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid)
    WITH CHECK (org_id = NULLIF(current_setting('app.current_org_id', true), '')::uuid);
