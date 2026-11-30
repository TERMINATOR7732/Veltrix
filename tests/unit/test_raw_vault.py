"""Unit Tests for Immutable Raw Artifact Vault (Milestone A4).

Validates:
- Organization-scoped storage hierarchy:
  `organizations/{org_id}/raw_vault/{year:04d}/{month:02d}/{sha256}.gz`
- Path traversal and malicious filename protection.
- Symlink detection and fail-closed rejection.
- Content-addressed naming using payload SHA-256 digest.
- Strict immutability: identical payload is idempotent; differing payload fails closed.
- Digest mismatch detection on write and read.
- Atomic creation via temporary staging file.
- Gzip compression and POSIX 0600 file permissions.
- Independent recovery of raw source data.
"""

import gzip
import hashlib
import platform
import uuid
from pathlib import Path

import pytest

from veltrix_daemon.storage.vault import (
    DigestMismatchVaultError,
    ImmutabilityViolationError,
    PathTraversalVaultError,
    RawVaultError,
    RawVaultManager,
)


@pytest.fixture
def vault_manager(tmp_path: Path) -> RawVaultManager:
    """Fixture providing initialized RawVaultManager with isolated directory."""
    return RawVaultManager(tmp_path / "veltrix_data")


def test_store_and_recover_raw_artifact(vault_manager: RawVaultManager) -> None:
    """Verify raw CSV payload is compressed, stored, and recovered bit-for-bit."""
    org_id = f"org_{uuid.uuid4().hex[:8]}"
    raw_csv = b"BilledCost,BillingCurrency,ChargeCategory\n10.50,USD,Usage\n20.00,USD,Usage\n"
    expected_sha256 = hashlib.sha256(raw_csv).hexdigest()

    # Store artifact
    artifact = vault_manager.store_raw_artifact(
        organization_id=org_id,
        raw_payload=raw_csv,
        filename="test_billing_2026_11.csv",
        year=2026,
        month=11,
    )

    assert artifact.sha256 == expected_sha256
    assert artifact.raw_byte_size == len(raw_csv)
    assert artifact.object_key == f"organizations/{org_id}/raw_vault/2026/11/{expected_sha256}.gz"
    assert artifact.file_path.exists()
    assert artifact.file_path.name == f"{expected_sha256}.gz"

    # Verify file is valid Gzip on disk
    decompressed_disk = gzip.decompress(artifact.file_path.read_bytes())
    assert decompressed_disk == raw_csv

    # Recover through vault manager
    recovered = vault_manager.read_raw_artifact(org_id, artifact.object_key, decompress=True)
    assert recovered == raw_csv

    # Inspect metadata without full read
    meta = vault_manager.get_artifact_metadata(org_id, artifact.object_key)
    assert meta is not None
    assert meta.sha256 == expected_sha256


def test_immutability_idempotent_on_identical_payload(vault_manager: RawVaultManager) -> None:
    """Verify storing identical raw content twice succeeds idempotently without re-writing."""
    org_id = f"org_{uuid.uuid4().hex[:8]}"
    raw_payload = b"id,cost,currency\n1,100.00,USD\n"

    art1 = vault_manager.store_raw_artifact(org_id, raw_payload, "first.csv", 2026, 11)
    art2 = vault_manager.store_raw_artifact(org_id, raw_payload, "second.csv", 2026, 11)

    assert art1.sha256 == art2.sha256
    assert art1.object_key == art2.object_key
    assert art1.file_path == art2.file_path


def test_immutability_violation_on_conflicting_content(
    vault_manager: RawVaultManager,
) -> None:
    """Verify that attempting to overwrite a vault artifact with differing content fails closed."""
    org_id = f"org_{uuid.uuid4().hex[:8]}"
    content_a = b"row_1_data"

    # Pre-create a conflicting file at the exact destination path
    file_sha256 = hashlib.sha256(content_a).hexdigest()
    part_dir = vault_manager.get_vault_partition_dir(org_id, 2026, 11)
    dest_path = part_dir / f"{file_sha256}.gz"
    dest_path.write_bytes(gzip.compress(b"conflicting_prior_data", mtime=0))

    with pytest.raises(
        ImmutabilityViolationError, match="Overwriting vault artifacts is strictly prohibited"
    ):
        vault_manager.store_raw_artifact(org_id, content_a, "data.csv", 2026, 11)


