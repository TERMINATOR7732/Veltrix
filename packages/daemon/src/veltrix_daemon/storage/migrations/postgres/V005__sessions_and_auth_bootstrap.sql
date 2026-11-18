-- Migration: V005__sessions_and_auth_bootstrap.sql
-- Subsystem: Session Persistence, Least-Privilege Isolation & Auth Bootstrap Architecture
-- Stage: Stage A (PR A3.2 Security Remediation - Review Round 4: Critical Trust-Boundary Repair)
--
-- Security design guarantees:
-- 1. Defensible Authentication Trust Boundary:
--    - Application runtime role (veltrix_app) has ZERO access to user password hashes.
--      All privileges on public.users.password_hash are explicitly revoked from veltrix_app.
--    - veltrix_app has ZERO execute privileges on authentication-only functions:
--      veltrix_auth_get_verifier, veltrix_auth_challenge_request, and veltrix_session_create.
--    - Feature-query SQL injection operating with veltrix_app privileges CANNOT retrieve
--      password verifiers, CANNOT request auth challenges, and CANNOT mint sessions.
-- 2. Dedicated Authentication Role (veltrix_auth):
--    - Provisioned with NOLOGIN, NOINHERIT, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOBYPASSRLS.
--    - Provenance tracking via role comment; pre-existing roles without exact provenance fail closed.
--    - veltrix_app is strictly prevented from assuming (SET ROLE) or inheriting veltrix_auth.
--    - Only veltrix_auth holds EXECUTE privileges on verifier lookup, challenge request, and session creation.
-- 3. Dedicated Security Definer Role (veltrix_auth_definer):
--    - Provisioned with NOLOGIN, NOINHERIT, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOBYPASSRLS.
--    - Owns all authentication and session functions and tables.
--    - veltrix_app is strictly prevented from assuming (SET ROLE) or inheriting veltrix_auth_definer.
-- 4. Cryptographic Authentication Assertion & Proof:
--    - Session creation requires an ephemeral, single-use database challenge and an unforgeable
--      HMAC-SHA256 assertion binding challenge_id, user_id, nonce, session_token_hash, and active_org_id
--      using an ephemeral 256-bit challenge secret.
--    - The database does NOT accept caller-supplied user IDs; target identity is derived strictly
--      from the verified challenge record.
--    - Challenge rows are locked FOR UPDATE and marked is_consumed = true immediately, preventing replay.
--    - Challenges expire in 60 seconds; expired challenges fail closed.
-- 5. Strict Session & Challenge Isolation:
--    - Neither veltrix_app nor veltrix_auth has direct table-level privileges (SELECT, INSERT, UPDATE, DELETE)
--      on public.sessions or public.auth_login_challenges.
--    - All session lifecycle operations are mediated exclusively through validated functions owned by definer.
-- 6. Concurrency Safety on Rotation & Touch:
--    - veltrix_session_rotate and veltrix_session_touch acquire exclusive row locks (FOR UPDATE)
--      and revalidate unrevoked status, expiration bounds, and active user state under the lock.
--    - Absolute session lifetime strictly capped at 30 days from creation.
-- 7. Role Compatibility & Normalization:
--    - Deterministic role mapping via veltrix_auth_normalize_role converts legacy roles
--      ('OWNER', 'ADMIN', 'ANALYST', 'VIEWER') to modern domain roles while rejecting PLATFORM_ADMIN
--      as a tenant membership role.
-- 8. Scoped Definer RLS Policy:
--    - Policy auth_bootstrap_membership_policy on organization_memberships is scoped strictly
--      TO veltrix_auth_definer FOR SELECT USING (true).
-- 9. Hardened Execution:
--    - All functions execute with SET search_path = public, pg_temp.
--    - Execution revoked from PUBLIC on all security-critical functions.

-- ---------------------------------------------------------------------------
-- 1. Cryptographic Primitives Extension
-- ---------------------------------------------------------------------------
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;

