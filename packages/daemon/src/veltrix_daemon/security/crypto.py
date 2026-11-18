"""Cryptographic Primitives for Veltrix Identity, Authentication & Envelope Encryption.

Provides:
- Argon2id password hashing and constant-time verification using argon2-cffi.
- Password complexity validation.
- AES-256-GCM authenticated envelope encryption using PyCA cryptography.
- Organization Data Encryption Key (DEK) derivation via HKDF-SHA256 (RFC 5869).
"""

import base64
import hashlib
import logging
import os
import re
from typing import NamedTuple

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap, aes_key_unwrap, aes_key_wrap

logger = logging.getLogger("veltrix_daemon.security.crypto")

# Canonical Argon2id Parameters (OWASP Recommended)
DEFAULT_ARGON2_TIME_COST = 3
DEFAULT_ARGON2_MEMORY_COST = 65536  # 64 MB
DEFAULT_ARGON2_PARALLELISM = 4
DEFAULT_ARGON2_HASH_LEN = 32
DEFAULT_ARGON2_SALT_LEN = 16

COMMON_COMPROMISED_PASSWORDS = {
    "password1234",
    "Password123!",
    "Admin123456!",
    "Veltrix1234!",
    "Welcome1234!",
    "P@ssw0rd1234!",
    "Qwerty123456!",
    "Letmein12345!",
}


class CryptoError(Exception):
    """Base exception for cryptographic failures."""


class DecryptionError(CryptoError):
    """Raised when ciphertext decryption or authentication tag validation fails."""


class PasswordComplexityError(CryptoError):
    """Raised when password fails complexity criteria."""


class EncryptedEnvelope(NamedTuple):
    """Structured representation of an envelope-encrypted payload.

    Implements genuine envelope encryption: an independently generated random
    DEK is wrapped using the organization KEK via RFC 3394 AES Key Wrap.
    """

    key_version: int
    wrapped_dek_hex: str
    nonce_hex: str
    ciphertext_hex: str
    tag_hex: str
    aad_text: str


class PasswordManager:
    """Manages Argon2id password hashing and verification."""

    def __init__(
        self,
        time_cost: int = DEFAULT_ARGON2_TIME_COST,
        memory_cost: int = DEFAULT_ARGON2_MEMORY_COST,
        parallelism: int = DEFAULT_ARGON2_PARALLELISM,
        hash_len: int = DEFAULT_ARGON2_HASH_LEN,
        salt_len: int = DEFAULT_ARGON2_SALT_LEN,
    ) -> None:
        self.time_cost = time_cost
        self.memory_cost = memory_cost
        self.parallelism = parallelism
        self.hash_len = hash_len
        self.salt_len = salt_len

        self._hasher = PasswordHasher(
            time_cost=time_cost,
            memory_cost=memory_cost,
            parallelism=parallelism,
            hash_len=hash_len,
            salt_len=salt_len,
        )

    def validate_password_complexity(self, password: str) -> None:
        """Validate password against complexity policy."""
        if len(password) < 12:
            raise PasswordComplexityError("Password must be at least 12 characters long.")
        if not re.search(r"[A-Z]", password):
            raise PasswordComplexityError("Password must contain at least one uppercase letter.")
        if not re.search(r"[a-z]", password):
            raise PasswordComplexityError("Password must contain at least one lowercase letter.")
        if not re.search(r"\d", password):
            raise PasswordComplexityError("Password must contain at least one numerical digit.")
        if not re.search(r'[!@#$%^&*()_+\-=\[\]{}|;:,.<>?/~`"\\]', password):
            raise PasswordComplexityError(
                "Password must contain at least one special character symbol."
            )
        if password in COMMON_COMPROMISED_PASSWORDS:
            raise PasswordComplexityError(
                "Password matches a known compromised common password list."
            )

    def hash_password(self, password: str) -> str:
        """Hash a plaintext password using Argon2id."""
        self.validate_password_complexity(password)
        return self._hasher.hash(password)

    def verify_password(self, password: str, password_hash: str) -> bool:
        """Verify a plaintext password against an Argon2id hash.

        Returns False on any mismatch or corrupted hash without raising exceptions.
        """
        try:
            return self._hasher.verify(password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False
        except Exception:
            logger.warning("Unexpected error during password verification")
            return False

    def needs_rehash(self, password_hash: str) -> bool:
        """Determine if a hash was created with outdated parameters."""
        try:
            return self._hasher.check_needs_rehash(password_hash)
        except Exception:
            return True


# Global default password manager instance
_default_password_manager = PasswordManager()


def hash_password(password: str) -> str:
    """Convenience function to hash a password using the default PasswordManager."""
    return _default_password_manager.hash_password(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Convenience function to verify a password using the default PasswordManager."""
    return _default_password_manager.verify_password(password, password_hash)


def validate_password_complexity(password: str) -> None:
    """Convenience function to validate password complexity."""
    _default_password_manager.validate_password_complexity(password)


def hash_session_token(raw_token: str) -> str:
    """Compute deterministic SHA-256 digest of a session token for safe storage at rest."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class KeyManager:
    """Manages Root/Master key loading and organization KEK/DEK derivation."""

    def __init__(self, master_key_secret: str) -> None:
        self.master_key = self._resolve_master_key(master_key_secret)

    @staticmethod
    def _resolve_master_key(secret: str) -> bytes:
        """Convert environment string to 32-byte master key."""
        # Check if valid base64-encoded 32-byte key
        try:
            decoded = base64.b64decode(secret, validate=True)
            if len(decoded) == 32:
                return decoded
        except Exception:
            pass

        # Otherwise, derive deterministic 32-byte key from secret string using HKDF
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"veltrix-master-key-salt-v1",
            info=b"veltrix-master-key-derivation",
        )
        return hkdf.derive(secret.encode("utf-8"))

    def derive_org_kek(self, organization_id: str, key_version: int = 1) -> bytes:
        """Derive an isolated 256-bit Key Encryption Key for an organization using HKDF-SHA256."""
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=organization_id.encode("utf-8"),
            info=f"veltrix-org-kek-v{key_version}".encode(),
        )
        return hkdf.derive(self.master_key)

    def derive_org_dek(self, organization_id: str, key_version: int = 1) -> bytes:
        """Derive isolated 256-bit KEK (backwards-compatible alias for derive_org_kek)."""
        return self.derive_org_kek(organization_id, key_version=key_version)


