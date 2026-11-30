"""Immutable Raw Artifact Vault for Veltrix Ingestion Engine.

Enforces:
- Organization-scoped, tenant-isolated storage hierarchy:
  `organizations/{org_id}/raw_vault/{year:04d}/{month:02d}/{sha256}.gz`
- Safe content-addressed file naming independent of untrusted user filenames.
- Path traversal and symlink attack defenses.
- Atomic artifact creation via temporary staging and atomic rename.
- Strict immutability: identical content succeeds idempotently; differing content fails closed.
- Content integrity verification against SHA-256 digest on write and read.
- POSIX 0600 secure file permissions.
- Independent recovery of raw source data prior to and separate from normalized Parquet outputs.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from veltrix_daemon.storage.parquet import (
    apply_secure_file_permissions,
    retry_move_file,
)

logger = logging.getLogger("veltrix_daemon.storage.vault")

# Maximum decompression cap for safety (500 MB zip-bomb defense)
MAX_UNCOMPRESSED_VAULT_BYTES = 500 * 1024 * 1024

_UUID_OR_SLUG_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")


class RawVaultError(Exception):
    """Base exception for raw vault storage operations."""


class PathTraversalVaultError(RawVaultError):
    """Raised when an organization ID or path attempts directory traversal."""


class SymlinkDetectedVaultError(RawVaultError):
    """Raised when a symlink is detected along the vault path."""


class ImmutabilityViolationError(RawVaultError):
    """Raised when an attempt is made to overwrite an artifact with differing content."""


class DigestMismatchVaultError(RawVaultError):
    """Raised when stored or retrieved payload does not match its expected SHA-256 digest."""


@dataclass(frozen=True)
class VaultArtifact:
    """Metadata describing a committed raw source artifact in the vault."""

    object_key: str
    file_path: Path
    sha256: str
    raw_byte_size: int
    compressed_byte_size: int
    created_at: str
    original_filename: str


class RawVaultManager:
    """Manages immutable, organization-scoped raw billing file storage."""

    def __init__(self, data_root: Path | str) -> None:
        self.data_root = Path(data_root).resolve()

    def _validate_org_id(self, organization_id: str) -> str:
        """Validate organization identifier format and reject traversal attempts."""
        if not organization_id or not organization_id.strip():
            raise PathTraversalVaultError("Organization ID cannot be empty.")
        clean_org = organization_id.strip()
        if ".." in clean_org or "/" in clean_org or "\\" in clean_org:
            raise PathTraversalVaultError(
                f"Path traversal characters detected in organization_id: '{organization_id}'"
            )
        if not _UUID_OR_SLUG_RE.match(clean_org):
            raise PathTraversalVaultError(
                f"Invalid characters in organization_id: '{organization_id}'"
            )
        return clean_org

    def _check_no_symlinks(self, path: Path, base_dir: Path) -> None:
        """Verify that neither the path nor any ancestor between base_dir and path is a symlink."""
        curr = path
        while curr != base_dir and curr != curr.parent:
            if curr.is_symlink():
                raise SymlinkDetectedVaultError(
                    f"Symlink detected at '{curr}'; symlinks are strictly prohibited in vault."
                )
            curr = curr.parent

    def get_org_vault_root(self, organization_id: str) -> Path:
        """Return and create the base raw_vault directory for an organization."""
        org_id = self._validate_org_id(organization_id)
        vault_root = (self.data_root / "organizations" / org_id / "raw_vault").resolve()

        # Enforce boundary within data_root
        if not vault_root.is_relative_to(self.data_root):
            raise PathTraversalVaultError("Vault path escapes data_root boundary.")

        vault_root.mkdir(parents=True, exist_ok=True)
        return vault_root

    def get_vault_partition_dir(self, organization_id: str, year: int, month: int) -> Path:
        """Return the partition directory for a specific calendar month."""
        vault_root = self.get_org_vault_root(organization_id)
        part_dir = (vault_root / f"{year:04d}" / f"{month:02d}").resolve()

        if not part_dir.is_relative_to(vault_root):
            raise PathTraversalVaultError(
                "Partition directory escapes organization vault boundary."
            )

        self._check_no_symlinks(part_dir, vault_root)
        part_dir.mkdir(parents=True, exist_ok=True)
        return part_dir

    def get_staging_dir(self, organization_id: str) -> Path:
        """Return the temporary staging directory for atomic writes."""
        org_id = self._validate_org_id(organization_id)
        staging_dir = (self.data_root / "organizations" / org_id / "staging" / "vault").resolve()
        staging_dir.mkdir(parents=True, exist_ok=True)
        return staging_dir

    def store_raw_artifact(
        self,
        organization_id: str,
        raw_payload: bytes,
        filename: str,
        year: int | None = None,
        month: int | None = None,
    ) -> VaultArtifact:
        """Atomically persist raw payload into the immutable vault.

        Compresses with Gzip if uncompressed, calculates SHA-256 digest, enforces
        immutability, writes atomically via staging, and sets 0600 file permissions.
        """
        if not raw_payload:
            raise RawVaultError("Cannot store empty raw payload (0 bytes).")

        now_utc = datetime.now(UTC)
        target_year = year if year is not None else now_utc.year
        target_month = month if month is not None else now_utc.month

        raw_size = len(raw_payload)
        file_sha256 = hashlib.sha256(raw_payload).hexdigest()

        # Determine if payload is already gzip-compressed
        is_gzip = raw_payload.startswith(b"\x1f\x8b")
        if is_gzip:
            compressed_bytes = raw_payload
        else:
            compressed_bytes = gzip.compress(raw_payload, compresslevel=6, mtime=0)

        partition_dir = self.get_vault_partition_dir(organization_id, target_year, target_month)
        dest_filename = f"{file_sha256}.gz"
        destination_path = (partition_dir / dest_filename).resolve()

        vault_root = self.get_org_vault_root(organization_id)
        if not destination_path.is_relative_to(vault_root):
            raise PathTraversalVaultError(
                "Destination file path escapes organization vault boundary."
            )

        self._check_no_symlinks(destination_path, vault_root)

        rel_key = str(destination_path.relative_to(self.data_root)).replace("\\", "/")

        # Immutability Check: If destination already exists, verify identity against payload hash
        if destination_path.exists():
            try:
                existing_compressed = destination_path.read_bytes()
                if is_gzip:
                    existing_raw = existing_compressed
                else:
                    existing_raw = gzip.decompress(existing_compressed)
                existing_payload_sha = hashlib.sha256(existing_raw).hexdigest()
            except Exception:
                existing_payload_sha = ""

            if existing_payload_sha == file_sha256:
                logger.info(
                    "Raw artifact with SHA-256 %s exists in vault; preserving immutable copy.",
                    file_sha256,
                )
                return VaultArtifact(
                    object_key=rel_key,
                    file_path=destination_path,
                    sha256=file_sha256,
                    raw_byte_size=raw_size,
                    compressed_byte_size=destination_path.stat().st_size,
                    created_at=now_utc.isoformat(),
                    original_filename=Path(filename).name,
                )
            # If SHA256 does not match, raise immutability violation
            raise ImmutabilityViolationError(
                f"Raw artifact collision: '{dest_filename}' exists with differing digest. "
                "Overwriting vault artifacts is strictly prohibited."
            )

        # Atomic Write: write to ephemeral staging file first
        staging_dir = self.get_staging_dir(organization_id)
        tmp_id = uuid.uuid4().hex[:12]
        staging_path = staging_dir / f"vault_{file_sha256[:16]}_{tmp_id}.tmp"

        try:
            with staging_path.open("wb") as f_out:
                f_out.write(compressed_bytes)

            apply_secure_file_permissions(staging_path)

            # Move atomically to final destination
            retry_move_file(staging_path, destination_path)
            apply_secure_file_permissions(destination_path)

            # Verification of stored content
            stored_compressed = destination_path.read_bytes()
            stored_raw = stored_compressed if is_gzip else gzip.decompress(stored_compressed)

            stored_sha = hashlib.sha256(stored_raw).hexdigest()
            if stored_sha != file_sha256:
                # Remove corrupted file and raise
                if destination_path.exists():
                    destination_path.unlink(missing_ok=True)
                raise DigestMismatchVaultError(
                    f"Vault digest verification failed: expected {file_sha256}, wrote {stored_sha}."
                )

            comp_size = destination_path.stat().st_size
            return VaultArtifact(
                object_key=rel_key,
                file_path=destination_path,
                sha256=file_sha256,
                raw_byte_size=raw_size,
                compressed_byte_size=comp_size,
                created_at=now_utc.isoformat(),
                original_filename=Path(filename).name,
            )

        finally:
            if staging_path.exists():
                with contextlib.suppress(OSError):
                    staging_path.unlink(missing_ok=True)

    def read_raw_artifact(
        self,
        organization_id: str,
        object_key: str,
        decompress: bool = True,
    ) -> bytes:
        """Retrieve a stored raw artifact by object_key, verifying integrity."""
        self._validate_org_id(organization_id)

        target_path = (self.data_root / object_key).resolve()
        vault_root = self.get_org_vault_root(organization_id)

        if not target_path.is_relative_to(vault_root):
            raise PathTraversalVaultError(
                f"Object key '{object_key}' does not belong to organization '{organization_id}'."
            )

        self._check_no_symlinks(target_path, vault_root)

        if not target_path.exists() or not target_path.is_file():
            raise RawVaultError(f"Raw artifact not found at object key: '{object_key}'.")

        compressed_data = target_path.read_bytes()

        if not decompress:
            return compressed_data

        # Decompress with zip-bomb limit check
        decompressed_chunks: list[bytes] = []
        total_unpacked = 0
        with gzip.GzipFile(fileobj=io.BytesIO(compressed_data)) as gz:
            while True:
                chunk = gz.read(65536)
                if not chunk:
                    break
                total_unpacked += len(chunk)
                if total_unpacked > MAX_UNCOMPRESSED_VAULT_BYTES:
                    max_mb = MAX_UNCOMPRESSED_VAULT_BYTES // (1024 * 1024)
                    raise RawVaultError(f"Decompressed vault payload exceeded limit of {max_mb}MB.")
                decompressed_chunks.append(chunk)

        unpacked = b"".join(decompressed_chunks)

        # Extract expected SHA-256 from filename
        filename_stem = target_path.name
        if filename_stem.endswith(".gz"):
            filename_stem = filename_stem[:-3]

        # If stem looks like a 64-char sha256 hex, verify against either unpacked or stored payload
        if len(filename_stem) == 64 and re.match(r"^[0-9a-fA-F]{64}$", filename_stem):
            actual_unpacked_sha = hashlib.sha256(unpacked).hexdigest()
            actual_compressed_sha = hashlib.sha256(compressed_data).hexdigest()
            if (
                actual_unpacked_sha.lower() != filename_stem.lower()
                and actual_compressed_sha.lower() != filename_stem.lower()
            ):
                raise DigestMismatchVaultError(
                    f"Integrity check failed: expected {filename_stem}, got {actual_unpacked_sha}."
                )

        return unpacked

    def get_artifact_metadata(
        self,
        organization_id: str,
        object_key: str,
    ) -> VaultArtifact | None:
        """Inspect metadata for a vault artifact without reading or decompressing entire payload."""
        try:
            self._validate_org_id(organization_id)
            target_path = (self.data_root / object_key).resolve()
            vault_root = self.get_org_vault_root(organization_id)

            if not target_path.is_relative_to(vault_root) or not target_path.exists():
                return None

            self._check_no_symlinks(target_path, vault_root)

            stat = target_path.stat()
            filename_stem = target_path.name
            if filename_stem.endswith(".gz"):
                filename_stem = filename_stem[:-3]

            created_iso = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
            rel_key = str(target_path.relative_to(self.data_root)).replace("\\", "/")

            return VaultArtifact(
                object_key=rel_key,
                file_path=target_path,
                sha256=filename_stem,
                raw_byte_size=stat.st_size,  # Approximate if not decompressed
                compressed_byte_size=stat.st_size,
                created_at=created_iso,
                original_filename=target_path.name,
            )
        except Exception as exc:
            logger.debug("Could not get vault metadata for %s: %s", object_key, exc)
            return None