-- ---------------------------------------------------------------------------
-- 2. Pre-Existing Sessions Table Verification Guard
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    v_tbl_exists BOOLEAN;
    v_col_count INTEGER;
    v_pk_exists BOOLEAN;
    v_fk_user_exists BOOLEAN;
    v_chk_id_exists BOOLEAN;
    v_chk_expiry_exists BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = 'sessions' AND c.relkind = 'r'
    ) INTO v_tbl_exists;

    IF v_tbl_exists THEN
        -- Verify exact expected column names and types
        SELECT COUNT(*) INTO v_col_count
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'sessions'
          AND (
              (column_name = 'id' AND data_type = 'text') OR
              (column_name = 'user_id' AND data_type = 'uuid') OR
              (column_name = 'active_org_id' AND data_type = 'uuid') OR
              (column_name = 'created_at' AND data_type = 'timestamp with time zone') OR
              (column_name = 'last_activity_at' AND data_type = 'timestamp with time zone') OR
              (column_name = 'expires_at' AND data_type = 'timestamp with time zone') OR
              (column_name = 'ip_address' AND data_type = 'text') OR
              (column_name = 'user_agent' AND data_type = 'text') OR
              (column_name = 'is_revoked' AND data_type = 'boolean')
          );

        IF v_col_count <> 9 THEN
            RAISE EXCEPTION 'Pre-existing public.sessions table has incompatible column definitions (expected 9 matching columns, found %). Refusing to adopt. Fail closed.', v_col_count;
        END IF;

        -- Verify total column count is exactly 9 (no unexpected extra columns)
        SELECT COUNT(*) INTO v_col_count
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'sessions';

        IF v_col_count <> 9 THEN
            RAISE EXCEPTION 'Pre-existing public.sessions table contains unexpected extra columns (total %). Refusing to adopt. Fail closed.', v_col_count;
        END IF;

        -- Verify Primary Key on id
        SELECT EXISTS (
            SELECT 1 FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname = 'sessions'
              AND con.contype = 'p'
        ) INTO v_pk_exists;

        IF NOT v_pk_exists THEN
            RAISE EXCEPTION 'Pre-existing public.sessions table is missing expected primary key. Refusing to adopt. Fail closed.';
        END IF;

        -- Verify Foreign Key referencing public.users
        SELECT EXISTS (
            SELECT 1 FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_class conf ON conf.oid = con.confrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname = 'sessions'
              AND conf.relname = 'users'
              AND con.contype = 'f'
        ) INTO v_fk_user_exists;

        IF NOT v_fk_user_exists THEN
            RAISE EXCEPTION 'Pre-existing public.sessions table is missing foreign key referencing public.users. Refusing to adopt. Fail closed.';
        END IF;

        -- Verify Check Constraint on id format
        SELECT EXISTS (
            SELECT 1 FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname = 'sessions'
              AND con.contype = 'c'
              AND pg_get_constraintdef(con.oid) LIKE '%^[0-9a-f]{64}$%'
        ) INTO v_chk_id_exists;

        IF NOT v_chk_id_exists THEN
            RAISE EXCEPTION 'Pre-existing public.sessions table is missing check constraint enforcing 64-hex SHA-256 format on id. Refusing to adopt. Fail closed.';
        END IF;

        -- Verify Check Constraint on expiry
        SELECT EXISTS (
            SELECT 1 FROM pg_constraint con
            JOIN pg_class c ON c.oid = con.conrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname = 'sessions'
              AND con.contype = 'c'
              AND pg_get_constraintdef(con.oid) LIKE '%expires_at > created_at%'
        ) INTO v_chk_expiry_exists;

        IF NOT v_chk_expiry_exists THEN
            RAISE EXCEPTION 'Pre-existing public.sessions table is missing check constraint enforcing expires_at > created_at. Refusing to adopt. Fail closed.';
        END IF;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.sessions (
    id TEXT PRIMARY KEY CHECK (id ~ '^[0-9a-f]{64}$'),
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    active_org_id UUID REFERENCES public.organizations(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_activity_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    ip_address TEXT,
    user_agent TEXT,
    is_revoked BOOLEAN NOT NULL DEFAULT false,
    CONSTRAINT chk_session_expiry CHECK (expires_at > created_at)
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON public.sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON public.sessions (expires_at);
CREATE INDEX IF NOT EXISTS idx_sessions_active_org_id ON public.sessions (active_org_id);

-- ---------------------------------------------------------------------------
-- 3. Ephemeral Login Challenge Store (Single-Use Authentication Nonces & Secrets)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS public.auth_login_challenges (
    challenge_id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    nonce TEXT NOT NULL CHECK (nonce ~ '^[0-9a-f]{64}$'),
    auth_secret TEXT NOT NULL CHECK (auth_secret ~ '^[0-9a-f]{64}$'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    is_consumed BOOLEAN NOT NULL DEFAULT false,
    CONSTRAINT chk_challenge_expiry CHECK (expires_at > created_at)
);

CREATE INDEX IF NOT EXISTS idx_auth_challenges_user ON public.auth_login_challenges (user_id);
CREATE INDEX IF NOT EXISTS idx_auth_challenges_expires ON public.auth_login_challenges (expires_at);

-- ---------------------------------------------------------------------------
-- 4. Dedicated Definer & Authentication Roles Provisioning
-- ---------------------------------------------------------------------------

-- 4.1 Security Definer Owner Role (veltrix_auth_definer)
DO $$
DECLARE
    v_role_exists BOOLEAN;
    v_role_comment TEXT;
    v_can_login BOOLEAN;
    v_is_superuser BOOLEAN;
    v_bypass_rls BOOLEAN;
BEGIN
    SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veltrix_auth_definer')
    INTO v_role_exists;

    IF v_role_exists THEN
        SELECT r.rolcanlogin, r.rolsuper, r.rolbypassrls, shobj_description(r.oid, 'pg_authid')
        INTO v_can_login, v_is_superuser, v_bypass_rls, v_role_comment
        FROM pg_roles r
        WHERE r.rolname = 'veltrix_auth_definer';

        IF v_is_superuser OR v_bypass_rls OR v_can_login THEN
            RAISE EXCEPTION 'Pre-existing role veltrix_auth_definer detected with dangerous privileges (SUPERUSER, BYPASSRLS, or LOGIN). Refusing to proceed. Fail closed.';
        END IF;

        IF v_role_comment IS NULL OR v_role_comment <> 'V005: Dedicated security-definer role for Veltrix authentication bootstrap' THEN
            RAISE EXCEPTION 'Role veltrix_auth_definer already exists prior to V005 without Veltrix provenance. Refusing to silently repurpose pre-existing role.';
        END IF;

        ALTER ROLE veltrix_auth_definer WITH
            NOLOGIN
            NOINHERIT
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;
    ELSE
        CREATE ROLE veltrix_auth_definer WITH
            NOLOGIN
            NOINHERIT
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;

        COMMENT ON ROLE veltrix_auth_definer IS
            'V005: Dedicated security-definer role for Veltrix authentication bootstrap';
    END IF;
END $$;

-- 4.2 Dedicated Authentication Runtime Role (veltrix_auth)
DO $$
DECLARE
    v_role_exists BOOLEAN;
    v_role_comment TEXT;
    v_can_login BOOLEAN;
    v_is_superuser BOOLEAN;
    v_bypass_rls BOOLEAN;
BEGIN
    SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'veltrix_auth')
    INTO v_role_exists;

    IF v_role_exists THEN
        SELECT r.rolcanlogin, r.rolsuper, r.rolbypassrls, shobj_description(r.oid, 'pg_authid')
        INTO v_can_login, v_is_superuser, v_bypass_rls, v_role_comment
        FROM pg_roles r
        WHERE r.rolname = 'veltrix_auth';

        IF v_is_superuser OR v_bypass_rls OR v_can_login THEN
            RAISE EXCEPTION 'Pre-existing role veltrix_auth detected with dangerous privileges (SUPERUSER, BYPASSRLS, or LOGIN). Refusing to proceed. Fail closed.';
        END IF;

        IF v_role_comment IS NULL OR v_role_comment <> 'V005: Dedicated authentication role for credential verification and session minting' THEN
            RAISE EXCEPTION 'Role veltrix_auth already exists prior to V005 without Veltrix provenance. Refusing to silently repurpose pre-existing role.';
        END IF;

        ALTER ROLE veltrix_auth WITH
            NOLOGIN
            NOINHERIT
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;
    ELSE
        CREATE ROLE veltrix_auth WITH
            NOLOGIN
            NOINHERIT
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOBYPASSRLS;

        COMMENT ON ROLE veltrix_auth IS
            'V005: Dedicated authentication role for credential verification and session minting';
    END IF;
END $$;

-- 4.3 Defense-in-depth: Ensure runtime role cannot assume or inherit definer or auth privileges
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_auth_members m
        JOIN pg_roles r_mem ON r_mem.oid = m.member
        JOIN pg_roles r_grp ON r_grp.oid = m.roleid
        WHERE r_mem.rolname = 'veltrix_app' AND r_grp.rolname = 'veltrix_auth_definer'
    ) THEN
        REVOKE veltrix_auth_definer FROM veltrix_app;
    END IF;

    IF EXISTS (
        SELECT 1 FROM pg_auth_members m
        JOIN pg_roles r_mem ON r_mem.oid = m.member
        JOIN pg_roles r_grp ON r_grp.oid = m.roleid
        WHERE r_mem.rolname = 'veltrix_app' AND r_grp.rolname = 'veltrix_auth'
    ) THEN
        REVOKE veltrix_auth FROM veltrix_app;
    END IF;
END $$;

-- Schema privileges: USAGE only, zero persistent CREATE privileges
GRANT USAGE ON SCHEMA public TO veltrix_auth_definer;
REVOKE CREATE ON SCHEMA public FROM veltrix_auth_definer;

GRANT USAGE ON SCHEMA public TO veltrix_auth;
REVOKE CREATE ON SCHEMA public FROM veltrix_auth;

-- ---------------------------------------------------------------------------
-- 5. Strict Least-Privilege Table Grants & Trust Boundary Enforcement
-- ---------------------------------------------------------------------------

-- 5.1 Complete Table Isolation for Sessions & Challenges
REVOKE ALL ON TABLE public.sessions FROM PUBLIC;
REVOKE ALL ON TABLE public.sessions FROM veltrix_app;
REVOKE ALL ON TABLE public.sessions FROM veltrix_auth;

REVOKE ALL ON TABLE public.auth_login_challenges FROM PUBLIC;
REVOKE ALL ON TABLE public.auth_login_challenges FROM veltrix_app;
REVOKE ALL ON TABLE public.auth_login_challenges FROM veltrix_auth;

-- 5.2 Definer Role Privileges (Restricted DML to support security definer functions)
GRANT SELECT ON TABLE public.users TO veltrix_auth_definer;
GRANT SELECT ON TABLE public.organizations TO veltrix_auth_definer;
GRANT SELECT ON TABLE public.organization_memberships TO veltrix_auth_definer;
GRANT SELECT, INSERT, UPDATE ON TABLE public.sessions TO veltrix_auth_definer;
REVOKE DELETE ON TABLE public.sessions FROM veltrix_auth_definer;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.auth_login_challenges TO veltrix_auth_definer;

-- 5.3 Column-Level Access Control on public.users for veltrix_app:
-- Strictly revoke password_hash access from ordinary runtime application queries.
REVOKE ALL ON TABLE public.users FROM veltrix_app;
GRANT SELECT (id, email, full_name, is_platform_admin, is_active, created_at, updated_at),
      INSERT (id, email, full_name, is_platform_admin, is_active, created_at, updated_at),
      UPDATE (email, full_name, is_platform_admin, is_active, updated_at)
ON TABLE public.users TO veltrix_app;

-- ---------------------------------------------------------------------------
-- 6. Scoped RLS Policy with Collision Detection
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    v_pol_exists BOOLEAN;
    v_pol_roles OID[];
    v_expected_role_oid OID;
BEGIN
    SELECT oid INTO v_expected_role_oid FROM pg_roles WHERE rolname = 'veltrix_auth_definer';

    SELECT EXISTS (
        SELECT 1 FROM pg_policy pol
        JOIN pg_class c ON c.oid = pol.polrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = 'organization_memberships'
          AND pol.polname = 'auth_bootstrap_membership_policy'
    ) INTO v_pol_exists;

    IF v_pol_exists THEN
        SELECT pol.polroles INTO v_pol_roles
        FROM pg_policy pol
        JOIN pg_class c ON c.oid = pol.polrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = 'organization_memberships'
          AND pol.polname = 'auth_bootstrap_membership_policy';

        IF v_pol_roles IS NULL OR v_expected_role_oid IS NULL OR NOT (v_expected_role_oid = ANY(v_pol_roles)) THEN
            RAISE EXCEPTION 'Policy auth_bootstrap_membership_policy exists on organization_memberships with unexpected configuration. Name collision detected. Fail closed.';
        END IF;

        DROP POLICY auth_bootstrap_membership_policy ON public.organization_memberships;
    END IF;

    CREATE POLICY auth_bootstrap_membership_policy ON public.organization_memberships
        FOR SELECT
        TO veltrix_auth_definer
        USING (true);
END $$;

-- ---------------------------------------------------------------------------
-- 7. Role Constraint Reconciliation for organization_memberships
-- ---------------------------------------------------------------------------
ALTER TABLE public.organization_memberships
    DROP CONSTRAINT IF EXISTS organization_memberships_role_check,
    ADD CONSTRAINT organization_memberships_role_check
        CHECK (role IN (
            'OWNER', 'ADMIN', 'ANALYST', 'VIEWER',
            'ORG_OWNER', 'ORG_ADMIN', 'FINOPS_ANALYST',
            'INFRASTRUCTURE_ANALYST', 'AUDITOR', 'READ_ONLY_VIEWER'
        ));

-- ---------------------------------------------------------------------------
-- 8. Deterministic Role Compatibility Adapter
-- ---------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION public.veltrix_auth_normalize_role(
    p_role TEXT
)
RETURNS TEXT
LANGUAGE plpgsql
IMMUTABLE
AS $$
BEGIN
    CASE p_role
        -- Legacy V001 Roles mapped deterministically to modern domain roles
        WHEN 'OWNER' THEN RETURN 'ORG_OWNER';
        WHEN 'ADMIN' THEN RETURN 'ORG_ADMIN';
        WHEN 'ANALYST' THEN RETURN 'FINOPS_ANALYST';
        WHEN 'VIEWER' THEN RETURN 'READ_ONLY_VIEWER';
        -- Modern Domain Roles mapped to themselves
        WHEN 'ORG_OWNER' THEN RETURN 'ORG_OWNER';
        WHEN 'ORG_ADMIN' THEN RETURN 'ORG_ADMIN';
        WHEN 'FINOPS_ANALYST' THEN RETURN 'FINOPS_ANALYST';
        WHEN 'INFRASTRUCTURE_ANALYST' THEN RETURN 'INFRASTRUCTURE_ANALYST';
        WHEN 'AUDITOR' THEN RETURN 'AUDITOR';
        WHEN 'READ_ONLY_VIEWER' THEN RETURN 'READ_ONLY_VIEWER';
        -- PLATFORM_ADMIN is strictly a user-level attribute, rejected as membership role
        WHEN 'PLATFORM_ADMIN' THEN
            RAISE EXCEPTION 'PLATFORM_ADMIN is a user-level platform attribute, not a valid tenant organization membership role.';
        ELSE
            RAISE EXCEPTION 'Unknown or unmapped organization membership role: %. Fail closed.', p_role;
    END CASE;
END;
$$;

-- ---------------------------------------------------------------------------
-- 9. Encapsulated Authentication & Session Functions (SECURITY DEFINER)
-- ---------------------------------------------------------------------------

-- 9.1 Retrieve User Password Verifier (Restricted strictly to authentication boundary)
-- Ordinary veltrix_app CANNOT execute this function or read password_hash.
CREATE OR REPLACE FUNCTION public.veltrix_auth_get_verifier(
    p_email TEXT
)
RETURNS TABLE (
    user_id UUID,
    password_hash TEXT,
    is_active BOOLEAN
)
LANGUAGE plpgsql
SECURITY DEFINER
STABLE
SET search_path = public, pg_temp
AS $$
DECLARE
    v_norm_email TEXT;
    v_user_id UUID;
    v_password_hash TEXT;
    v_is_active BOOLEAN;
BEGIN
    IF p_email IS NULL OR TRIM(p_email) = '' THEN
        RAISE EXCEPTION 'Email parameter cannot be empty.';
    END IF;

    v_norm_email := LOWER(TRIM(p_email));

    SELECT u.id, u.password_hash, u.is_active
    INTO v_user_id, v_password_hash, v_is_active
    FROM public.users u
    WHERE u.email = v_norm_email;

    IF v_user_id IS NOT NULL THEN
        RETURN QUERY SELECT v_user_id, v_password_hash, v_is_active;
    ELSE
        -- Return constant dummy hash to neutralize user enumeration timing oracle
        RETURN QUERY SELECT
            '00000000-0000-0000-0000-000000000000'::UUID,
            '$argon2id$v=19$m=65536,t=3,p=4$dGVzdHNhbHR2YWx1ZTE2$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'::TEXT,
            false;
    END IF;
END;
$$;

-- 9.2 Initiate Login Challenge (Returns ephemeral challenge binding user identity; NEVER returns password_hash)
CREATE OR REPLACE FUNCTION public.veltrix_auth_challenge_request(
    p_email TEXT
)
RETURNS TABLE (
    challenge_id UUID,
    user_id UUID,
    nonce TEXT,
    auth_secret TEXT,
    expires_at TIMESTAMPTZ
)
LANGUAGE plpgsql
SECURITY DEFINER
VOLATILE
SET search_path = public, pg_temp
AS $$
DECLARE
    v_norm_email TEXT;
    v_user_id UUID;
    v_is_active BOOLEAN;
    v_challenge_id UUID;
    v_nonce TEXT;
    v_auth_secret TEXT;
    v_expires_at TIMESTAMPTZ;
BEGIN
    IF p_email IS NULL OR TRIM(p_email) = '' THEN
        RAISE EXCEPTION 'Email parameter cannot be empty.';
    END IF;

    v_norm_email := LOWER(TRIM(p_email));

    SELECT u.id, u.is_active
    INTO v_user_id, v_is_active
    FROM public.users u
    WHERE u.email = v_norm_email;

    IF v_user_id IS NOT NULL AND v_is_active IS TRUE THEN
        v_challenge_id := gen_random_uuid();
        v_nonce := encode(gen_random_bytes(32), 'hex');
        v_auth_secret := encode(gen_random_bytes(32), 'hex');
        v_expires_at := NOW() + INTERVAL '60 seconds';

        INSERT INTO public.auth_login_challenges (
            challenge_id,
            user_id,
            nonce,
            auth_secret,
            created_at,
            expires_at,
            is_consumed
        ) VALUES (
            v_challenge_id,
            v_user_id,
            v_nonce,
            v_auth_secret,
            NOW(),
            v_expires_at,
            false
        );

        RETURN QUERY SELECT v_challenge_id, v_user_id, v_nonce, v_auth_secret, v_expires_at;
    ELSE
        -- Return constant dummy challenge to neutralize user enumeration timing oracle
        v_challenge_id := gen_random_uuid();
        v_nonce := encode(digest(v_norm_email::bytea, 'sha256'), 'hex');
        v_auth_secret := encode(digest((v_norm_email || ':dummy_secret')::bytea, 'sha256'), 'hex');
        v_expires_at := NOW() + INTERVAL '60 seconds';
        RETURN QUERY SELECT
            v_challenge_id,
            '00000000-0000-0000-0000-000000000000'::UUID,
            v_nonce,
            v_auth_secret,
            v_expires_at;
    END IF;
END;
$$;

-- 9.3 Create Session (Validates challenge & cryptographic assertion; derives target user identity)
-- Execution restricted strictly to veltrix_auth; veltrix_app CANNOT execute.
CREATE OR REPLACE FUNCTION public.veltrix_session_create(
    p_challenge_id UUID,
    p_auth_assertion TEXT,
    p_session_token_hash TEXT,
    p_active_org_id UUID,
    p_expires_at TIMESTAMPTZ,
    p_ip_address TEXT DEFAULT '127.0.0.1',
    p_user_agent TEXT DEFAULT 'unknown'
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
VOLATILE
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_id UUID;
    v_nonce TEXT;
    v_auth_secret TEXT;
    v_challenge_expires TIMESTAMPTZ;
    v_is_consumed BOOLEAN;
    v_user_active BOOLEAN;
    v_expected_assertion TEXT;
    v_membership_exists BOOLEAN;
BEGIN
    -- 1. Format validation on session token hash
    IF p_session_token_hash IS NULL OR p_session_token_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'Invalid session token hash format. Must be 64-char lowercase hex SHA-256 digest.';
    END IF;

    -- 2. Validate expiration bounds: must be future, capped at 30 days maximum lifetime
    IF p_expires_at IS NULL OR p_expires_at <= NOW() THEN
        RAISE EXCEPTION 'Session expiration must be in the future.';
    END IF;
    IF p_expires_at > NOW() + INTERVAL '30 days' THEN
        RAISE EXCEPTION 'Session expiration exceeds maximum allowable lifetime (30 days).';
    END IF;

    -- 3. Lock and retrieve challenge row under exclusive row lock
    SELECT c.user_id, c.nonce, c.auth_secret, c.expires_at, c.is_consumed
    INTO v_user_id, v_nonce, v_auth_secret, v_challenge_expires, v_is_consumed
    FROM public.auth_login_challenges c
    WHERE c.challenge_id = p_challenge_id
    FOR UPDATE;

    IF v_user_id IS NULL THEN
        RAISE EXCEPTION 'Authentication challenge not found or invalid.';
    END IF;

    IF v_is_consumed IS TRUE THEN
        RAISE EXCEPTION 'Authentication challenge has already been consumed. Replay rejected.';
    END IF;

    IF v_challenge_expires <= NOW() THEN
        RAISE EXCEPTION 'Authentication challenge has expired.';
    END IF;

    -- 4. Mark challenge consumed immediately to prevent replay races
    UPDATE public.auth_login_challenges
    SET is_consumed = true
    WHERE challenge_id = p_challenge_id;

    -- 5. Verify user active status
    SELECT u.is_active
    INTO v_user_active
    FROM public.users u
    WHERE u.id = v_user_id;

    IF v_user_active IS NOT TRUE THEN
        RAISE EXCEPTION 'Cannot create session for inactive or deactivated user.';
    END IF;

    -- 6. Verify cryptographic authentication assertion
    -- Assertion cryptographically binds challenge_id, user_id, nonce, session_token_hash, and active_org_id using the ephemeral auth_secret
    v_expected_assertion := encode(
        hmac(
            (p_challenge_id::text || ':' || v_user_id::text || ':' || v_nonce || ':' || p_session_token_hash || ':' || COALESCE(p_active_org_id::text, 'none'))::bytea,
            v_auth_secret::bytea,
            'sha256'
        ),
        'hex'
    );

    IF p_auth_assertion IS NULL OR p_auth_assertion <> v_expected_assertion THEN
        RAISE EXCEPTION 'Invalid authentication assertion. Verification failed. Fail closed.';
    END IF;

    -- 7. Verify active organization membership if active_org_id requested
    IF p_active_org_id IS NOT NULL THEN
        SELECT EXISTS (
            SELECT 1
            FROM public.organization_memberships m
            JOIN public.organizations o ON o.id = m.org_id
            WHERE m.user_id = v_user_id
              AND m.org_id = p_active_org_id
              AND o.status = 'ACTIVE'
        ) INTO v_membership_exists;

        IF NOT v_membership_exists THEN
            RAISE EXCEPTION 'User does not hold an active membership in requested active organization.';
        END IF;
    END IF;

    -- 8. Insert session with derived user_id (caller cannot override user_id)
    INSERT INTO public.sessions (
        id,
        user_id,
        active_org_id,
        created_at,
        last_activity_at,
        expires_at,
        ip_address,
        user_agent,
        is_revoked
    ) VALUES (
        p_session_token_hash,
        v_user_id,
        p_active_org_id,
        NOW(),
        NOW(),
        p_expires_at,
        COALESCE(p_ip_address, '127.0.0.1'),
        COALESCE(p_user_agent, 'unknown'),
        false
    );

    RETURN true;
END;
$$;

-- 9.4 Resolve Session (Minimal identity projection: excludes email and full_name)
CREATE OR REPLACE FUNCTION public.veltrix_auth_resolve_session(
    p_session_token_hash TEXT
)
RETURNS TABLE (
    session_id TEXT,
    user_id UUID,
    is_platform_admin BOOLEAN,
    active_org_id UUID,
    created_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    last_activity_at TIMESTAMPTZ
)
LANGUAGE sql
SECURITY DEFINER
STABLE
SET search_path = public, pg_temp
AS $$
    SELECT
        s.id AS session_id,
        u.id AS user_id,
        u.is_platform_admin,
        s.active_org_id,
        s.created_at,
        s.expires_at,
        s.last_activity_at
    FROM public.sessions s
    JOIN public.users u ON u.id = s.user_id
    WHERE s.id = p_session_token_hash
      AND s.is_revoked = false
      AND s.expires_at > NOW()
      AND u.is_active = true;
$$;

-- 9.5 Touch Session Activity (Row locked; revalidates expiry bounds & 30-day ceiling)
CREATE OR REPLACE FUNCTION public.veltrix_session_touch(
    p_session_token_hash TEXT,
    p_new_expires_at TIMESTAMPTZ
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
VOLATILE
SET search_path = public, pg_temp
AS $$
DECLARE
    v_created_at TIMESTAMPTZ;
    v_is_revoked BOOLEAN;
    v_current_expires TIMESTAMPTZ;
    v_rows_updated INTEGER;
BEGIN
    IF p_session_token_hash IS NULL OR p_session_token_hash !~ '^[0-9a-f]{64}$' THEN
        RETURN false;
    END IF;

    -- Lock row to eliminate race conditions with concurrent touch or revoke
    SELECT s.created_at, s.is_revoked, s.expires_at
    INTO v_created_at, v_is_revoked, v_current_expires
    FROM public.sessions s
    WHERE s.id = p_session_token_hash
    FOR UPDATE;

    IF v_created_at IS NULL OR v_is_revoked IS TRUE OR v_current_expires <= NOW() THEN
        RETURN false;
    END IF;

    -- Security bounds on new_expires_at:
    -- 1. Must be strictly future
    -- 2. Cannot exceed absolute session cap of 30 days from creation
    -- 3. Cannot extend idle timeout beyond 24 hours from current timestamp
    IF p_new_expires_at <= NOW() OR
       p_new_expires_at > v_created_at + INTERVAL '30 days' OR
       p_new_expires_at > NOW() + INTERVAL '24 hours' THEN
        RETURN false;
    END IF;

    UPDATE public.sessions
    SET last_activity_at = NOW(),
        expires_at = p_new_expires_at
    WHERE id = p_session_token_hash
      AND is_revoked = false
      AND expires_at > NOW();

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;
    RETURN v_rows_updated = 1;
END;
$$;

-- 9.6 Rotate Session Token (Atomic row lock FOR UPDATE; revalidates active user, bounds & org membership)
CREATE OR REPLACE FUNCTION public.veltrix_session_rotate(
    p_old_token_hash TEXT,
    p_new_token_hash TEXT,
    p_new_active_org_id UUID DEFAULT NULL
)
RETURNS BOOLEAN
LANGUAGE plpgsql
SECURITY DEFINER
VOLATILE
SET search_path = public, pg_temp
AS $$
DECLARE
    v_user_id UUID;
    v_created_at TIMESTAMPTZ;
    v_current_expires TIMESTAMPTZ;
    v_is_revoked BOOLEAN;
    v_user_active BOOLEAN;
    v_membership_exists BOOLEAN;
    v_updated_rows INTEGER;
BEGIN
    -- 1. Format validations
    IF p_old_token_hash IS NULL OR p_old_token_hash !~ '^[0-9a-f]{64}$' THEN
        RETURN false;
    END IF;
    IF p_new_token_hash IS NULL OR p_new_token_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'New session token hash is invalid format.';
    END IF;
    IF p_old_token_hash = p_new_token_hash THEN
        RAISE EXCEPTION 'New session token hash must be distinct from old session token hash.';
    END IF;

    -- 2. Collision check
    IF EXISTS (SELECT 1 FROM public.sessions WHERE id = p_new_token_hash) THEN
        RAISE EXCEPTION 'Target session token hash already exists. Refusing to rotate.';
    END IF;

    -- 3. Exclusive row lock on the target session row
    SELECT s.user_id, s.created_at, s.expires_at, s.is_revoked
    INTO v_user_id, v_created_at, v_current_expires, v_is_revoked
    FROM public.sessions s
    WHERE s.id = p_old_token_hash
    FOR UPDATE;

    IF v_user_id IS NULL THEN
        RETURN false;
    END IF;

    -- Re-validate under row lock: session must not be revoked and must not be expired
    IF v_is_revoked IS TRUE OR v_current_expires <= NOW() THEN
        RETURN false;
    END IF;

    -- Verify user remains active under lock
    SELECT u.is_active INTO v_user_active
    FROM public.users u
    WHERE u.id = v_user_id;

    IF v_user_active IS NOT TRUE THEN
        UPDATE public.sessions SET is_revoked = true WHERE id = p_old_token_hash;
        RETURN false;
    END IF;

    -- Verify absolute session ceiling (must not exceed 30 days from creation)
    IF v_current_expires > v_created_at + INTERVAL '30 days' THEN
        UPDATE public.sessions SET is_revoked = true WHERE id = p_old_token_hash;
        RETURN false;
    END IF;

    -- 4. Verify target organization membership under lock if specified
    IF p_new_active_org_id IS NOT NULL THEN
        SELECT EXISTS (
            SELECT 1
            FROM public.organization_memberships m
            JOIN public.organizations o ON o.id = m.org_id
            WHERE m.user_id = v_user_id
              AND m.org_id = p_new_active_org_id
              AND o.status = 'ACTIVE'
        ) INTO v_membership_exists;

        IF NOT v_membership_exists THEN
            RAISE EXCEPTION 'User does not hold active membership in target organization.';
        END IF;

        UPDATE public.sessions
        SET id = p_new_token_hash,
            active_org_id = p_new_active_org_id,
            last_activity_at = NOW()
        WHERE id = p_old_token_hash
          AND is_revoked = false
          AND expires_at > NOW();
    ELSE
        UPDATE public.sessions
        SET id = p_new_token_hash,
            last_activity_at = NOW()
        WHERE id = p_old_token_hash
          AND is_revoked = false
          AND expires_at > NOW();
    END IF;

    GET DIAGNOSTICS v_updated_rows = ROW_COUNT;
    IF v_updated_rows <> 1 THEN
        RETURN false;
    END IF;

    RETURN true;
END;
$$;

-- 9.7 Revoke Single Session (Requires token digest proof)
CREATE OR REPLACE FUNCTION public.veltrix_session_revoke(
    p_session_token_hash TEXT
)
RETURNS BOOLEAN
LANGUAGE sql
SECURITY DEFINER
VOLATILE
SET search_path = public, pg_temp
AS $$
    UPDATE public.sessions
    SET is_revoked = true
    WHERE id = p_session_token_hash
      AND is_revoked = false
    RETURNING true;
$$;

-- 9.8 Revoke All User Sessions (Requires authenticated caller session; authorizes self or platform admin)
CREATE OR REPLACE FUNCTION public.veltrix_session_revoke_all_for_user(
    p_caller_session_token_hash TEXT,
    p_target_user_id UUID
)
RETURNS INTEGER
LANGUAGE plpgsql
SECURITY DEFINER
VOLATILE
SET search_path = public, pg_temp
AS $$
DECLARE
    v_caller_user_id UUID;
    v_caller_is_platform_admin BOOLEAN;
    v_count INTEGER;
BEGIN
    IF p_caller_session_token_hash IS NULL OR p_caller_session_token_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'Caller must provide a valid session token hash.';
    END IF;

    -- Resolve caller identity and administrative authorization
    SELECT s.user_id, u.is_platform_admin
    INTO v_caller_user_id, v_caller_is_platform_admin
    FROM public.sessions s
    JOIN public.users u ON u.id = s.user_id
    WHERE s.id = p_caller_session_token_hash
      AND s.is_revoked = false
      AND s.expires_at > NOW()
      AND u.is_active = true;

    IF v_caller_user_id IS NULL THEN
        RAISE EXCEPTION 'Caller session is invalid, expired, or deactivated.';
    END IF;

    -- Authorization check: Caller must be the target user OR a platform administrator
    IF v_caller_user_id <> p_target_user_id AND v_caller_is_platform_admin IS NOT TRUE THEN
        RAISE EXCEPTION 'Access denied: caller cannot revoke sessions for other users.';
    END IF;

    UPDATE public.sessions
    SET is_revoked = true
    WHERE user_id = p_target_user_id
      AND is_revoked = false;

    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count;
END;
$$;

-- 9.9 Verify Organization Membership (Derives user from token digest; returns normalized role)
CREATE OR REPLACE FUNCTION public.veltrix_auth_verify_membership(
    p_session_token_hash TEXT,
    p_requested_org_id UUID
)
RETURNS TABLE (
    membership_id UUID,
    user_id UUID,
    org_id UUID,
    role TEXT,
    created_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ
)
LANGUAGE sql
SECURITY DEFINER
STABLE
SET search_path = public, pg_temp
AS $$
    SELECT
        m.id AS membership_id,
        m.user_id,
        m.org_id,
        public.veltrix_auth_normalize_role(m.role) AS role,
        m.created_at,
        m.updated_at
    FROM public.sessions s
    JOIN public.users u ON u.id = s.user_id
    JOIN public.organizations o ON o.id = p_requested_org_id
    JOIN public.organization_memberships m ON m.user_id = u.id AND m.org_id = o.id
    WHERE s.id = p_session_token_hash
      AND s.is_revoked = false
      AND s.expires_at > NOW()
      AND u.is_active = true
      AND o.status = 'ACTIVE';
$$;

-- 9.10 List Authenticated User's Organizations (Derives user from token digest; returns normalized role)
CREATE OR REPLACE FUNCTION public.veltrix_auth_list_user_organizations(
    p_session_token_hash TEXT
)
RETURNS TABLE (
    org_id UUID,
    org_name TEXT,
    org_slug TEXT,
    default_currency CHAR(3),
    membership_id UUID,
    role TEXT
)
LANGUAGE sql
SECURITY DEFINER
STABLE
SET search_path = public, pg_temp
AS $$
    SELECT
        o.id AS org_id,
        o.name AS org_name,
        o.slug AS org_slug,
        o.default_currency,
        m.id AS membership_id,
        public.veltrix_auth_normalize_role(m.role) AS role
    FROM public.sessions s
    JOIN public.users u ON u.id = s.user_id
    JOIN public.organization_memberships m ON m.user_id = u.id
    JOIN public.organizations o ON o.id = m.org_id
    WHERE s.id = p_session_token_hash
      AND s.is_revoked = false
      AND s.expires_at > NOW()
      AND u.is_active = true
      AND o.status = 'ACTIVE'
    ORDER BY o.name ASC;
$$;

-- ---------------------------------------------------------------------------
-- 10. Assign Function Ownership to veltrix_auth_definer
-- ---------------------------------------------------------------------------
ALTER FUNCTION public.veltrix_auth_normalize_role(TEXT) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_auth_get_verifier(TEXT) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_auth_challenge_request(TEXT) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_session_create(UUID, TEXT, TEXT, UUID, TIMESTAMPTZ, TEXT, TEXT) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_auth_resolve_session(TEXT) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_session_touch(TEXT, TIMESTAMPTZ) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_session_rotate(TEXT, TEXT, UUID) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_session_revoke(TEXT) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_session_revoke_all_for_user(TEXT, UUID) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_auth_verify_membership(TEXT, UUID) OWNER TO veltrix_auth_definer;
ALTER FUNCTION public.veltrix_auth_list_user_organizations(TEXT) OWNER TO veltrix_auth_definer;

-- ---------------------------------------------------------------------------
-- 11. Execution Privileges: Strict Trust Boundary Enforcement
-- ---------------------------------------------------------------------------

-- 11.1 Revoke ALL execution privileges from PUBLIC across all functions
REVOKE ALL ON FUNCTION public.veltrix_auth_normalize_role(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_auth_get_verifier(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_auth_challenge_request(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_session_create(UUID, TEXT, TEXT, UUID, TIMESTAMPTZ, TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_auth_resolve_session(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_session_touch(TEXT, TIMESTAMPTZ) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_session_rotate(TEXT, TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_session_revoke(TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_session_revoke_all_for_user(TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_auth_verify_membership(TEXT, UUID) FROM PUBLIC;
REVOKE ALL ON FUNCTION public.veltrix_auth_list_user_organizations(TEXT) FROM PUBLIC;

-- 11.2 Authentication Boundary Functions:
-- Granted STRICTLY to veltrix_auth; explicitly REVOKED from veltrix_app.
GRANT EXECUTE ON FUNCTION public.veltrix_auth_get_verifier(TEXT) TO veltrix_auth;
REVOKE ALL ON FUNCTION public.veltrix_auth_get_verifier(TEXT) FROM veltrix_app;

GRANT EXECUTE ON FUNCTION public.veltrix_auth_challenge_request(TEXT) TO veltrix_auth;
REVOKE ALL ON FUNCTION public.veltrix_auth_challenge_request(TEXT) FROM veltrix_app;

GRANT EXECUTE ON FUNCTION public.veltrix_session_create(UUID, TEXT, TEXT, UUID, TIMESTAMPTZ, TEXT, TEXT) TO veltrix_auth;
REVOKE ALL ON FUNCTION public.veltrix_session_create(UUID, TEXT, TEXT, UUID, TIMESTAMPTZ, TEXT, TEXT) FROM veltrix_app;

-- 11.3 Operational Session Management Functions:
-- Granted to veltrix_app for feature-query execution, and to veltrix_auth.
GRANT EXECUTE ON FUNCTION public.veltrix_auth_normalize_role(TEXT) TO veltrix_app, veltrix_auth;
GRANT EXECUTE ON FUNCTION public.veltrix_auth_resolve_session(TEXT) TO veltrix_app, veltrix_auth;
GRANT EXECUTE ON FUNCTION public.veltrix_session_touch(TEXT, TIMESTAMPTZ) TO veltrix_app, veltrix_auth;
GRANT EXECUTE ON FUNCTION public.veltrix_session_rotate(TEXT, TEXT, UUID) TO veltrix_app, veltrix_auth;
GRANT EXECUTE ON FUNCTION public.veltrix_session_revoke(TEXT) TO veltrix_app, veltrix_auth;
GRANT EXECUTE ON FUNCTION public.veltrix_session_revoke_all_for_user(TEXT, UUID) TO veltrix_app, veltrix_auth;
GRANT EXECUTE ON FUNCTION public.veltrix_auth_verify_membership(TEXT, UUID) TO veltrix_app, veltrix_auth;
GRANT EXECUTE ON FUNCTION public.veltrix_auth_list_user_organizations(TEXT) TO veltrix_app, veltrix_auth;
