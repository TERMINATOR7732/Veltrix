-- Migration: U005__drop_sessions_and_auth_bootstrap.sql
-- Subsystem: Safe Reverse Rollback for V005 Sessions and Auth Bootstrap
-- Stage: Stage A (PR A3.2 Security Remediation - Review Round 4: Critical Trust-Boundary Repair)
--
-- Rollback safety guarantees:
-- 1. Drops all 11 security-definer and helper functions by exact fully-qualified signatures.
-- 2. Verifies whether existing membership data contains modern V005 domain roles (e.g. ORG_OWNER)
--    before reverting the role check constraint; fails closed if restoring the V001 baseline
--    would violate existing rows.
-- 3. Verifies whether public.sessions contains active records; fails closed against silent
--    data loss unless sessions are explicitly cleared prior to migration reversal.
-- 4. Drops the scoped RLS policy auth_bootstrap_membership_policy.
-- 5. Restores V002 table-level grants on public.users to veltrix_app and revokes definer privileges.
-- 6. Safe role teardown with provenance checks for veltrix_auth and veltrix_auth_definer.
--    Pre-existing roles without exact V005 comments survive rollback.
-- 7. Drops table auth_login_challenges and sessions WITHOUT CASCADE to avoid dropping
--    unintended dependents; destructive DDL protected by allow_destructive=True.

-- ---------------------------------------------------------------------------
-- 1. Drop Security Definer Functions (Exact Signatures)
-- ---------------------------------------------------------------------------
DROP FUNCTION IF EXISTS public.veltrix_auth_list_user_organizations(TEXT);
DROP FUNCTION IF EXISTS public.veltrix_auth_verify_membership(TEXT, UUID);
DROP FUNCTION IF EXISTS public.veltrix_session_revoke_all_for_user(TEXT, UUID);
DROP FUNCTION IF EXISTS public.veltrix_session_revoke(TEXT);
DROP FUNCTION IF EXISTS public.veltrix_session_rotate(TEXT, TEXT, UUID);
DROP FUNCTION IF EXISTS public.veltrix_session_touch(TEXT, TIMESTAMPTZ);
DROP FUNCTION IF EXISTS public.veltrix_auth_resolve_session(TEXT);
DROP FUNCTION IF EXISTS public.veltrix_session_create(UUID, TEXT, TEXT, UUID, TIMESTAMPTZ, TEXT, TEXT);
DROP FUNCTION IF EXISTS public.veltrix_auth_challenge_request(TEXT);
DROP FUNCTION IF EXISTS public.veltrix_auth_get_verifier(TEXT);
DROP FUNCTION IF EXISTS public.veltrix_auth_normalize_role(TEXT);

-- ---------------------------------------------------------------------------
-- 2. Revert Role Constraint with Data-Loss Prevention Guard
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    v_violating_count INTEGER;
BEGIN
    SELECT COUNT(*) INTO v_violating_count
    FROM public.organization_memberships
    WHERE role NOT IN ('OWNER', 'ADMIN', 'ANALYST', 'VIEWER');

    IF v_violating_count > 0 THEN
        RAISE EXCEPTION 'Rollback unsafe: % row(s) in organization_memberships contain domain roles (e.g. ORG_OWNER, FINOPS_ANALYST) that would violate the baseline V001 constraint. Data loss/violation prevented. Aborting rollback.', v_violating_count;
    END IF;

    ALTER TABLE public.organization_memberships
        DROP CONSTRAINT IF EXISTS organization_memberships_role_check,
        ADD CONSTRAINT organization_memberships_role_check
            CHECK (role IN ('OWNER', 'ADMIN', 'ANALYST', 'VIEWER'));
END $$;

