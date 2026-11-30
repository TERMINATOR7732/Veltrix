"""Integration Tests for Organization Encrypted Secrets Management API (MS-02).

Validates:
- Storing secrets via AES-256-GCM envelope encryption.
- Verification that SQLite contains only encrypted ciphertext, nonces, and tags.
- Listing secret identifiers without exposing plaintext.
- Decrypting and revealing secrets with authentic AAD.
- Rejection of decryption when tampered AAD is supplied.
- Deleting secrets.
- Cross-tenant secret isolation (Org A cannot read Org B secrets).
- RBAC enforcement (role lacking sources:manage permission is rejected).
"""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.security.crypto import hash_password
from veltrix_daemon.security.models import Role
from veltrix_daemon.security.repositories import (
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
)
from veltrix_daemon.storage.db import DatabaseManager


@pytest.fixture
def secret_test_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for encrypted secret API testing."""
    data_dir = tmp_path / "secret_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "secret_test.db",
        master_key_secret="secret_test_master_key_passphrase_32b!",
        jwt_secret="secret_test_jwt_secret_passphrase_32b!",
        bootstrap_admin_email="admin@tenant-secrets.com",
        bootstrap_admin_password="SecretsAdminPass2026!",
        bootstrap_admin_org="Tenant Secrets",
    )


@pytest.fixture
def secret_app(secret_test_settings: Settings) -> FastAPI:
    """Create test application for secrets tests."""
    return create_app(secret_test_settings)


@pytest.fixture
async def secret_client(secret_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient against initialized test application."""
    async with (
        lifespan(secret_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=secret_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


@pytest.mark.asyncio
async def test_secret_encryption_roundtrip_and_db_verification(
    secret_client: httpx.AsyncClient, secret_test_settings: Settings
) -> None:
    """Verify secrets are encrypted at rest, listable, revealable, and deletable."""
    # 1. Login as bootstrap owner
    login_res = await secret_client.post(
        "/api/v1/auth/login",
        json={
            "email": "admin@tenant-secrets.com",
            "password": "SecretsAdminPass2026!",
        },
    )
    assert login_res.status_code == 200
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]

    secret_name = "ibm_cloud_api_key_primary"
    raw_plaintext = "live-ibm-cloud-api-key-aabbccddeeff11223344"
    aad = f"tenant:{org_id}:credential"

    # 2. Store secret
    store_res = await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "secret_name": secret_name,
            "plaintext_value": raw_plaintext,
            "aad": aad,
        },
    )
    assert store_res.status_code == 201

    # 3. Direct DB inspection: plaintext MUST NOT appear in encrypted_secrets table
    db = DatabaseManager(str(secret_test_settings.sqlite_path))
    with db.connection() as conn:
        cur = conn.execute(
            """
            SELECT wrapped_dek_hex, ciphertext_hex, nonce_hex, tag_hex, aad_text
            FROM encrypted_secrets WHERE organization_id = ? AND secret_name = ?;
            """,
            (org_id, secret_name),
        )
        row = cur.fetchone()
        assert row is not None
        assert row["wrapped_dek_hex"] is not None
        assert len(bytes.fromhex(row["wrapped_dek_hex"])) == 40
        assert row["ciphertext_hex"] is not None
        assert row["nonce_hex"] is not None
        assert row["tag_hex"] is not None
        assert raw_plaintext not in row["ciphertext_hex"]
        assert row["aad_text"] == aad

    # 4. List secrets (names only, no plaintext)
    list_res = await secret_client.get(
        f"/api/v1/organizations/{org_id}/secrets",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert list_res.status_code == 200
    secrets_list = list_res.json()
    assert secret_name in secrets_list

    # 5. Reveal secret with correct AAD
    reveal_res = await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets/{secret_name}/reveal",
        headers={"Authorization": f"Bearer {token}"},
        json={"aad": aad},
    )
    assert reveal_res.status_code == 200
    reveal_data = reveal_res.json()
    assert reveal_data["secret_name"] == secret_name
    assert reveal_data["decrypted_value"] == raw_plaintext

    # 6. Reveal secret with corrupted / tampered AAD fails
    bad_reveal = await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets/{secret_name}/reveal",
        headers={"Authorization": f"Bearer {token}"},
        json={"aad": "tampered_wrong_aad"},
    )
    assert bad_reveal.status_code == 400
    assert "Decryption failed" in bad_reveal.json()["detail"]

    # 7. Delete secret
    delete_res = await secret_client.delete(
        f"/api/v1/organizations/{org_id}/secrets/{secret_name}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert delete_res.status_code == 200

    # 8. Subsequent reveal returns 404
    post_delete_reveal = await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets/{secret_name}/reveal",
        headers={"Authorization": f"Bearer {token}"},
        json={"aad": aad},
    )
    assert post_delete_reveal.status_code == 404


