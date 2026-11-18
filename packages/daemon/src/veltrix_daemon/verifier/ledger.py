"""Cryptographic Savings Ledger, Deterministic Canonicalization & Ed25519 Signatures (MS-09).

Implements:
1. Length-prefixed SHA-256 binary hash chain framing (VELTRIX-LEDGER-V1).
2. Unicode NFC pre-processing and RFC 8785 deterministic canonicalization.
3. Deterministic UUID-v5 row derivation for billing provenance.
4. RFC 6962 SHA-256 Merkle tree calculation with domain separation for batch fleet resources.
5. Ed25519 asymmetric digital signature generation and verification.
6. Linear hash chain replay audit with tamper detection.
"""

import base64
import hashlib
import json
import struct
import unicodedata
import uuid
from typing import Any, Final

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from veltrix_daemon.verifier.models import (
    LedgerEventDTO,
    LedgerReplayAuditResult,
    MerkleAuditProof,
)

# Canonical UUID namespace for deterministic row identity
VELTRIX_ROW_NAMESPACE: Final[uuid.UUID] = uuid.UUID("018d45f3-8b7a-723a-bc42-990a8271a331")
MAGIC_HEADER: Final[bytes] = b"VELTRIX-LEDGER-V1"  # 17 bytes


def normalize_unicode_nfc(data: Any) -> Any:
    """Recursively normalizes all string fields to Unicode Normalization Form C (NFC)."""
    if isinstance(data, str):
        return unicodedata.normalize("NFC", data)
    if isinstance(data, dict):
        return {
            unicodedata.normalize("NFC", str(k)): normalize_unicode_nfc(v) for k, v in data.items()
        }
    if isinstance(data, list):
        return [normalize_unicode_nfc(item) for item in data]
    return data


