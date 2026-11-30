"""Unit tests for MS-09 Cryptographic Savings Ledger & Ed25519 Signatures."""

import hashlib

from veltrix_daemon.verifier.ledger import (
    audit_hash_chain,
    canonicalize_json,
    compute_block_hash,
    compute_checkpoint_manifest_hash,
    compute_payload_hash,
    derive_row_uuid,
    generate_ed25519_keypair,
    sign_checkpoint_block,
    verify_checkpoint_signature,
)
from veltrix_daemon.verifier.models import LedgerEventDTO, LedgerEventType


def test_checkpoint_manifest_computation_and_signature() -> None:
    """Verifies SCN-P07-046: Cryptographic Ledger Checkpoint Manifest Hash & Ed25519 Signature."""
    manifest_payload = {
        "checkpoint_sequence": 1,
        "org_id": "018d45f3-8b7a-723a-bc42-990a8271a331",
        "up_to_sequence": 10,
        "root_hash": "a" * 64,
        "event_count": 10,
        "tot_cash": 150000000,
        "tot_avoid": 50000000,
    }
    manifest_hash = compute_checkpoint_manifest_hash(manifest_payload)
    assert len(manifest_hash) == 64

    # Sign manifest digest with Ed25519
    priv_bytes, pub_bytes = generate_ed25519_keypair()
    sig_b64 = sign_checkpoint_block(priv_bytes, bytes.fromhex(manifest_hash))
    assert verify_checkpoint_signature(pub_bytes, bytes.fromhex(manifest_hash), sig_b64) is True

    # Tampered manifest fails signature verification
    tampered_payload = dict(manifest_payload, tot_cash=150000001)
    tampered_hash = compute_checkpoint_manifest_hash(tampered_payload)
    assert verify_checkpoint_signature(pub_bytes, bytes.fromhex(tampered_hash), sig_b64) is False


def test_tampered_ledger_leaf_bit_flip_detection() -> None:
    """Verifies SCN-P07-2-024: Tampered Ledger Block Bit-Flip Cryptographic Detection."""
    org_id = "018d45f3-8b7a-723a-bc42-990a8271a331"
    raw_payload = {"seq": 1, "resource": "res-1", "cash_savings_micros": 50000000}
    p_bytes = canonicalize_json(raw_payload)
    p_hash = compute_payload_hash(p_bytes)
    block_hash = compute_block_hash(1, p_hash, "00" * 32)

    event = LedgerEventDTO(
        ledger_sequence=1,
        organization_id=org_id,
        event_id="ev-001",
        event_type=LedgerEventType.SAVINGS_VERIFIED,
        occurred_at_utc="2026-11-09T12:00:00Z",
        canonical_payload_json=p_bytes.decode("utf-8"),
        canonical_payload_hash=p_hash,
        previous_event_hash="00" * 32,
        current_event_hash=block_hash,
    )

    clean_audit = audit_hash_chain([event])
    assert clean_audit.tamper_detected is False

    # Corrupt block hash by bit-flip
    corrupted_event = event.model_copy()
    corrupted_bytes = bytearray(bytes.fromhex(block_hash))
    corrupted_bytes[0] ^= 0x01
    corrupted_event.current_event_hash = corrupted_bytes.hex()

    corrupt_audit = audit_hash_chain([corrupted_event])
    assert corrupt_audit.tamper_detected is True
    assert corrupt_audit.error_code == "LEDGER_HASH_CHAIN_DISCONTINUITY"


def test_ed25519_block_signature_and_verification() -> None:
    """Verifies SCN-P07-047: Ed25519 Cryptographic Block Signature & Verification."""
    priv_bytes, pub_bytes = generate_ed25519_keypair()
    assert len(priv_bytes) == 32
    assert len(pub_bytes) == 32

    message = b"VELTRIX_LEDGER_ROOT_EPOCH_1042_HASH_4f53cda18c2baa0c"
    sig_b64 = sign_checkpoint_block(priv_bytes, message)
    assert isinstance(sig_b64, str)
    assert len(sig_b64) > 0

    # 1. Valid signature passes
    assert verify_checkpoint_signature(pub_bytes, message, sig_b64) is True

    # 2. Tampered message fails
    tampered_msg = b"VELTRIX_LEDGER_ROOT_EPOCH_1042_HASH_FORGED"
    assert verify_checkpoint_signature(pub_bytes, tampered_msg, sig_b64) is False

    # 3. Wrong public key fails
    _, other_pub = generate_ed25519_keypair()
    assert verify_checkpoint_signature(other_pub, message, sig_b64) is False