@pytest.mark.asyncio
async def test_secret_cross_tenant_isolation(
    secret_client: httpx.AsyncClient, secret_test_settings: Settings
) -> None:
    """Verify Org A cannot list or decrypt secrets stored in Org B."""
    db = DatabaseManager(str(secret_test_settings.sqlite_path))
    org_repo = OrganizationRepository(db)
    user_repo = UserRepository(db)
    membership_repo = MembershipRepository(db)

    # Login as Org A owner
    login_a = await secret_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@tenant-secrets.com", "password": "SecretsAdminPass2026!"},
    )
    token_a = login_a.json()["session_token"]

    # Create Org B and store secret in Org B
    org_b = org_repo.create(name="Tenant B", slug="tenant-b")
    user_b = user_repo.create(
        email="owner@tenant-b.com",
        password_hash=hash_password("PassTenantB2026!"),
        full_name="Owner B",
    )
    membership_repo.add_member(user_b.id, org_b.id, Role.ORG_OWNER)

    # Login as User B and store a secret in Org B
    login_b = await secret_client.post(
        "/api/v1/auth/login",
        json={"email": "owner@tenant-b.com", "password": "PassTenantB2026!"},
    )
    token_b = login_b.json()["session_token"]

    store_b = await secret_client.post(
        f"/api/v1/organizations/{org_b.id}/secrets",
        headers={"Authorization": f"Bearer {token_b}"},
        json={
            "secret_name": "org_b_exclusive_key",
            "plaintext_value": "secret_only_for_org_b",
            "aad": f"org:{org_b.id}",
        },
    )
    assert store_b.status_code == 201

    # User A tries to list secrets of Org B -> 404 (scoped to context)
    cross_list = await secret_client.get(
        f"/api/v1/organizations/{org_b.id}/secrets",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert cross_list.status_code == 404

    # User A tries to reveal Org B secret -> 404
    cross_reveal = await secret_client.post(
        f"/api/v1/organizations/{org_b.id}/secrets/org_b_exclusive_key/reveal",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"aad": f"org:{org_b.id}"},
    )
    assert cross_reveal.status_code == 404


@pytest.mark.asyncio
async def test_secret_rbac_permission_rejection(
    secret_client: httpx.AsyncClient, secret_test_settings: Settings
) -> None:
    """Verify users without sources:manage permission cannot access secrets."""
    db = DatabaseManager(str(secret_test_settings.sqlite_path))
    user_repo = UserRepository(db)
    membership_repo = MembershipRepository(db)

    # Login as owner
    login_owner = await secret_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@tenant-secrets.com", "password": "SecretsAdminPass2026!"},
    )
    owner_token = login_owner.json()["session_token"]
    org_id = login_owner.json()["active_organization"]["id"]

    # Store a secret
    await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets",
        headers={"Authorization": f"Bearer {owner_token}"},
        json={
            "secret_name": "restricted_secret",
            "plaintext_value": "top_secret_12345",
        },
    )

    # Create and add a READ_ONLY_VIEWER member
    viewer = user_repo.create(
        email="viewer@tenant-secrets.com",
        password_hash=hash_password("ViewerPass2026!"),
        full_name="Viewer User",
    )
    membership_repo.add_member(viewer.id, org_id, Role.READ_ONLY_VIEWER)

    # Login as viewer
    login_viewer = await secret_client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@tenant-secrets.com", "password": "ViewerPass2026!"},
    )
    viewer_token = login_viewer.json()["session_token"]

    # Viewer attempts to list secrets -> 403 Forbidden
    list_res = await secret_client.get(
        f"/api/v1/organizations/{org_id}/secrets",
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert list_res.status_code == 403
    assert "sources:manage" in list_res.json()["detail"]

    # Viewer attempts to reveal secret -> 403 Forbidden
    reveal_res = await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets/restricted_secret/reveal",
        headers={"Authorization": f"Bearer {viewer_token}"},
        json={},
    )
    assert reveal_res.status_code == 403
    assert "sources:manage" in reveal_res.json()["detail"]


@pytest.mark.asyncio
async def test_secret_rotation_and_audit_logging(
    secret_client: httpx.AsyncClient, secret_test_settings: Settings
) -> None:
    """Verify secret rotation re-encrypts under new key version and logs audit events."""
    # 1. Login as owner
    login_res = await secret_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@tenant-secrets.com", "password": "SecretsAdminPass2026!"},
    )
    token = login_res.json()["session_token"]
    org_id = login_res.json()["active_organization"]["id"]

    # 2. Store two secrets under key version 1
    await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets",
        headers={"Authorization": f"Bearer {token}"},
        json={"secret_name": "api_key_1", "plaintext_value": "val_1", "aad": f"org:{org_id}"},
    )
    await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets",
        headers={"Authorization": f"Bearer {token}"},
        json={"secret_name": "api_key_2", "plaintext_value": "val_2", "aad": f"org:{org_id}"},
    )

    # 3. Rotate secrets to key version 2
    rotate_res = await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets/rotate",
        headers={"Authorization": f"Bearer {token}"},
        json={"new_key_version": 2},
    )
    assert rotate_res.status_code == 200
    assert rotate_res.json()["rotated_count"] >= 2
    assert rotate_res.json()["new_key_version"] == 2

    # 4. Verify secrets are now under key_version = 2 in the DB
    db = DatabaseManager(str(secret_test_settings.sqlite_path))
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT secret_name, key_version FROM encrypted_secrets WHERE organization_id = ?;",
            (org_id,),
        ).fetchall()
        for r in rows:
            assert r["key_version"] == 2

    # 5. Verify secrets can still be revealed and decrypted accurately
    reveal_1 = await secret_client.post(
        f"/api/v1/organizations/{org_id}/secrets/api_key_1/reveal",
        headers={"Authorization": f"Bearer {token}"},
        json={"aad": f"org:{org_id}"},
    )
    assert reveal_1.status_code == 200
    assert reveal_1.json()["decrypted_value"] == "val_1"

    # 6. Verify audit log captured SECRET_STORED, SECRET_ROTATED, and SECRET_REVEALED
    with db.connection() as conn:
        events = conn.execute(
            "SELECT event_type FROM audit_events WHERE organization_id = ?;",
            (org_id,),
        ).fetchall()
        event_types = [e["event_type"] for e in events]
        assert "SECRET_STORED" in event_types
        assert "SECRET_ROTATED" in event_types
        assert "SECRET_REVEALED" in event_types