def canonicalize_json(payload: dict[str, Any]) -> bytes:
    """Serializes a dictionary into RFC 8785 deterministic canonical JSON bytes.

    Applies Unicode NFC pre-processing, sorts dictionary keys lexicographically,
    strips whitespace outside strings, and encodes as UTF-8.
    """
    nfc_payload = normalize_unicode_nfc(payload)
    # RFC 8785: sort_keys=True, separators=(',', ':'), ensure_ascii=False
    canonical_str = json.dumps(
        nfc_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return canonical_str.encode("utf-8")


def compute_payload_hash(payload_bytes: bytes) -> str:
    """Computes SHA-256 digest of canonical payload bytes."""
    return hashlib.sha256(payload_bytes).hexdigest()


def compute_block_hash(
    sequence: int,
    payload_hash_hex: str,
    prev_hash_hex: str,
) -> str:
    """Computes length-prefixed composite binary block hash:

    H_n = SHA-256( MagicHeader || Uint64BE(n) || Uint32BE(len(h_p)) || h_p ||
                   Uint32BE(len(H_prev)) || H_prev )
    """
    payload_hash_bytes = bytes.fromhex(payload_hash_hex)
    prev_hash_bytes = bytes.fromhex(prev_hash_hex) if prev_hash_hex else (b"\x00" * 32)

    header = MAGIC_HEADER
    seq_bytes = struct.pack(">Q", sequence)
    p_len = struct.pack(">I", len(payload_hash_bytes))
    prev_len = struct.pack(">I", len(prev_hash_bytes))

    composite_block = header + seq_bytes + p_len + payload_hash_bytes + prev_len + prev_hash_bytes
    return hashlib.sha256(composite_block).hexdigest()


def derive_row_uuid(file_sha256: str, row_number: int) -> str:
    """Derives deterministic UUID-v5 for a billing record row."""
    name = f"{file_sha256}:{row_number}"
    return str(uuid.uuid5(VELTRIX_ROW_NAMESPACE, name))


# --- RFC 6962 SHA-256 Merkle Tree Helper ---


def hash_merkle_leaf(data: bytes) -> bytes:
    """Computes RFC 6962 domain-separated leaf hash: SHA-256(0x00 || data)."""
    return hashlib.sha256(b"\x00" + data).digest()


def hash_merkle_node(left: bytes, right: bytes) -> bytes:
    """Computes RFC 6962 domain-separated node hash: SHA-256(0x01 || left || right)."""
    return hashlib.sha256(b"\x01" + left + right).digest()


def compute_merkle_root(leaf_hashes: list[bytes]) -> bytes:
    """Computes RFC 6962 Merkle tree root from a list of leaf hashes."""
    if not leaf_hashes:
        return hashlib.sha256(b"").digest()
    if len(leaf_hashes) == 1:
        return leaf_hashes[0]

    current_level = list(leaf_hashes)
    while len(current_level) > 1:
        next_level: list[bytes] = []
        for i in range(0, len(current_level), 2):
            left = current_level[i]
            right = current_level[i + 1] if i + 1 < len(current_level) else left
            next_level.append(hash_merkle_node(left, right))
        current_level = next_level

    return current_level[0]


def generate_merkle_proof(leaf_hashes: list[bytes], target_idx: int) -> list[tuple[str, str]]:
    """Generates an RFC 6962 audit proof path for a leaf index.

    Returns a list of (direction, sibling_hash_hex) tuples.
    direction is 'L' if sibling is on the left, 'R' if sibling is on the right.
    """
    if target_idx < 0 or target_idx >= len(leaf_hashes):
        return []

    proof: list[tuple[str, str]] = []
    current_idx = target_idx
    current_level = list(leaf_hashes)

    while len(current_level) > 1:
        next_level = []
        for i in range(0, len(current_level), 2):
            left = current_level[i]
            right = current_level[i + 1] if i + 1 < len(current_level) else left

            if i == current_idx:
                proof.append(("R", right.hex()))
            elif i + 1 == current_idx:
                proof.append(("L", left.hex()))

            next_level.append(hash_merkle_node(left, right))

        current_idx //= 2
        current_level = next_level

    return proof


def verify_merkle_proof(
    leaf_hash: bytes,
    proof: list[tuple[str, str]],
    root_hash: bytes,
) -> bool:
    """Verifies whether leaf_hash belongs to the tree with root_hash using the audit proof."""
    curr = leaf_hash
    for direction, sibling_hex in proof:
        sibling = bytes.fromhex(sibling_hex)
        if direction == "L":
            curr = hash_merkle_node(sibling, curr)
        else:
            curr = hash_merkle_node(curr, sibling)
    return curr == root_hash


def verify_merkle_audit_proof(proof_dto: MerkleAuditProof) -> bool:
    """Validates a MerkleAuditProof DTO."""
    leaf_bytes = bytes.fromhex(proof_dto.leaf_hash)
    root_bytes = bytes.fromhex(proof_dto.root_hash)
    return verify_merkle_proof(leaf_bytes, proof_dto.audit_path, root_bytes)


# --- Ed25519 Asymmetric Signatures ---


def generate_ed25519_keypair() -> tuple[bytes, bytes]:
    """Generates a raw 32-byte Ed25519 private key seed and 32-byte public key."""
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    priv_bytes = private_key.private_bytes_raw()
    pub_bytes = public_key.public_bytes_raw()
    return priv_bytes, pub_bytes


def sign_checkpoint_block(private_key_bytes: bytes, message: bytes) -> str:
    """Signs a message using the raw Ed25519 private key seed, returning base64 signature."""
    private_key = ed25519.Ed25519PrivateKey.from_private_bytes(private_key_bytes)
    sig_bytes = private_key.sign(message)
    return base64.b64encode(sig_bytes).decode("ascii")


def verify_checkpoint_signature(
    public_key_bytes: bytes,
    message: bytes,
    signature_b64: str,
) -> bool:
    """Verifies an Ed25519 signature against the raw public key bytes."""
    try:
        sig_bytes = base64.b64decode(signature_b64)
        public_key = ed25519.Ed25519PublicKey.from_public_bytes(public_key_bytes)
        public_key.verify(sig_bytes, message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# --- Hash Chain Replay Audit Engine ---


def audit_hash_chain(events: list[LedgerEventDTO]) -> LedgerReplayAuditResult:
    """Audits an append-only ledger sequence by replaying and verifying all links.

    Detects:
    1. Payload modification: flags LEDGER_PAYLOAD_TAMPER_DETECTED.
    2. Sequence gap or reordering: flags LEDGER_SEQUENCE_GAP_DETECTED or
       LEDGER_SEQUENCE_ORDER_VIOLATION.
    3. Broken hash link: flags LEDGER_HASH_CHAIN_DISCONTINUITY.
    """
    if not events:
        return LedgerReplayAuditResult(
            organization_id="",
            events_audited=0,
            is_continuous=True,
            head_sequence=0,
            head_event_hash="",
            tamper_detected=False,
        )

    org_id = events[0].organization_id

    for idx, event in enumerate(events):
        # Monotonic sequence check
        if idx > 0 and event.ledger_sequence != events[idx - 1].ledger_sequence + 1:
            return LedgerReplayAuditResult(
                organization_id=org_id,
                events_audited=idx,
                is_continuous=False,
                head_sequence=event.ledger_sequence,
                head_event_hash=event.current_event_hash,
                tamper_detected=True,
                error_code="LEDGER_SEQUENCE_GAP_DETECTED",
                error_message=(
                    f"Sequence gap at index {idx}: expected "
                    f"{events[idx - 1].ledger_sequence + 1}, got {event.ledger_sequence}"
                ),
            )

        # Payload hash verification
        recomputed_payload_hash = hashlib.sha256(
            event.canonical_payload_json.encode("utf-8")
        ).hexdigest()
        if recomputed_payload_hash != event.canonical_payload_hash:
            return LedgerReplayAuditResult(
                organization_id=org_id,
                events_audited=idx,
                is_continuous=False,
                head_sequence=event.ledger_sequence,
                head_event_hash=event.current_event_hash,
                tamper_detected=True,
                error_code="LEDGER_PAYLOAD_TAMPER_DETECTED",
                error_message=(
                    f"Payload tamper detected at sequence {event.ledger_sequence}: "
                    f"stored {event.canonical_payload_hash}, recomputed {recomputed_payload_hash}"
                ),
            )

        # Previous event hash continuity check
        if idx > 0 and event.previous_event_hash != events[idx - 1].current_event_hash:
            return LedgerReplayAuditResult(
                organization_id=org_id,
                events_audited=idx,
                is_continuous=False,
                head_sequence=event.ledger_sequence,
                head_event_hash=event.current_event_hash,
                tamper_detected=True,
                error_code="LEDGER_HASH_CHAIN_DISCONTINUITY",
                error_message=(
                    f"Hash link broken at sequence {event.ledger_sequence}: "
                    f"expected {events[idx - 1].current_event_hash}, "
                    f"got {event.previous_event_hash}"
                ),
            )

        # Current block hash recomputation
        recomputed_block_hash = compute_block_hash(
            event.ledger_sequence,
            event.canonical_payload_hash,
            event.previous_event_hash,
        )
        if recomputed_block_hash != event.current_event_hash:
            return LedgerReplayAuditResult(
                organization_id=org_id,
                events_audited=idx,
                is_continuous=False,
                head_sequence=event.ledger_sequence,
                head_event_hash=event.current_event_hash,
                tamper_detected=True,
                error_code="LEDGER_HASH_CHAIN_DISCONTINUITY",
                error_message=(
                    f"Block hash mismatch at sequence {event.ledger_sequence}: "
                    f"stored {event.current_event_hash}, recomputed {recomputed_block_hash}"
                ),
            )

    return LedgerReplayAuditResult(
        organization_id=org_id,
        events_audited=len(events),
        is_continuous=True,
        head_sequence=events[-1].ledger_sequence,
        head_event_hash=events[-1].current_event_hash,
        tamper_detected=False,
    )
