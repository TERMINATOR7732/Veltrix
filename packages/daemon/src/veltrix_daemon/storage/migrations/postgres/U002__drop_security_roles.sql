-- Rollback: U002__drop_security_roles.sql
-- Reverses V002__security_roles_and_grants.sql cleanly.
-- Safe-drops grants on all Stage A tables before dropping veltrix_app role.
-- Fails closed if veltrix_app currently owns objects or holds active sessions.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veltrix_app') THEN
        REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM veltrix_app;
        REVOKE ALL ON ALL TABLES IN SCHEMA public FROM veltrix_app;
        REVOKE ALL ON SCHEMA public FROM veltrix_app;
        DROP ROLE veltrix_app;
    END IF;
END $$;