def test_length_prefixed_injective_framing() -> None:
    """Verifies Fixture 33: Length-Prefixed Injective Framing Delimiter Test (AUDIT-P06-07)."""
    # Distinct payload hashes and sequence numbers
    h1 = "aa" * 32
    h2 = "bb" * 32
    prev = "00" * 32

    block_hash_1 = compute_block_hash(sequence=1, payload_hash_hex=h1, prev_hash_hex=prev)
    block_hash_2 = compute_block_hash(sequence=2, payload_hash_hex=h1, prev_hash_hex=prev)
    block_hash_3 = compute_block_hash(sequence=1, payload_hash_hex=h2, prev_hash_hex=prev)

    assert block_hash_1 != block_hash_2
    assert block_hash_1 != block_hash_3
    assert len(block_hash_1) == 64


def test_unicode_nfc_canonicalization() -> None:
    """Verifies Fixture 34: Unicode NFC Normalization Collision Test (AUDIT-P06-07)."""
    # Precomposed 'e with acute' (NFC: \u00e9) vs Decomposed 'e + combining acute' (NFD: e\u0301)
    str_nfc = "caf\u00e9"
    str_nfd = "cafe\u0301"
    assert str_nfc != str_nfd  # Distinct Unicode code points

    payload_nfc = {"location": str_nfc, "savings_micros": 1000}
    payload_nfd = {"location": str_nfd, "savings_micros": 1000}

    canon_nfc = canonicalize_json(payload_nfc)
    canon_nfd = canonicalize_json(payload_nfd)

    assert canon_nfc == canon_nfd
    assert compute_payload_hash(canon_nfc) == compute_payload_hash(canon_nfd)


def test_deterministic_row_uuid() -> None:
    """Verifies deterministic UUID-v5 row identity."""
    file_hash = hashlib.sha256(b"source_billing_file_202611.csv").hexdigest()
    uuid_1 = derive_row_uuid(file_hash, row_number=42)
    uuid_2 = derive_row_uuid(file_hash, row_number=42)
    uuid_diff_row = derive_row_uuid(file_hash, row_number=43)

    assert uuid_1 == uuid_2  # Bit-for-bit reproducible
    assert uuid_1 != uuid_diff_row


def test_hash_chain_replay_audit_tamper_detection() -> None:
    """Verifies Fixtures 35 & 36: Hash Chain Continuity and Tamper Detection."""
    org_id = "018d45f3-8b7a-723a-bc42-990a8271a331"

    # Construct valid 3-event chain
    prev = "00" * 32
    events: list[LedgerEventDTO] = []
    for seq in range(1, 4):
        p_bytes = canonicalize_json({"seq": seq, "savings": seq * 100})
        p_hash = compute_payload_hash(p_bytes)
        c_hash = compute_block_hash(seq, p_hash, prev)
        event = LedgerEventDTO(
            ledger_sequence=seq,
            organization_id=org_id,
            event_id=f"ev-{seq}",
            event_type=LedgerEventType.SAVINGS_VERIFIED,
            occurred_at_utc="2026-11-09T10:00:00Z",
            canonical_payload_json=p_bytes.decode("utf-8"),
            canonical_payload_hash=p_hash,
            previous_event_hash=prev,
            current_event_hash=c_hash,
        )
        events.append(event)
        prev = c_hash

    # 1. Clean audit passes
    clean_audit = audit_hash_chain(events)
    assert clean_audit.is_continuous is True
    assert clean_audit.tamper_detected is False
    assert clean_audit.events_audited == 3

    # 2. Corrupt payload on event 2
    corrupt_events = [e.model_copy() for e in events]
    corrupt_events[1].canonical_payload_json = '{"seq":2,"savings":99999}'  # Tampered
    tamper_audit = audit_hash_chain(corrupt_events)
    assert tamper_audit.tamper_detected is True
    assert tamper_audit.error_code == "LEDGER_PAYLOAD_TAMPER_DETECTED"

    # 3. Sequence gap
    gap_events = [events[0], events[2]]  # Dropped event 1
    gap_audit = audit_hash_chain(gap_events)
    assert gap_audit.tamper_detected is True
    assert gap_audit.error_code == "LEDGER_SEQUENCE_GAP_DETECTED"
