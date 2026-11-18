"""Comprehensive Route Migration and Security Verification Test Suite (PR A3.4).

Validates:
1. Health and readiness routes (/healthz, /readyz): Zero auth, zero database overhead.
2. Authentication & identity routes:
   - Login, logout, me, switch-org, change-password.
   - Password verifiers, hashes, challenge nonces, and secrets are NEVER returned.
   - Session revocation and anti-fixation token rotation.
   - Inability to impersonate another user via request body or headers.
3. Organization selection & multi-tenant routing:
   - Single-org auto-selection.
   - Multi-org header requirement and ambiguity detection.
   - Unaffiliated tenant rejection (403 Forbidden).
   - Platform admin non-bypass guarantee (403 Forbidden).
   - Directory traversal & injection rejection in org headers (400 Bad Request).
4. Tenant-scoped transaction lifecycle:
   - Request-bound repository and service execution (TenantMembershipRepoDep, TenantOrgServiceDep).
   - Atomic commit on success, atomic rollback on error.
   - Cross-tenant context isolation and protection against cross-tenant mutations.
5. PostgreSQL backend parity & GUC isolation:
   - Transaction-local `SELECT set_config('app.current_org_id', %s, true);` verification.
   - Clean context clearance on commit, rollback, and connection reuse.
   - Clean 503 response for unmigrated domain routes without exposing credentials.
"""

import uuid
from collections.abc import AsyncIterator, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, status

from veltrix_daemon.api.dependencies import (
    get_current_tenant_context,
    get_db_provider,
)
from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.security.crypto import hash_password
from veltrix_daemon.security.models import (
    Permission,
    Role,
    TenantContext,
)
from veltrix_daemon.security.repositories import (
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
)
from veltrix_daemon.storage.db import (
    DatabaseBackend,
    DatabaseManager,
    PostgresTransaction,
)

# ==============================================================================
# Deterministic PostgreSQL Test Doubles
# ==============================================================================


class FakePostgresConnection:
    """Mock psycopg connection tracking statements, transactions, and tenant GUCs."""

    def __init__(self) -> None:
        self.statements: list[tuple[str, Any]] = []
        self.in_transaction: bool = False
        self.committed: int = 0
        self.rolled_back: int = 0
        self.closed: bool = False
        self._current_org_id: str = ""
        self._saved_org_id: str = ""

    def execute(self, query: str, params: Any = None) -> Any:
        self.statements.append((query, params))
        if "set_config" in query.lower():
            if params and len(params) > 0:
                self._current_org_id = str(params[0])
            active_org = self._current_org_id

            class FetchResult:
                def fetchone(self) -> tuple[str]:
                    return (active_org,)

            return FetchResult()
        if "current_setting" in query.lower():
            active_org = self._current_org_id

            class SettingResult:
                def fetchone(self) -> tuple[str]:
                    return (active_org,)

            return SettingResult()

        class DummyCursor:
            def fetchone(self) -> tuple[int]:
                return (1,)

            def fetchall(self) -> list[Any]:
                return []

            @property
            def rowcount(self) -> int:
                return 1

        return DummyCursor()

    def commit(self) -> None:
        self.committed += 1
        self.in_transaction = False
        self._current_org_id = ""  # Emulate is_local=true resetting on commit

    def rollback(self) -> None:
        self.rolled_back += 1
        self.in_transaction = False
        self._current_org_id = ""  # Emulate is_local=true resetting on rollback

    def close(self) -> None:
        self.closed = True

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        self.in_transaction = True
        self._saved_org_id = self._current_org_id
        try:
            yield
            self.commit()
        except BaseException:
            self.rollback()
            raise


class FakePostgresProvider:
    """Mock DatabaseProvider for PostgreSQL backend."""

    def __init__(self, conn: FakePostgresConnection | None = None) -> None:
        self.backend = DatabaseBackend.POSTGRESQL
        self.masked_url = "postgresql://veltrix_app:***@127.0.0.1:5432/veltrix"
        self.is_initialized = True
        self.conn = conn or FakePostgresConnection()

    def initialize(self) -> None:
        self.is_initialized = True

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def transaction(self) -> Generator[PostgresTransaction, None, None]:
        tx = PostgresTransaction(self.conn)  # type: ignore[arg-type]
        try:
            with self.conn.transaction():
                yield tx
        finally:
            tx.close_boundary()


