"""Failure injection and rollback tests for SecretService.rotate_organization_secrets.

Verifies:
1. The rotation transaction rolls back completely when an error occurs during write phase.
2. All original ciphertexts remain unchanged.
3. All original wrapped DEKs remain unchanged.
4. All original key versions remain unchanged.
5. Original secrets remain decryptable under the original key version.
6. No false successful rotation audit event is emitted.
7. A subsequent retry can complete successfully.
8. All secrets then decrypt correctly under the new key version.

Executes against real SQLite database transactions using DatabaseManager and WAL mode.
"""

import sqlite3
from pathlib import Path

import pytest

from veltrix_daemon.security.crypto import EncryptedEnvelope, KeyManager
from veltrix_daemon.security.models import Permission, Role, TenantContext
from veltrix_daemon.security.repositories import (
    AuditRepository,
    OrganizationRepository,
    SecretRepository,
    UserRepository,
)
from veltrix_daemon.security.services import SecretService
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


def test_secret_rotation_failure_injection_rollback_and_recovery(tmp_path: Path) -> None:
    """Deterministic failure injection simulating database write failure during key rotation."""
    db_path = tmp_path / "test_rotation_rollback.db"
    db = DatabaseManager(str(db_path))
    run_migrations(db)

    org_id = "org_rotation_test"
    org_repo = OrganizationRepository(db)
    org_repo.create(name="Org Rotation", slug="org-rotation", org_id=org_id)

    user_repo = UserRepository(db)
    user_repo.create(
        email="owner@rot.com",
        password_hash="dummy_hash",
        full_name="Owner Rot",
        user_id="user_owner_rot",
    )

    km = KeyManager("test_master_key_for_rotation_rollback_32b!")
    secret_repo = SecretRepository(db)
    audit_repo = AuditRepository(db)
    service = SecretService(
        key_manager=km,
        secret_repo=secret_repo,
        db=db,
        audit_repo=audit_repo,
    )

    org_id = "org_rotation_test"
    context = TenantContext(
        user_id="user_owner_rot",
        organization_id=org_id,
        role=Role.ORG_OWNER,
        permissions={Permission.SOURCES_MANAGE},
        storage_dir=tmp_path / org_id,
    )

    # 1. Seed three secrets under key_version=1
    secrets_seed = {
        "secret_alpha": b"alpha_confidential_payload_v1",
        "secret_beta": b"beta_confidential_payload_v1",
        "secret_gamma": b"gamma_confidential_payload_v1",
    }
    for name, plaintext in secrets_seed.items():
        service.store_secret(
            organization_id=org_id,
            secret_name=name,
            plaintext=plaintext,
            aad=f"org:{org_id}:{name}".encode(),
            context=context,
            key_version=1,
        )

    # 2. Record exact baseline database state from SQLite directly
    with db.connection() as conn:
        baseline_rows = conn.execute(
            """
            SELECT secret_name, key_version, wrapped_dek_hex, ciphertext_hex, nonce_hex, tag_hex
            FROM encrypted_secrets WHERE organization_id = ? ORDER BY secret_name ASC;
            """,
            (org_id,),
        ).fetchall()

    baseline_data = {
        r["secret_name"]: {
            "key_version": r["key_version"],
            "wrapped_dek_hex": r["wrapped_dek_hex"],
            "ciphertext_hex": r["ciphertext_hex"],
            "nonce_hex": r["nonce_hex"],
            "tag_hex": r["tag_hex"],
        }
        for r in baseline_rows
    }
    assert len(baseline_data) == 3
    for name in secrets_seed:
        assert baseline_data[name]["key_version"] == 1

    # 3. Inject deterministic failure into store_secret during Phase 2
    # Allow the first secret ("secret_alpha") to write to the open SQLite transaction,
    # then raise an operational error on the second secret ("secret_beta").
    original_store_secret = secret_repo.store_secret
    write_attempts = 0

    def failing_store_secret(
        org: str,
        name: str,
        envelope: EncryptedEnvelope,
        conn: sqlite3.Connection | None = None,
    ) -> str:
        nonlocal write_attempts
        write_attempts += 1
        # Let the first write succeed inside the uncommitted transaction
        result = original_store_secret(org, name, envelope, conn=conn)
        if write_attempts >= 2:
            # Deterministically trigger transaction failure on the second secret
            raise sqlite3.OperationalError("Simulated disk I/O write fault during rotation")
        return result

    secret_repo.store_secret = failing_store_secret  # type: ignore[assignment,method-assign]

    # 4. Execute rotation and assert that it fails closed
    with pytest.raises(sqlite3.OperationalError, match="Simulated disk I/O write fault"):
        service.rotate_organization_secrets(org_id, new_key_version=2, context=context)

    # Verify at least two writes were attempted
    assert write_attempts >= 2

    # 5. Verification 1: Transaction rolls back completely in SQLite
    with db.connection() as conn:
        post_failure_rows = conn.execute(
            """
            SELECT secret_name, key_version, wrapped_dek_hex, ciphertext_hex, nonce_hex, tag_hex
            FROM encrypted_secrets WHERE organization_id = ? ORDER BY secret_name ASC;
            """,
            (org_id,),
        ).fetchall()

    post_failure_data = {
        r["secret_name"]: {
            "key_version": r["key_version"],
            "wrapped_dek_hex": r["wrapped_dek_hex"],
            "ciphertext_hex": r["ciphertext_hex"],
            "nonce_hex": r["nonce_hex"],
            "tag_hex": r["tag_hex"],
        }
        for r in post_failure_rows
    }

    # Verification 2: All original ciphertexts remain unchanged
    # Verification 3: All original wrapped DEKs remain unchanged
    # Verification 4: All original key versions remain unchanged
    for name in secrets_seed:
        assert post_failure_data[name]["key_version"] == 1, (
            f"{name} key_version changed despite rollback!"
        )
        assert post_failure_data[name]["wrapped_dek_hex"] == baseline_data[name]["wrapped_dek_hex"]
        assert post_failure_data[name]["ciphertext_hex"] == baseline_data[name]["ciphertext_hex"]
        assert post_failure_data[name]["nonce_hex"] == baseline_data[name]["nonce_hex"]
        assert post_failure_data[name]["tag_hex"] == baseline_data[name]["tag_hex"]

    # Verification 5: Original secrets remain decryptable under original key version
    for name, expected_plaintext in secrets_seed.items():
        decrypted = service.get_secret(
            org_id,
            name,
            aad=f"org:{org_id}:{name}".encode(),
            context=context,
        )
        assert decrypted == expected_plaintext, f"Failed to decrypt original secret {name}"

    # Verification 6: No false successful rotation audit event was emitted
    with db.connection() as conn:
        rotated_events = conn.execute(
            "SELECT * FROM audit_events "
            "WHERE organization_id = ? AND event_type = 'SECRET_ROTATED';",
            (org_id,),
        ).fetchall()
        assert len(rotated_events) == 0, (
            "SECRET_ROTATED audit event was improperly emitted on failed rotation!"
        )

    # 6. Verification 7: Subsequent retry can complete successfully
    # Restore normal repository behavior without failure injection
    secret_repo.store_secret = original_store_secret  # type: ignore[method-assign]

    retry_rotated_count = service.rotate_organization_secrets(
        org_id, new_key_version=2, context=context
    )
    assert retry_rotated_count == 3

    # Verification 8: All secrets now decrypt correctly under the new key version
    with db.connection() as conn:
        post_retry_rows = conn.execute(
            "SELECT secret_name, key_version FROM encrypted_secrets WHERE organization_id = ?;",
            (org_id,),
        ).fetchall()
        for r in post_retry_rows:
            assert r["key_version"] == 2

        # Exactly one audit event now recorded
        retry_events = conn.execute(
            "SELECT * FROM audit_events "
            "WHERE organization_id = ? AND event_type = 'SECRET_ROTATED';",
            (org_id,),
        ).fetchall()
        assert len(retry_events) == 1

    for name, expected_plaintext in secrets_seed.items():
        decrypted_v2 = service.get_secret(
            org_id,
            name,
            aad=f"org:{org_id}:{name}".encode(),
            context=context,
        )
        assert decrypted_v2 == expected_plaintext, (
            f"Failed to decrypt secret {name} under key version 2!"
        )