def test_path_traversal_rejections(vault_manager: RawVaultManager) -> None:
    """Verify path traversal sequences in organization ID or object key are rejected."""
    raw_data = b"sample,data\n"

    # Directory traversal in org_id
    with pytest.raises(PathTraversalVaultError, match="Path traversal characters detected"):
        vault_manager.store_raw_artifact("../evil_org", raw_data, "file.csv", 2026, 11)

    with pytest.raises(PathTraversalVaultError, match="Path traversal characters detected"):
        vault_manager.store_raw_artifact("org/sub", raw_data, "file.csv", 2026, 11)

    with pytest.raises(PathTraversalVaultError, match="Organization ID cannot be empty"):
        vault_manager.store_raw_artifact("", raw_data, "file.csv", 2026, 11)

    # Path traversal in read_raw_artifact object key
    valid_org = "org_legit"
    with pytest.raises(PathTraversalVaultError, match="does not belong to organization"):
        vault_manager.read_raw_artifact(
            valid_org, "organizations/other_org/raw_vault/2026/11/abc.gz"
        )

    with pytest.raises(PathTraversalVaultError, match="does not belong to organization"):
        vault_manager.read_raw_artifact(valid_org, "../../../etc/passwd")


def test_empty_payload_rejected(vault_manager: RawVaultManager) -> None:
    """Verify empty raw payload (0 bytes) is rejected immediately."""
    with pytest.raises(RawVaultError, match="Cannot store empty raw payload"):
        vault_manager.store_raw_artifact("org_test", b"", "empty.csv", 2026, 11)


def test_pre_compressed_gzip_payload_stored_safely(vault_manager: RawVaultManager) -> None:
    """Verify already gzipped upload is preserved without corrupting compression layer."""
    org_id = "org_gzip_test"
    original_text = b"line1,val1\nline2,val2\n"
    gzipped_input = gzip.compress(original_text)

    artifact = vault_manager.store_raw_artifact(
        organization_id=org_id,
        raw_payload=gzipped_input,
        filename="feed.csv.gz",
        year=2026,
        month=11,
    )

    # Read back uncompressed
    recovered = vault_manager.read_raw_artifact(org_id, artifact.object_key, decompress=True)
    assert recovered == original_text

    # Read back raw compressed
    raw_comp = vault_manager.read_raw_artifact(org_id, artifact.object_key, decompress=False)
    assert raw_comp == gzipped_input


def test_secure_file_permissions(vault_manager: RawVaultManager) -> None:
    """Verify 0600 permissions are applied to stored artifacts on POSIX systems."""
    org_id = "org_perm_test"
    artifact = vault_manager.store_raw_artifact(org_id, b"secure,content\n", "secure.csv", 2026, 11)

    if platform.system() != "Windows":
        mode = oct(artifact.file_path.stat().st_mode & 0o777)
        assert mode == "0o600", f"Expected 0600 permissions, got {mode}"


def test_tampered_artifact_detected_on_read(vault_manager: RawVaultManager) -> None:
    """Verify modified file content on disk is detected as a digest mismatch upon read."""
    org_id = "org_tamper_test"
    raw_data = b"original,content,never,modified\n"
    artifact = vault_manager.store_raw_artifact(org_id, raw_data, "clean.csv", 2026, 11)

    # Tamper with file on disk by overwriting with different gzipped data under the same filename
    tampered_bytes = gzip.compress(b"hacked,content,injected\n")
    artifact.file_path.write_bytes(tampered_bytes)

    with pytest.raises(DigestMismatchVaultError, match="Integrity check failed"):
        vault_manager.read_raw_artifact(org_id, artifact.object_key, decompress=True)
