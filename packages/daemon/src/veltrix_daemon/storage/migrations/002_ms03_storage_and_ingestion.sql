-- Migration: 002_ms03_storage_and_ingestion.sql
-- Subsystem: Cloud Accounts, Ingestion Lifecycle, Parquet Manifest & Quarantine
-- Milestone: MS-03

-- 1. Connected Cloud Accounts
CREATE TABLE IF NOT EXISTS cloud_accounts (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    provider TEXT NOT NULL DEFAULT 'IBM_CLOUD',
    account_id TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    last_sync_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(organization_id, provider, account_id)
);

CREATE INDEX IF NOT EXISTS idx_cloud_accounts_org ON cloud_accounts(organization_id);

-- 2. Billing Import Lifecycle Records (17-state finite state machine)
CREATE TABLE IF NOT EXISTS billing_imports (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    cloud_account_id TEXT REFERENCES cloud_accounts(id) ON DELETE SET NULL,
    source_type TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    raw_byte_size INTEGER NOT NULL DEFAULT 0,
    row_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    billing_period_start TEXT,
    billing_period_end TEXT,
    status TEXT NOT NULL DEFAULT 'RECEIVED',
    error_message TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_billing_imports_org ON billing_imports(organization_id);
CREATE INDEX IF NOT EXISTS idx_billing_imports_status ON billing_imports(organization_id, status);
CREATE INDEX IF NOT EXISTS idx_billing_imports_sha256 ON billing_imports(organization_id, file_sha256);

-- 3. Ingestion Quarantine Records (For lines with non-fatal syntax or schema errors <= 1%)
CREATE TABLE IF NOT EXISTS import_quarantine_records (
    id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES billing_imports(id) ON DELETE CASCADE,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    row_number INTEGER NOT NULL,
    raw_data TEXT NOT NULL,
    error_reason TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_quarantine_import ON import_quarantine_records(import_id);
CREATE INDEX IF NOT EXISTS idx_quarantine_org ON import_quarantine_records(organization_id);

-- 4. Billing Import Version Manifests (Cryptographic Evidence)
CREATE TABLE IF NOT EXISTS billing_import_versions (
    id TEXT PRIMARY KEY,
    import_id TEXT NOT NULL REFERENCES billing_imports(id) ON DELETE CASCADE,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    version_number INTEGER NOT NULL DEFAULT 1,
    manifest_json TEXT NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_import_versions_import ON billing_import_versions(import_id);
CREATE INDEX IF NOT EXISTS idx_import_versions_org ON billing_import_versions(organization_id);

-- 5. Parquet Lakehouse Partitions & Manifest
CREATE TABLE IF NOT EXISTS parquet_manifest (
    id TEXT PRIMARY KEY,
    organization_id TEXT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    import_id TEXT NOT NULL REFERENCES billing_imports(id) ON DELETE CASCADE,
    partition_date TEXT NOT NULL,
    file_path TEXT NOT NULL,
    checksum_sha256 TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    tombstoned_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_parquet_manifest_org ON parquet_manifest(organization_id, status);
CREATE INDEX IF NOT EXISTS idx_parquet_manifest_partition ON parquet_manifest(organization_id, partition_date);
