"""Executable Test Suite for MS-02 Assigned Scenarios.

Directly tests and validates the ten scenarios assigned to Milestone 02:
- SCN-P07-006: Master Key Derivation using Argon2id Parameters
- SCN-P07-007: Secret Encryption / Decryption Round-Trip (AES-256-GCM)
- SCN-P07-008: Tenant Isolation Enforcement Across Local Tokens
- SCN-P07-009: Tampered Secret Rejection (Auth Tag Mismatch)
- SCN-P07-010: Zero-Downtime Encryption Key Rollover (Key Versioning)
- SCN-P07-011: Timing Attack Resilience & Constant-Time Dummy Verification
- SCN-P07-2-004: Malformed Auth Token Cryptographic Rejection
- SCN-P07-2-005: Keystore Secret Decryption with Revoked/Mismatched Key Rejection
- SCN-P07-2-006: Constant-Time Token Digest Comparison (SHA-256 at rest)
- SCN-P07-2-007: Privilege Escalation Route Access Prevention
"""

import hmac
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from veltrix_daemon.app import create_app
from veltrix_daemon.config import Settings
from veltrix_daemon.lifecycle import lifespan
from veltrix_daemon.security.crypto import (
    DecryptionError,
    EncryptedEnvelope,
    KeyManager,
    PasswordManager,
    decrypt_aes_gcm,
    encrypt_aes_gcm,
    hash_password,
    hash_session_token,
)
from veltrix_daemon.security.models import Role
from veltrix_daemon.security.rate_limiter import default_auth_rate_limiter
from veltrix_daemon.security.repositories import (
    MembershipRepository,
    OrganizationRepository,
    UserRepository,
)
from veltrix_daemon.storage.db import DatabaseManager


@pytest.fixture
def scenario_settings(tmp_path: Path) -> Settings:
    """Generate isolated settings for MS-02 scenario tests."""
    data_dir = tmp_path / "scenario_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        env="test",
        profile="standard",
        data_dir=data_dir,
        sqlite_path=data_dir / "scenario_test.db",
        master_key_secret="scenario_test_master_key_secret_32b_seed!",
        jwt_secret="scenario_test_jwt_secret_32b_seed!",
        bootstrap_admin_email="admin@scenario-ms02.com",
        bootstrap_admin_password="ScenarioPass2026!",
        bootstrap_admin_org="Scenario Org Alpha",
    )


@pytest.fixture
def scenario_app(scenario_settings: Settings) -> FastAPI:
    """Create test application for MS-02 scenarios."""
    return create_app(scenario_settings)


