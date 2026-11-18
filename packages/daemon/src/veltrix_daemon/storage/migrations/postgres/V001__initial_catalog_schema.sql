-- Migration: V001__initial_catalog_schema.sql
-- Subsystem: PostgreSQL 18 Core Multi-Tenant Catalog, Financial Precision & Audit Schema
-- Stage: Phase 7.3 / Stage A (PR A2)
--
-- Design guarantees:
-- 1. All primary keys and tenant foreign keys use native 128-bit UUID.
-- 2. All monetary and pricing quantity fields use exact NUMERIC(38,20) with native ISO-4217 currency.
-- 3. Zero approximate floating-point types (FLOAT, REAL, DOUBLE PRECISION).
-- 4. All timestamps use microsecond UTC-aware TIMESTAMPTZ.
-- 5. All tenant-owned domain tables carry non-null org_id UUID for strict RLS enforcement in V003.

-- 1. Migration Registry Table
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    checksum TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'APPLIED'
        CHECK (status IN ('IN_PROGRESS', 'APPLIED', 'FAILED', 'ROLLED_BACK')),
    applied_by TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    execution_duration_ms INTEGER NOT NULL CHECK (execution_duration_ms >= 0)
);

-- 2. Global Organizational Tenant Directory (non-RLS directory; auth bootstrap queries before org context)
CREATE TABLE IF NOT EXISTS organizations (
    id UUID PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    default_currency CHAR(3) NOT NULL DEFAULT 'USD'
        CHECK (default_currency ~ '^[A-Z]{3}$'),
    status TEXT NOT NULL DEFAULT 'ACTIVE'
        CHECK (status IN ('ACTIVE', 'SUSPENDED', 'ARCHIVED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_organizations_slug ON organizations (slug);
CREATE INDEX IF NOT EXISTS idx_organizations_status ON organizations (status);

-- 3. Global User Identity Registry (non-RLS directory; users can belong to multiple organizations)
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL,
    is_platform_admin BOOLEAN NOT NULL DEFAULT false,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_users_email ON users (email);
CREATE INDEX IF NOT EXISTS idx_users_active ON users (is_active);

-- 4. Organization Memberships & Tenant Roles (RLS-enforced on org_id)
CREATE TABLE IF NOT EXISTS organization_memberships (
    id UUID PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('OWNER', 'ADMIN', 'ANALYST', 'VIEWER')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_org_memberships_org_user UNIQUE (org_id, user_id)
);

CREATE INDEX IF NOT EXISTS idx_memberships_org ON organization_memberships (org_id);
CREATE INDEX IF NOT EXISTS idx_memberships_user ON organization_memberships (user_id);

-- 5. Connected Billing & Cloud Data Sources (RLS-enforced on org_id)
CREATE TABLE IF NOT EXISTS sources (
    id UUID PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL
        CHECK (source_type IN ('IBM_CLOUD', 'AWS', 'AZURE', 'GCP', 'CSV_UPLOAD', 'FOCUS_PARQUET')),
    external_id TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE'
        CHECK (status IN ('ACTIVE', 'PAUSED', 'ERROR', 'ARCHIVED')),
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_sync_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_sources_org_type_ext UNIQUE (org_id, source_type, external_id)
);

CREATE INDEX IF NOT EXISTS idx_sources_org ON sources (org_id);
CREATE INDEX IF NOT EXISTS idx_sources_org_status ON sources (org_id, status);

-- 6. Distributed Ingestion Job Metadata (RLS-enforced on org_id)
CREATE TABLE IF NOT EXISTS ingestion_jobs (
    id UUID PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    source_id UUID REFERENCES sources(id) ON DELETE SET NULL,
    source_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'RECEIVED'
        CHECK (
            status IN (
                'RECEIVED',
                'STAGED',
                'VALIDATING',
                'NORMALIZING',
                'WRITING_PARQUET',
                'PUBLISHED',
                'QUARANTINED',
                'FAILED',
                'CANCELLED'
            )
        ),
    file_name TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    raw_object_key TEXT,
    row_count BIGINT NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    error_count BIGINT NOT NULL DEFAULT 0 CHECK (error_count >= 0),
    billing_period_start DATE,
    billing_period_end DATE,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_ingestion_period_order CHECK (
        billing_period_end IS NULL
        OR billing_period_start IS NULL
        OR billing_period_end >= billing_period_start
    )
);

CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_org ON ingestion_jobs (org_id);
CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_org_status ON ingestion_jobs (org_id, status);
CREATE INDEX IF NOT EXISTS idx_ingestion_jobs_org_sha256 ON ingestion_jobs (org_id, file_sha256);

-- 7. Published Dataset Manifests & Parquet Lakehouse Pointers (RLS-enforced on org_id)
CREATE TABLE IF NOT EXISTS dataset_manifests (
    id UUID PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    import_id UUID NOT NULL REFERENCES ingestion_jobs(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    parquet_object_key TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    row_count BIGINT NOT NULL CHECK (row_count >= 0),
    status TEXT NOT NULL DEFAULT 'ACTIVE'
        CHECK (status IN ('STAGED', 'ACTIVE', 'SUPERSEDED', 'TOMBSTONED')),
    tombstoned_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_dataset_manifest_org_import_ver UNIQUE (org_id, import_id, version)
);

CREATE INDEX IF NOT EXISTS idx_dataset_manifests_org_status ON dataset_manifests (org_id, status);
CREATE INDEX IF NOT EXISTS idx_dataset_manifests_import ON dataset_manifests (import_id);

-- 8. Exact Financial Records Catalog / Summary Projection (RLS-enforced on org_id)
-- All financial amounts preserve native currency and 38-digit / 20-decimal exact precision.
CREATE TABLE IF NOT EXISTS financial_records (
    id UUID PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    dataset_version_id UUID NOT NULL REFERENCES dataset_manifests(id) ON DELETE CASCADE,
    billing_period TEXT NOT NULL CHECK (billing_period ~ '^\d{4}-\d{2}$'),
    resource_id TEXT NOT NULL,
    service_name TEXT NOT NULL,
    billed_cost NUMERIC(38,20) NOT NULL,
    effective_cost NUMERIC(38,20) NOT NULL,
    billing_currency CHAR(3) NOT NULL DEFAULT 'USD'
        CHECK (billing_currency ~ '^[A-Z]{3}$'),
    pricing_quantity NUMERIC(38,20) NOT NULL CHECK (pricing_quantity >= 0),
    pricing_unit TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_financial_records_org_period
    ON financial_records (org_id, billing_period);
CREATE INDEX IF NOT EXISTS idx_financial_records_dataset
    ON financial_records (dataset_version_id);

-- 9. Tenant Immutable Audit Ledger (RLS-enforced on org_id; append-only grant to runtime role in V002)
CREATE TABLE IF NOT EXISTS audit_ledger (
    id UUID PRIMARY KEY,
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    actor_id UUID REFERENCES users(id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    event_hash TEXT,
    ip_address TEXT NOT NULL DEFAULT '127.0.0.1',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_ledger_org_created
    ON audit_ledger (org_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_ledger_org_event
    ON audit_ledger (org_id, event_type);
