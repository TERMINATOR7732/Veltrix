"""Unit Tests for Veltrix Cryptographic Primitives (MS-02).

Validates Argon2id password hashing, password complexity policies,
session token hashing, HKDF-SHA256 key derivation, and AES-256-GCM envelope encryption.
"""

import os

import pytest

from veltrix_daemon.security.crypto import (
    DecryptionError,
    EncryptedEnvelope,
    KeyManager,
    PasswordComplexityError,
    PasswordManager,
    decrypt_aes_gcm,
    decrypt_envelope,
    encrypt_aes_gcm,
    encrypt_envelope,
    hash_password,
    hash_session_token,
    validate_password_complexity,
    verify_password,
)

# --- Argon2id & Password Complexity Tests ---


def test_password_complexity_valid() -> None:
    """Verify strong passwords satisfy all complexity rules."""
    valid_passwords = [
        "Correct-Horse-Battery-Staple-99!",
        "SecurePassword123#",
        "Veltrix_Super_Secure_2026$",
    ]
    for pwd in valid_passwords:
        validate_password_complexity(pwd)  # Should not raise


@pytest.mark.parametrize(
    "invalid_password, expected_error_fragment",
    [
        ("Short1!", "at least 12 characters"),
        ("nouppercasehere1234!", "uppercase letter"),
        ("NOLOWERCASEHERE1234!", "lowercase letter"),
        ("NoDigitsInThisPassword!", "numerical digit"),
        ("NoSpecialSymbolsHere1234", "special character symbol"),
        ("Password123!", "known compromised"),
        ("Veltrix1234!", "known compromised"),
    ],
)
def test_password_complexity_rejections(
    invalid_password: str, expected_error_fragment: str
) -> None:
    """Verify invalid passwords trigger appropriate PasswordComplexityError."""
    with pytest.raises(PasswordComplexityError, match=expected_error_fragment):
        validate_password_complexity(invalid_password)


def test_argon2id_hashing_and_verification() -> None:
    """Verify Argon2id password hashing and verification cycle."""
    password = "SuperStrongPassword2026!"
    hashed = hash_password(password)

    # Verify OWASP Argon2id prefix
    assert hashed.startswith("$argon2id$v=19$")

    # Positive verification
    assert verify_password(password, hashed) is True

    # Negative verification with wrong password
    assert verify_password("WrongPassword2026!", hashed) is False

    # Negative verification with corrupt hash
    assert verify_password(password, "malformed_argon2_hash_string") is False
    assert verify_password(password, "$argon2id$v=19$invalid$corrupted") is False


def test_argon2id_custom_cost_parameters() -> None:
    """Verify PasswordManager behaves correctly with custom parameters."""
    pm = PasswordManager(time_cost=1, memory_cost=32768, parallelism=2)
    pwd = "CustomCostPassword123!"
    h = pm.hash_password(pwd)
    assert pm.verify_password(pwd, h) is True
    assert pm.needs_rehash(h) is False

    # A hash with time_cost=1 should need rehash under standard settings (time_cost=3)
    standard_pm = PasswordManager()
    assert standard_pm.needs_rehash(h) is True


def test_session_token_hashing() -> None:
    """Verify session token hashing produces deterministic SHA-256 digests."""
    raw_token_1 = "test_raw_token_alpha_1234567890"
    raw_token_2 = "test_raw_token_bravo_1234567890"

    hash_1 = hash_session_token(raw_token_1)
    hash_1_repeat = hash_session_token(raw_token_1)
    hash_2 = hash_session_token(raw_token_2)

    assert len(hash_1) == 64
    assert hash_1 == hash_1_repeat
    assert hash_1 != hash_2
    assert hash_1 == hash_1.lower()


# --- Key Derivation Tests (HKDF-SHA256) ---