def encrypt_envelope(
    kek: bytes, plaintext: bytes, aad: bytes = b"", key_version: int = 1
) -> EncryptedEnvelope:
    """Encrypt plaintext using genuine envelope encryption.

    Generates a cryptographically random 256-bit Data Encryption Key (DEK) for the payload,
    encrypts the plaintext with AES-256-GCM using the DEK and a fresh 96-bit nonce,
    and wraps the DEK with the organization Key Encryption Key (KEK) using RFC 3394 AES Key Wrap.
    """
    if len(kek) != 32:
        raise ValueError("KEK must be exactly 32 bytes (256 bits).")

    # 1. Generate random 256-bit DEK
    dek = os.urandom(32)

    # 2. Fresh 96-bit (12 bytes) cryptographically random nonce
    nonce = os.urandom(12)
    aesgcm = AESGCM(dek)

    # 3. Authenticated encryption with DEK and AAD
    ciphertext_and_tag = aesgcm.encrypt(nonce, plaintext, aad)
    ciphertext = ciphertext_and_tag[:-16]
    tag = ciphertext_and_tag[-16:]

    # 4. Wrap DEK with KEK using RFC 3394 AES Key Wrap (produces 40 bytes)
    wrapped_dek = aes_key_wrap(kek, dek)

    return EncryptedEnvelope(
        key_version=key_version,
        wrapped_dek_hex=wrapped_dek.hex(),
        nonce_hex=nonce.hex(),
        ciphertext_hex=ciphertext.hex(),
        tag_hex=tag.hex(),
        aad_text=aad.decode("utf-8", errors="replace"),
    )


def decrypt_envelope(kek: bytes, envelope: EncryptedEnvelope, aad: bytes = b"") -> bytes:
    """Decrypt an EncryptedEnvelope using RFC 3394 unwrap and AES-256-GCM.

    Unwraps the DEK using the organization KEK, then verifies the authentication
    tag and AAD during AES-256-GCM decryption.
    Raises DecryptionError on tampering or wrong key without disclosing sensitive AAD info.
    """
    if len(kek) != 32:
        raise ValueError("KEK must be exactly 32 bytes (256 bits).")

    try:
        wrapped_dek = bytes.fromhex(envelope.wrapped_dek_hex)
        nonce = bytes.fromhex(envelope.nonce_hex)
        ciphertext = bytes.fromhex(envelope.ciphertext_hex)
        tag = bytes.fromhex(envelope.tag_hex)
    except ValueError as exc:
        raise DecryptionError(f"Malformed hex encoding in encrypted envelope: {exc}") from exc

    if len(wrapped_dek) != 40:
        raise DecryptionError(
            f"Invalid wrapped DEK length: expected 40 bytes, got {len(wrapped_dek)}"
        )
    if len(nonce) != 12:
        raise DecryptionError(f"Invalid nonce length: expected 12 bytes, got {len(nonce)}")
    if len(tag) != 16:
        raise DecryptionError(
            f"Invalid authentication tag length: expected 16 bytes, got {len(tag)}"
        )

    # Verify AAD text matches expected AAD without disclosing mismatch contents (FIND-MS02-12)
    expected_aad_text = aad.decode("utf-8", errors="replace")
    if envelope.aad_text != expected_aad_text:
        raise DecryptionError("Decryption failed: authentication verification failed.")

    # 1. Unwrap DEK using KEK
    try:
        dek = aes_key_unwrap(kek, wrapped_dek)
    except InvalidUnwrap as exc:
        raise DecryptionError("Decryption failed: authentication verification failed.") from exc
    except Exception as exc:
        raise DecryptionError("Decryption failed: authentication verification failed.") from exc

    # 2. Decrypt ciphertext with DEK
    ciphertext_and_tag = ciphertext + tag
    aesgcm = AESGCM(dek)

    try:
        return aesgcm.decrypt(nonce, ciphertext_and_tag, aad)
    except InvalidTag as exc:
        raise DecryptionError("Decryption failed: authentication verification failed.") from exc
    except Exception as exc:
        raise DecryptionError(f"Decryption failed: {exc}") from exc


def encrypt_aes_gcm(
    key: bytes, plaintext: bytes, aad: bytes = b"", key_version: int = 1
) -> EncryptedEnvelope:
    """Envelope encrypt plaintext using key as KEK."""
    return encrypt_envelope(kek=key, plaintext=plaintext, aad=aad, key_version=key_version)


def decrypt_aes_gcm(key: bytes, envelope: EncryptedEnvelope, aad: bytes = b"") -> bytes:
    """Envelope decrypt ciphertext using key as KEK."""
    return decrypt_envelope(kek=key, envelope=envelope, aad=aad)