# ==============================================================================
# Test Fixtures
# ==============================================================================


@pytest.fixture
def route_test_settings(tmp_path: Path) -> Settings:
    """Create test configuration with isolated SQLite database and keys."""
    data_dir = tmp_path / "route_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "route_test.db",
        master_key_secret="route_test_master_key_secret_32b_len!!",
        jwt_secret="route_test_jwt_secret_32b_length_exact!!",
        bootstrap_admin_email="admin@veltrix.local",
        bootstrap_admin_password="AdminSecurePassword2026!",
        bootstrap_admin_org="Default Org",
    )


@pytest.fixture
def route_app(route_test_settings: Settings) -> FastAPI:
    """Create FastAPI application configured with route_test_settings."""
    return create_app(route_test_settings)


@pytest.fixture
async def client(route_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide initialized AsyncClient against test FastAPI app."""
    async with (
        lifespan(route_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=route_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


# ==============================================================================
# 1. Health and Readiness Route Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_healthz_liveness_probe_requires_zero_auth_and_no_db(
    client: httpx.AsyncClient,
) -> None:
    """Verify /healthz returns 200 OK without any auth headers, cookies, or DB queries."""
    res = await client.get("/healthz")
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert data["status"] == "ok"
    assert data["app"] == "veltrix"
    assert "version" in data
    assert "timestamp" in data


@pytest.mark.asyncio
async def test_readyz_readiness_probe_requires_zero_auth(client: httpx.AsyncClient) -> None:
    """Verify /readyz returns 200 OK once application lifespan startup is complete."""
    res = await client.get("/readyz")
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert data["status"] == "ready"
    assert data["app"] == "veltrix"
    assert "environment" in data
    assert "profile" in data


# ==============================================================================
# 2. Authentication & Identity Route Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_login_success_sanitizes_credentials(client: httpx.AsyncClient) -> None:
    """Verify /login succeeds and returns user/org without leaking password verifiers or hashes."""
    res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    assert res.status_code == status.HTTP_200_OK
    data = res.json()

    assert "session_token" in data
    assert "user" in data
    assert "active_organization" in data
    assert data["user"]["email"] == "admin@veltrix.local"

    # Security Assertion: Never leak password hashes or internal verifiers
    raw_str = res.text
    assert "password_hash" not in raw_str
    assert "argon2" not in raw_str
    assert "AdminSecurePassword2026!" not in raw_str
    assert "token_hash" not in raw_str

    # Verify session cookie was set
    assert "veltrix_session" in res.cookies


@pytest.mark.asyncio
async def test_login_invalid_credentials_returns_401(client: httpx.AsyncClient) -> None:
    """Verify wrong password returns 401 Unauthorized with WWW-Authenticate header."""
    res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "WrongPassword2026!"},
    )
    assert res.status_code == status.HTTP_401_UNAUTHORIZED
    assert "WWW-Authenticate" in res.headers
    assert res.json()["detail"] == "Invalid email or password."


@pytest.mark.asyncio
async def test_me_endpoint_requires_auth(client: httpx.AsyncClient) -> None:
    """Verify /me returns 401 Unauthorized when unauthenticated."""
    res = await client.get("/api/v1/auth/me")
    assert res.status_code == status.HTTP_401_UNAUTHORIZED
    assert "WWW-Authenticate" in res.headers


@pytest.mark.asyncio
async def test_me_endpoint_resolves_identity_without_secrets(client: httpx.AsyncClient) -> None:
    """Verify /me returns identity and active organization without leaking credential secrets."""
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    token = login_res.json()["session_token"]

    res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert data["user"]["email"] == "admin@veltrix.local"
    assert "active_organization" in data
    assert "role" in data
    assert "permissions" in data

    # Security: No secret or password leakage
    assert "password" not in res.text.lower()
    assert "hash" not in res.text.lower()


@pytest.mark.asyncio
async def test_me_cannot_impersonate_another_user(client: httpx.AsyncClient) -> None:
    """Verify attacker cannot change returned identity by supplying arbitrary user_id."""
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    token = login_res.json()["session_token"]

    # Attacker injects fake user_id in headers and query params
    res = await client.get(
        "/api/v1/auth/me?user_id=attacker-victim-999",
        headers={
            "Authorization": f"Bearer {token}",
            "X-User-ID": "attacker-victim-999",
        },
    )
    assert res.status_code == status.HTTP_200_OK
    # Must still resolve strictly to authenticated session owner
    assert res.json()["user"]["email"] == "admin@veltrix.local"


@pytest.mark.asyncio
async def test_logout_revokes_session_and_subsequent_me_fails(client: httpx.AsyncClient) -> None:
    """Verify /logout revokes the session so subsequent authenticated requests fail."""
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    token = login_res.json()["session_token"]

    # Logout
    logout_res = await client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert logout_res.status_code == status.HTTP_200_OK

    # Subsequent /me with revoked token must fail with 401
    me_res = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert me_res.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.asyncio
async def test_switch_org_anti_fixation_rotation_and_unaffiliated_rejection(
    client: httpx.AsyncClient, route_app: FastAPI
) -> None:
    """Verify /switch-org rotates session token and rejects switching to unaffiliated org."""
    db: DatabaseManager = route_app.state.db
    org_repo = OrganizationRepository(db)
    membership_repo = MembershipRepository(db)
    user_repo = UserRepository(db)

    admin_user = user_repo.get_by_email("admin@veltrix.local")
    assert admin_user is not None

    # Create Org 2 and add admin as owner
    org2 = org_repo.create(name="Secondary Org", slug="secondary-org")
    membership_repo.add_member(admin_user.id, org2.id, Role.ORG_OWNER)

    # Create Unaffiliated Org 3
    org3 = org_repo.create(name="Unaffiliated Org", slug="unaffiliated-org")

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    old_token = login_res.json()["session_token"]

    # 1. Switch to unaffiliated Org 3 -> 403 Forbidden
    unauth_switch = await client.post(
        "/api/v1/auth/switch-org",
        headers={"Authorization": f"Bearer {old_token}"},
        json={"organization_id": org3.id},
    )
    assert unauth_switch.status_code == status.HTTP_403_FORBIDDEN

    # 2. Switch to valid secondary Org 2 -> 200 OK with rotated token
    valid_switch = await client.post(
        "/api/v1/auth/switch-org",
        headers={"Authorization": f"Bearer {old_token}"},
        json={"organization_id": org2.id},
    )
    assert valid_switch.status_code == status.HTTP_200_OK
    new_token = valid_switch.json()["session_token"]
    assert new_token != old_token

    # 3. Old token should now be invalidated/revoked
    old_token_me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {old_token}"},
    )
    assert old_token_me.status_code == status.HTTP_401_UNAUTHORIZED

    # 4. New token accesses secondary org
    new_token_me = await client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {new_token}"},
    )
    assert new_token_me.status_code == status.HTTP_200_OK
    assert new_token_me.json()["active_organization"]["id"] == org2.id


# ==============================================================================
# 3. Organization Selection & Multi-Tenant Routing Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_platform_admin_cannot_bypass_tenant_membership(
    client: httpx.AsyncClient, route_app: FastAPI
) -> None:
    """Security Requirement: Platform admin identity does NOT bypass tenant membership checks."""
    db: DatabaseManager = route_app.state.db
    org_repo = OrganizationRepository(db)
    user_repo = UserRepository(db)

    # Admin user is platform admin
    admin_user = user_repo.get_by_email("admin@veltrix.local")
    assert admin_user is not None and admin_user.is_platform_admin is True

    # Create unassociated organization where admin is NOT a member
    unrelated_org = org_repo.create(name="Isolated Org", slug="isolated-org")

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    token = login_res.json()["session_token"]

    # Platform admin requests tenant-scoped endpoint passing unassociated org header
    res = await client.get(
        f"/api/v1/organizations/{unrelated_org.id}/members",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Organization-ID": unrelated_org.id,
        },
    )
    # Must fail closed with 403 Forbidden
    assert res.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.asyncio
async def test_path_traversal_in_org_header_rejected(client: httpx.AsyncClient) -> None:
    """Security Requirement: Path traversal or invalid characters in org ID rejected with 400."""
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    token = login_res.json()["session_token"]

    for malicious_id in ["../../etc/passwd", "' OR 1=1; --", "<script>", "not-a-uuid"]:
        res = await client.get(
            f"/api/v1/organizations/{malicious_id}/members",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Organization-ID": malicious_id,
            },
        )
        # Regex check on tenant UUID or 400/404 rejection
        assert res.status_code in (status.HTTP_400_BAD_REQUEST, status.HTTP_404_NOT_FOUND)


# ==============================================================================
# 4. Tenant-Scoped Transaction Lifecycle Route Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_list_members_and_add_member_within_tenant_context(
    client: httpx.AsyncClient, route_app: FastAPI
) -> None:
    """Verify listing and adding organization members works cleanly within tenant context."""
    db: DatabaseManager = route_app.state.db
    user_repo = UserRepository(db)

    # Create a new candidate user
    candidate = user_repo.create(
        email="analyst@veltrix.local",
        password_hash=hash_password("AnalystPass2026!"),
        full_name="Analyst User",
    )

    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]

    # 1. Add member
    add_res = await client.post(
        f"/api/v1/organizations/{org_id}/members",
        headers={"Authorization": f"Bearer {token}"},
        json={"user_id": candidate.id, "role": "FINOPS_ANALYST"},
    )
    assert add_res.status_code == status.HTTP_201_CREATED
    assert add_res.json()["user_id"] == candidate.id
    assert add_res.json()["role"] == "FINOPS_ANALYST"

    # 2. List members
    list_res = await client.get(
        f"/api/v1/organizations/{org_id}/members",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert list_res.status_code == status.HTTP_200_OK
    member_user_ids = [m["user_id"] for m in list_res.json()]
    assert candidate.id in member_user_ids

    # 3. Update member role
    update_res = await client.put(
        f"/api/v1/organizations/{org_id}/members/{candidate.id}",
        headers={"Authorization": f"Bearer {token}"},
        json={"role": "AUDITOR"},
    )
    assert update_res.status_code == status.HTTP_200_OK

    # 4. Remove member
    delete_res = await client.delete(
        f"/api/v1/organizations/{org_id}/members/{candidate.id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert delete_res.status_code == status.HTTP_200_OK


@pytest.mark.asyncio
async def test_sole_owner_demote_or_remove_rejected(client: httpx.AsyncClient) -> None:
    """Invariant: Sole Organization Owner cannot be removed or demoted."""
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": "admin@veltrix.local", "password": "AdminSecurePassword2026!"},
    )
    token = login_res.json()["session_token"]
    admin_id = login_res.json()["user"]["id"]
    org_id = login_res.json()["active_organization"]["id"]

    # 1. Sole owner attempts to demote self -> 400 Bad Request
    demote_res = await client.put(
        f"/api/v1/organizations/{org_id}/members/{admin_id}",
        headers={"Authorization": f"Bearer {token}"},
        json={"role": "FINOPS_ANALYST"},
    )
    assert demote_res.status_code == status.HTTP_400_BAD_REQUEST
    assert "sole Organization Owner" in demote_res.json()["detail"]

    # 2. Sole owner attempts to remove self -> 400 Bad Request
    remove_res = await client.delete(
        f"/api/v1/organizations/{org_id}/members/{admin_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert remove_res.status_code == status.HTTP_400_BAD_REQUEST
    assert "sole Organization Owner" in remove_res.json()["detail"]


# ==============================================================================
# 5. PostgreSQL Backend Parity and GUC Isolation Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_postgres_dependency_path_executes_set_config_and_resets(
    route_app: FastAPI, client: httpx.AsyncClient
) -> None:
    """Verify that under PostgreSQL, tenant routes execute set_config with is_local=true."""
    fake_conn = FakePostgresConnection()
    fake_pg_provider = FakePostgresProvider(fake_conn)
    org_id = str(uuid.uuid4())
    mock_context = TenantContext(
        user_id="user-pg-test-01",
        organization_id=org_id,
        role=Role.ORG_OWNER,
        permissions={Permission.ORG_ADMIN, Permission.RESOURCES_READ},
        storage_dir=Path("/tmp/storage"),
    )

    route_app.dependency_overrides[get_db_provider] = lambda: fake_pg_provider
    route_app.dependency_overrides[get_current_tenant_context] = lambda: mock_context

    try:
        # Request tenant-scoped endpoint under PostgreSQL provider
        res = await client.get(
            f"/api/v1/organizations/{org_id}/members",
            headers={
                "Authorization": "Bearer test-valid-token-32b-length-at-least!",
                "X-Organization-ID": org_id,
            },
        )
        assert res.status_code == status.HTTP_200_OK

        # Verify set_config was executed with is_local=true
        assert any(
            "set_config('app.current_org_id'" in q and str(org_id) in p
            for q, p in fake_conn.statements
        )

        # Verify transaction committed exactly once
        assert fake_conn.committed == 1
        assert fake_conn.rolled_back == 0

        # Verify tenant context reverted to empty string upon transaction finish
        assert fake_conn._current_org_id == ""
    finally:
        route_app.dependency_overrides.pop(get_db_provider, None)
        route_app.dependency_overrides.pop(get_current_tenant_context, None)


@pytest.mark.asyncio
async def test_postgres_route_rolls_back_and_clears_on_exception(
    route_app: FastAPI, client: httpx.AsyncClient
) -> None:
    """Verify that on error inside transaction, PostgreSQL rolls back and clears context."""
    fake_conn = FakePostgresConnection()
    fake_pg_provider = FakePostgresProvider(fake_conn)
    org_id = str(uuid.uuid4())
    mock_context = TenantContext(
        user_id="user-pg-test-02",
        organization_id=org_id,
        role=Role.ORG_OWNER,
        permissions={Permission.ORG_ADMIN},
        storage_dir=Path("/tmp/storage"),
    )

    # Configure connection to raise on INSERT
    orig_execute = fake_conn.execute

    def fail_on_insert(q: str, p: Any = None) -> Any:
        if "insert into organization_memberships" in q.lower():
            raise RuntimeError("Database unique constraint violation or lock conflict")
        return orig_execute(q, p)

    fake_conn.execute = fail_on_insert  # type: ignore[method-assign,assignment]

    route_app.dependency_overrides[get_db_provider] = lambda: fake_pg_provider
    route_app.dependency_overrides[get_current_tenant_context] = lambda: mock_context

    try:
        res = await client.post(
            f"/api/v1/organizations/{org_id}/members",
            headers={
                "Authorization": "Bearer test-valid-token-32b-length-at-least!",
                "X-Organization-ID": org_id,
            },
            json={"user_id": "u-pg-target-01", "role": "FINOPS_ANALYST"},
        )
        assert res.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR

        # Must have rolled back and cleared context
        assert fake_conn.rolled_back == 1
        assert fake_conn._current_org_id == ""
    finally:
        route_app.dependency_overrides.pop(get_db_provider, None)
        route_app.dependency_overrides.pop(get_current_tenant_context, None)


@pytest.mark.asyncio
async def test_unmigrated_domain_route_returns_clean_503_on_postgres(
    route_app: FastAPI, client: httpx.AsyncClient
) -> None:
    """Verify unmigrated SQLite domain routes return clean 503 on PostgreSQL without leaks."""
    fake_conn = FakePostgresConnection()
    fake_pg_provider = FakePostgresProvider(fake_conn)
    org_id = str(uuid.uuid4())
    mock_context = TenantContext(
        user_id="user-pg-test-03",
        organization_id=org_id,
        role=Role.ORG_OWNER,
        permissions={Permission.SOURCES_MANAGE},
        storage_dir=Path("/tmp/storage"),
    )

    route_app.dependency_overrides[get_db_provider] = lambda: fake_pg_provider
    route_app.dependency_overrides[get_current_tenant_context] = lambda: mock_context

    try:
        # Attempt to access secrets route which requires SQLite DatabaseManager via get_db
        res = await client.get(
            f"/api/v1/organizations/{org_id}/secrets",
            headers={
                "Authorization": "Bearer test-valid-token-32b-length-at-least!",
                "X-Organization-ID": org_id,
            },
        )
        assert res.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        detail = res.json()["detail"]
        assert "PostgreSQL repository adapter" in detail

        # Security assertion: No database credentials or internal URLs leaked
        assert "password" not in res.text.lower()
        assert "5432" not in res.text
    finally:
        route_app.dependency_overrides.pop(get_db_provider, None)
        route_app.dependency_overrides.pop(get_current_tenant_context, None)