def test_key_manager_master_key_resolution() -> None:
    """Verify Master Key derivation from raw strings and base64 encoded bytes."""
    km1 = KeyManager("my-super-secret-master-passphrase")
    assert len(km1.master_key) == 32

    # Deterministic master key from identical passphrase
    km2 = KeyManager("my-super-secret-master-passphrase")
    assert km1.master_key == km2.master_key

    # Distinct master key from different passphrase
    km3 = KeyManager("another-different-passphrase")
    assert km1.master_key != km3.master_key

    # Base64 pre-encoded 32-byte key
    raw_32 = os.urandom(32)
    import base64

    b64_key = base64.b64encode(raw_32).decode("ascii")
    km_b64 = KeyManager(b64_key)
    assert km_b64.master_key == raw_32


def test_hkdf_org_dek_derivation_isolation() -> None:
    """Verify HKDF-SHA256 derives isolated DEKs per organization and version."""
    km = KeyManager("veltrix-test-master-key-seed")

    dek_org_a = km.derive_org_dek("org_alpha_uuid_111")
    dek_org_b = km.derive_org_dek("org_bravo_uuid_222")

    assert len(dek_org_a) == 32
    assert len(dek_org_b) == 32
    # Distinct orgs MUST have distinct encryption keys
    assert dek_org_a != dek_org_b

    # Same org produces deterministic key
    dek_org_a_repeat = km.derive_org_dek("org_alpha_uuid_111")
    assert dek_org_a == dek_org_a_repeat

    # Key version rotation yields distinct key
    dek_org_a_v2 = km.derive_org_dek("org_alpha_uuid_111", key_version=2)
    assert dek_org_a != dek_org_a_v2


# --- AES-256-GCM Envelope Encryption Tests ---


def test_aes_gcm_roundtrip_with_aad() -> None:
    """Verify AES-256-GCM encryption and decryption with AAD."""
    key = os.urandom(32)
    plaintext = b"ibm-cloud-api-key-live-super-secret-xyz"
    aad = b"tenant:org_12345:resource:iam_credential"

    envelope = encrypt_aes_gcm(key=key, plaintext=plaintext, aad=aad, key_version=1)

    assert envelope.key_version == 1
    assert len(bytes.fromhex(envelope.wrapped_dek_hex)) == 40
    assert len(bytes.fromhex(envelope.nonce_hex)) == 12
    assert len(bytes.fromhex(envelope.tag_hex)) == 16
    assert envelope.aad_text == aad.decode("utf-8")

    decrypted = decrypt_aes_gcm(key=key, envelope=envelope, aad=aad)
    assert decrypted == plaintext


def test_genuine_envelope_encryption() -> None:
    """Verify that encrypt_envelope uses a unique random DEK and RFC 3394 key wrapping."""
    km = KeyManager("test_master_key_secret_32bytes_pass")
    kek = km.derive_org_kek("org_test_1")
    plaintext = b"super-secret-ibm-credentials"
    aad = b"tenant:org_test_1"

    env1 = encrypt_envelope(kek=kek, plaintext=plaintext, aad=aad)
    env2 = encrypt_envelope(kek=kek, plaintext=plaintext, aad=aad)

    # Different random DEKs wrapped under the same KEK
    assert env1.wrapped_dek_hex != env2.wrapped_dek_hex
    assert len(bytes.fromhex(env1.wrapped_dek_hex)) == 40

    # Decrypt both
    assert decrypt_envelope(kek=kek, envelope=env1, aad=aad) == plaintext
    assert decrypt_envelope(kek=kek, envelope=env2, aad=aad) == plaintext


def test_aes_gcm_decryption_wrong_key() -> None:
    """Verify decryption fails when using the wrong key."""
    key_correct = os.urandom(32)
    key_wrong = os.urandom(32)
    plaintext = b"confidential-data-payload"

    envelope = encrypt_aes_gcm(key=key_correct, plaintext=plaintext)

    with pytest.raises(DecryptionError, match="authentication verification failed"):
        decrypt_aes_gcm(key=key_wrong, envelope=envelope)


