-- Migration: V002__security_roles_and_grants.sql
-- Subsystem: Role Separation & Least-Privilege Runtime Access Controls
-- Stage: Phase 7.3 / Stage A (PR A2)
--
-- Security design guarantees:
-- 1. Zero hardcoded passwords or credentials anywhere in SQL files.
-- 2. Privileged owner role (e.g., neondb_owner) retains object ownership and runs migrations.
-- 3. Runtime role (veltrix_app) is strictly constrained:
--    NOBYPASSRLS, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOINHERIT.
-- 4. Public schema DDL privileges revoked from PUBLIC and veltrix_app.
-- 5. veltrix_app has no access to schema_migrations and append-only access on audit_ledger.
-- 6. Activation of LOGIN + strong password for veltrix_app is an explicit out-of-band
--    or privileged provisioning step using a secrets manager / environment secret.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veltrix_app') THEN
        CREATE ROLE veltrix_app WITH
            NOLOGIN
            NOINHERIT
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;
    ELSE
        ALTER ROLE veltrix_app WITH
            NOINHERIT
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;
    END IF;
END $$;

-- Lock down schema and table defaults against implicit public access or DDL by runtime role
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM veltrix_app;

-- Grant minimal schema lookup privilege to runtime application role
GRANT USAGE ON SCHEMA public TO veltrix_app;

-- Protect migration state registry from runtime inspection or tampering
REVOKE ALL ON TABLE schema_migrations FROM PUBLIC;
REVOKE ALL ON TABLE schema_migrations FROM veltrix_app;

-- Minimal DML grants for runtime application role (tables remain owned by privileged owner)
GRANT SELECT, INSERT, UPDATE ON TABLE organizations TO veltrix_app;
GRANT SELECT, INSERT, UPDATE ON TABLE users TO veltrix_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE organization_memberships TO veltrix_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE sources TO veltrix_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE ingestion_jobs TO veltrix_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE dataset_manifests TO veltrix_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE financial_records TO veltrix_app;

-- Append-only enforcement at privilege layer for immutable audit ledger
GRANT SELECT, INSERT ON TABLE audit_ledger TO veltrix_app;

-- Sequence usage grants (required if future serial/identity sequences are added)
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO veltrix_app;