-- ---------------------------------------------------------------------------
-- 3. Data Protection Guard: Refuse to Silently Purge Populated Sessions Table
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    v_session_count INTEGER;
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = 'sessions' AND c.relkind = 'r'
    ) THEN
        SELECT COUNT(*) INTO v_session_count FROM public.sessions;
        IF v_session_count > 0 THEN
            RAISE EXCEPTION 'Rollback unsafe: public.sessions contains % session record(s). Cannot drop sessions table without explicit data purge confirmation. Aborting rollback.', v_session_count;
        END IF;
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 4. Drop Scoped Definer RLS Policy
-- ---------------------------------------------------------------------------
DROP POLICY IF EXISTS auth_bootstrap_membership_policy ON public.organization_memberships;

-- ---------------------------------------------------------------------------
-- 5. Restore V002 Baseline Table Grants and Revoke Definer Privileges
-- ---------------------------------------------------------------------------
REVOKE SELECT ON TABLE public.users FROM veltrix_auth_definer;
REVOKE SELECT ON TABLE public.organizations FROM veltrix_auth_definer;
REVOKE SELECT ON TABLE public.organization_memberships FROM veltrix_auth_definer;
REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLE public.sessions FROM veltrix_auth_definer;
REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLE public.auth_login_challenges FROM veltrix_auth_definer;
REVOKE USAGE ON SCHEMA public FROM veltrix_auth_definer;
REVOKE USAGE ON SCHEMA public FROM veltrix_auth;

-- Restore V002 table-level grants on public.users to veltrix_app
GRANT SELECT, INSERT, UPDATE ON TABLE public.users TO veltrix_app;

-- ---------------------------------------------------------------------------
-- 6. Safe Role Teardown with Provenance Verification
-- ---------------------------------------------------------------------------

-- 6.1 Drop veltrix_auth if created by V005
DO $$
DECLARE
    v_role_exists BOOLEAN;
    v_role_comment TEXT;
    v_owned_count INTEGER;
BEGIN
    SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veltrix_auth')
    INTO v_role_exists;

    IF v_role_exists THEN
        SELECT shobj_description(r.oid, 'pg_authid')
        INTO v_role_comment
        FROM pg_roles r
        WHERE r.rolname = 'veltrix_auth';

        IF v_role_comment = 'V005: Dedicated authentication role for credential verification and session minting' THEN
            SELECT COUNT(*) INTO v_owned_count
            FROM pg_shdepend s
            JOIN pg_roles r ON r.oid = s.refobjid
            WHERE r.rolname = 'veltrix_auth'
              AND s.deptype = 'o';

            IF v_owned_count > 0 THEN
                RAISE EXCEPTION 'Cannot drop role veltrix_auth: role still owns % database objects outside V005.', v_owned_count;
            END IF;

            DROP ROLE veltrix_auth;
        END IF;
    END IF;
END $$;

-- 6.2 Drop veltrix_auth_definer if created by V005
DO $$
DECLARE
    v_role_exists BOOLEAN;
    v_role_comment TEXT;
    v_owned_count INTEGER;
BEGIN
    SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veltrix_auth_definer')
    INTO v_role_exists;

    IF v_role_exists THEN
        SELECT shobj_description(r.oid, 'pg_authid')
        INTO v_role_comment
        FROM pg_roles r
        WHERE r.rolname = 'veltrix_auth_definer';

        IF v_role_comment = 'V005: Dedicated security-definer role for Veltrix authentication bootstrap' THEN
            SELECT COUNT(*) INTO v_owned_count
            FROM pg_shdepend s
            JOIN pg_roles r ON r.oid = s.refobjid
            WHERE r.rolname = 'veltrix_auth_definer'
              AND s.deptype = 'o';

            IF v_owned_count > 0 THEN
                RAISE EXCEPTION 'Cannot drop role veltrix_auth_definer: role still owns % database objects outside V005.', v_owned_count;
            END IF;

            DROP ROLE veltrix_auth_definer;
        END IF;
    END IF;
END $$;

-- ---------------------------------------------------------------------------
-- 7. Drop Tables (Protected Destructive DDL, No CASCADE)
-- ---------------------------------------------------------------------------
DROP TABLE IF EXISTS public.auth_login_challenges;
DROP TABLE IF EXISTS public.sessions;