def test_aes_gcm_decryption_tampered_ciphertext() -> None:
    """Verify tampering with ciphertext bytes raises DecryptionError."""
    key = os.urandom(32)
    plaintext = b"confidential-data-payload"
    envelope = encrypt_aes_gcm(key=key, plaintext=plaintext)

    # Flip one byte in ciphertext
    ct_bytes = bytearray(bytes.fromhex(envelope.ciphertext_hex))
    ct_bytes[0] ^= 0xFF
    tampered_envelope = EncryptedEnvelope(
        key_version=envelope.key_version,
        wrapped_dek_hex=envelope.wrapped_dek_hex,
        nonce_hex=envelope.nonce_hex,
        ciphertext_hex=ct_bytes.hex(),
        tag_hex=envelope.tag_hex,
        aad_text=envelope.aad_text,
    )

    with pytest.raises(DecryptionError, match="authentication verification failed"):
        decrypt_aes_gcm(key=key, envelope=tampered_envelope)


def test_aes_gcm_decryption_tampered_tag() -> None:
    """Verify tampering with authentication tag raises DecryptionError."""
    key = os.urandom(32)
    plaintext = b"confidential-data-payload"
    envelope = encrypt_aes_gcm(key=key, plaintext=plaintext)

    # Tamper with the tag
    tag_bytes = bytearray(bytes.fromhex(envelope.tag_hex))
    tag_bytes[0] ^= 0xAA
    tampered_envelope = EncryptedEnvelope(
        key_version=envelope.key_version,
        wrapped_dek_hex=envelope.wrapped_dek_hex,
        nonce_hex=envelope.nonce_hex,
        ciphertext_hex=envelope.ciphertext_hex,
        tag_hex=tag_bytes.hex(),
        aad_text=envelope.aad_text,
    )

    with pytest.raises(DecryptionError, match="authentication verification failed"):
        decrypt_aes_gcm(key=key, envelope=tampered_envelope)


def test_aes_gcm_decryption_tampered_aad() -> None:
    """Verify AAD mismatch between encrypt and decrypt raises generic DecryptionError."""
    key = os.urandom(32)
    plaintext = b"confidential-data-payload"
    aad_original = b"org_alpha"
    aad_tampered = b"org_bravo"

    envelope = encrypt_aes_gcm(key=key, plaintext=plaintext, aad=aad_original)

    # Provide different AAD at decryption (generic failure message, no AAD leaked)
    with pytest.raises(DecryptionError, match="authentication verification failed"):
        decrypt_aes_gcm(key=key, envelope=envelope, aad=aad_tampered)


def test_aes_gcm_invalid_key_length() -> None:
    """Verify non-32-byte keys are rejected immediately."""
    with pytest.raises(ValueError, match="must be exactly 32 bytes"):
        encrypt_aes_gcm(key=b"too-short", plaintext=b"test")

    envelope = EncryptedEnvelope(1, "aa" * 40, "aa" * 12, "bb" * 16, "cc" * 16, "")
    with pytest.raises(ValueError, match="must be exactly 32 bytes"):
        decrypt_aes_gcm(key=b"too-short", envelope=envelope)


def test_aes_gcm_malformed_envelope() -> None:
    """Verify invalid hex or unexpected nonce lengths raise DecryptionError."""
    key = os.urandom(32)

    # Malformed hex
    bad_hex_envelope = EncryptedEnvelope(1, "aa" * 40, "not-hex!", "beef", "tag", "")
    with pytest.raises(DecryptionError, match="Malformed hex encoding"):
        decrypt_aes_gcm(key=key, envelope=bad_hex_envelope)

    # Invalid nonce length (e.g. 8 bytes instead of 12)
    short_nonce_envelope = EncryptedEnvelope(1, "aa" * 40, "aa" * 8, "bb" * 16, "cc" * 16, "")
    with pytest.raises(DecryptionError, match="Invalid nonce length"):
        decrypt_aes_gcm(key=key, envelope=short_nonce_envelope)