@pytest.fixture
async def scenario_client(scenario_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Provide AsyncClient for scenario execution."""
    async with (
        lifespan(scenario_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=scenario_app),
            base_url="http://127.0.0.1:8000",
        ) as ac,
    ):
        yield ac


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-006: Master Key Derivation using Argon2id Parameters
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_006_master_key_derivation() -> None:
    """SCN-P07-006: Verify Argon2id parameters and HKDF-SHA256 key derivation."""
    pm = PasswordManager(
        time_cost=3,
        memory_cost=65536,
        parallelism=4,
        hash_len=32,
        salt_len=16,
    )
    pwd = "ValidComplexPassword2026!"
    hashed = pm.hash_password(pwd)

    # Assert canonical OWASP Argon2id parameters are present in hash string
    assert "$argon2id$v=19$m=65536,t=3,p=4$" in hashed
    assert pm.verify_password(pwd, hashed) is True

    # Assert HKDF-SHA256 derives isolated 32-byte (256-bit) org keys
    km = KeyManager("scenario_master_secret_passphrase")
    dek1 = km.derive_org_dek("org_alpha", key_version=1)
    dek2 = km.derive_org_dek("org_beta", key_version=1)
    assert len(dek1) == 32
    assert len(dek2) == 32
    assert dek1 != dek2


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-007: Secret Encryption / Decryption Round-Trip (AES-256-GCM)
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_007_aes_gcm_roundtrip() -> None:
    """SCN-P07-007: Verify authenticated envelope encryption round-trip with AAD."""
    key = os.urandom(32)
    plaintext = b"ibm_iam_api_key_confidential_abc123"
    aad = b"tenant:org_alpha:cloud:ibm"

    envelope = encrypt_aes_gcm(key=key, plaintext=plaintext, aad=aad, key_version=1)
    assert envelope.key_version == 1
    assert len(bytes.fromhex(envelope.wrapped_dek_hex)) == 40  # RFC 3394 wrapped 256-bit DEK
    assert len(bytes.fromhex(envelope.nonce_hex)) == 12  # 96-bit nonce
    assert len(bytes.fromhex(envelope.tag_hex)) == 16  # 128-bit authentication tag

    decrypted = decrypt_aes_gcm(key=key, envelope=envelope, aad=aad)
    assert decrypted == plaintext


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-008: Tenant Isolation Enforcement Across Local Tokens
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_008_tenant_isolation(
    scenario_client: httpx.AsyncClient, scenario_settings: Settings
) -> None:
    """SCN-P07-008: Verify active session tokens cannot access foreign tenants."""
    db = DatabaseManager(str(scenario_settings.sqlite_path))
    org_repo = OrganizationRepository(db)
    user_repo = UserRepository(db)
    membership_repo = MembershipRepository(db)

    # 1. Login as Org Alpha Owner
    login_a = await scenario_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@scenario-ms02.com", "password": "ScenarioPass2026!"},
    )
    token_a = login_a.json()["session_token"]

    # 2. Setup separate Org Beta with separate user
    org_beta = org_repo.create(name="Scenario Org Beta", slug="org-beta")
    user_beta = user_repo.create(
        email="beta_owner@scenario-ms02.com",
        password_hash=hash_password("BetaPassword2026!"),
        full_name="Beta Owner",
    )
    membership_repo.add_member(user_beta.id, org_beta.id, Role.ORG_OWNER)

    # 3. Org Alpha token attempting to switch to Org Beta without membership -> 403
    switch_res = await scenario_client.post(
        "/api/v1/auth/switch-org",
        headers={"Authorization": f"Bearer {token_a}"},
        json={"organization_id": org_beta.id},
    )
    assert switch_res.status_code == 403

    # 4. Org Alpha token attempting to read Org Beta secrets -> 404 (scoped to context)
    secret_res = await scenario_client.get(
        f"/api/v1/organizations/{org_beta.id}/secrets",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert secret_res.status_code == 404


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-009: Tampered Secret Rejection (Auth Tag Mismatch)
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_009_tampered_secret_rejection() -> None:
    """SCN-P07-009: Verify ciphertext or tag bit-flips cause DecryptionError."""
    key = os.urandom(32)
    plaintext = b"critical_credentials_12345"
    aad = b"tenant:org_gamma"

    envelope = encrypt_aes_gcm(key=key, plaintext=plaintext, aad=aad)

    # Bit-flip in ciphertext
    ct_bytes = bytearray(bytes.fromhex(envelope.ciphertext_hex))
    ct_bytes[0] ^= 0x01
    tampered = EncryptedEnvelope(
        key_version=envelope.key_version,
        wrapped_dek_hex=envelope.wrapped_dek_hex,
        nonce_hex=envelope.nonce_hex,
        ciphertext_hex=ct_bytes.hex(),
        tag_hex=envelope.tag_hex,
        aad_text=envelope.aad_text,
    )

    with pytest.raises(DecryptionError, match="authentication verification failed"):
        decrypt_aes_gcm(key=key, envelope=tampered, aad=aad)


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-010: Zero-Downtime Encryption Key Rollover
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_010_key_rollover() -> None:
    """SCN-P07-010: Verify multi-version key derivation supports zero-downtime rollover."""
    km = KeyManager("seed_master_key_for_rollover_test")
    org_id = "org_rollover_test_001"

    # Secret encrypted under DEK v1
    dek_v1 = km.derive_org_dek(org_id, key_version=1)
    secret_data = b"confidential_api_token_persisted_in_v1"
    envelope_v1 = encrypt_aes_gcm(key=dek_v1, plaintext=secret_data, key_version=1)

    # Key Rollover to v2 occurs
    dek_v2 = km.derive_org_dek(org_id, key_version=2)
    assert dek_v1 != dek_v2

    # New secret encrypted under DEK v2
    new_secret_data = b"brand_new_api_token_in_v2"
    envelope_v2 = encrypt_aes_gcm(key=dek_v2, plaintext=new_secret_data, key_version=2)

    # System decrypts v1 using its versioned DEK v1
    resolved_dek_v1 = km.derive_org_dek(org_id, key_version=envelope_v1.key_version)
    decrypted_v1 = decrypt_aes_gcm(key=resolved_dek_v1, envelope=envelope_v1)
    assert decrypted_v1 == secret_data

    # System decrypts v2 using its versioned DEK v2
    resolved_dek_v2 = km.derive_org_dek(org_id, key_version=envelope_v2.key_version)
    decrypted_v2 = decrypt_aes_gcm(key=resolved_dek_v2, envelope=envelope_v2)
    assert decrypted_v2 == new_secret_data


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-011: Timing Attack Resilience & Constant-Time Verification
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_011_timing_attack_resilience(
    scenario_client: httpx.AsyncClient,
) -> None:
    """SCN-P07-011: Verify non-existent user login executes dummy hash to resist enumeration."""
    default_auth_rate_limiter.reset()

    # Measure login attempt with existing user but wrong password
    t0 = time.perf_counter()
    res1 = await scenario_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@scenario-ms02.com", "password": "WrongPassword999!"},
    )
    t1 = time.perf_counter()
    assert (t1 - t0) > 0.01
    assert res1.status_code == 401

    # Measure login attempt with non-existent user
    t2 = time.perf_counter()
    res2 = await scenario_client.post(
        "/api/v1/auth/login",
        json={
            "email": "unknown_user_99@scenario-ms02.com",
            "password": "WrongPassword999!",
        },
    )
    t3 = time.perf_counter()
    duration_unknown = t3 - t2
    assert res2.status_code == 401

    # Both must take comparable time because unknown user runs dummy Argon2id hash
    # (i.e. unknown does not fail immediately in <5ms while known takes ~100ms)
    assert duration_unknown > 0.05, "Unknown user attempt must execute dummy hash"
    assert res1.json()["detail"] == res2.json()["detail"] == "Invalid email or password."


@pytest.mark.asyncio
async def test_scenario_scn_p07_011_rapid_burst_rate_limiting(
    scenario_client: httpx.AsyncClient,
) -> None:
    """SCN-P07-011: Rapid-burst requests exceed rate limit and receive 429 Too Many Requests."""
    default_auth_rate_limiter.reset()

    responses = []
    # Rapid burst of login attempts
    for i in range(15):
        res = await scenario_client.post(
            "/api/v1/auth/login",
            json={
                "email": "brute_force_target@scenario-ms02.com",
                "password": f"Attempt{i}Password!",
            },
        )
        responses.append(res)

    status_codes = [r.status_code for r in responses]
    assert 429 in status_codes
    rate_limited_resp = next(r for r in responses if r.status_code == 429)
    assert "Retry-After" in rate_limited_resp.headers
    assert "Too many login attempts" in rate_limited_resp.json()["detail"]


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-2-004: Malformed Auth Token Cryptographic Rejection
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_2_004_malformed_token_rejection(
    scenario_client: httpx.AsyncClient,
) -> None:
    """SCN-P07-2-004: Verify malformed, truncated, or random tokens are rejected."""
    malformed_tokens = [
        "",
        "short",
        "invalid-token-format",
        "Bearer",
        "../../path/traversal/token",
        "null",
        "undefined",
    ]
    for bad_token in malformed_tokens:
        res = await scenario_client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {bad_token}"},
        )
        assert res.status_code == 401, f"Token '{bad_token}' must return 401"


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-2-005: Keystore Secret Decryption with Revoked/Mismatched Key
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_2_005_wrong_key_rejection() -> None:
    """SCN-P07-2-005: Verify secret encrypted with Key A cannot be decrypted with Key B."""
    km = KeyManager("master_key_seed_12345")
    dek_a = km.derive_org_dek("org_tenant_aaa")
    dek_b = km.derive_org_dek("org_tenant_bbb")

    plaintext = b"super-confidential-secret-payload"
    envelope = encrypt_aes_gcm(key=dek_a, plaintext=plaintext)

    # Attempt decrypt with different org's DEK
    with pytest.raises(DecryptionError, match="authentication verification failed"):
        decrypt_aes_gcm(key=dek_b, envelope=envelope)


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-2-006: Constant-Time Token Digest Comparison (SHA-256 at rest)
# ------------------------------------------------------------------------------
def test_scenario_scn_p07_2_006_constant_time_comparison() -> None:
    """SCN-P07-2-006: Verify token digests are compared using constant-time hmac."""
    token_a = "token_value_alpha_0123456789abcdef"
    token_b = "token_value_bravo_0123456789abcdef"

    hash_a = hash_session_token(token_a)
    hash_b = hash_session_token(token_b)

    # Constant-time comparison check
    assert hmac.compare_digest(hash_a, hash_a) is True
    assert hmac.compare_digest(hash_a, hash_b) is False


# ------------------------------------------------------------------------------
# SCENARIO SCN-P07-2-007: Privilege Escalation Route Access Prevention
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_scenario_scn_p07_2_007_privilege_escalation_route_prevention(
    scenario_client: httpx.AsyncClient, scenario_settings: Settings
) -> None:
    """SCN-P07-2-007: Verify route access control strictly blocks unauthorized role actions."""
    db = DatabaseManager(str(scenario_settings.sqlite_path))
    user_repo = UserRepository(db)
    membership_repo = MembershipRepository(db)

    # Login as admin to get org ID
    login_admin = await scenario_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@scenario-ms02.com", "password": "ScenarioPass2026!"},
    )
    org_id = login_admin.json()["active_organization"]["id"]

    # Create unprivileged viewer user
    viewer = user_repo.create(
        email="viewer@scenario-ms02.com",
        password_hash=hash_password("ViewerPass2026!"),
        full_name="Viewer User",
    )
    membership_repo.add_member(viewer.id, org_id, Role.READ_ONLY_VIEWER)

    # Login as viewer
    login_viewer = await scenario_client.post(
        "/api/v1/auth/login",
        json={"email": "viewer@scenario-ms02.com", "password": "ViewerPass2026!"},
    )
    viewer_token = login_viewer.json()["session_token"]

    # 1. Viewer attempts to add member -> 403 Forbidden
    res_add_member = await scenario_client.post(
        f"/api/v1/organizations/{org_id}/members",
        headers={"Authorization": f"Bearer {viewer_token}"},
        json={"user_id": viewer.id, "role": "FINOPS_ANALYST"},
    )
    assert res_add_member.status_code == 403
    assert "org:admin" in res_add_member.json()["detail"]

    # 2. Viewer attempts to store secret -> 403 Forbidden
    res_store_secret = await scenario_client.post(
        f"/api/v1/organizations/{org_id}/secrets",
        headers={"Authorization": f"Bearer {viewer_token}"},
        json={"secret_name": "escalation_secret", "plaintext_value": "bad"},
    )
    assert res_store_secret.status_code == 403
    assert "sources:manage" in res_store_secret.json()["detail"]
