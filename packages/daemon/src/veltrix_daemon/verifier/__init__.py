"""Scientific Savings Verification and Cryptographic Ledger Subsystem (MS-09)."""

from veltrix_daemon.verifier.bridge import compute_financial_bridge, compute_signed_cash_realization
from veltrix_daemon.verifier.did import (
    compute_rambachan_roth_bounds,
    estimate_callaway_santanna_did,
)
from veltrix_daemon.verifier.gating import check_identification_preconditions
from veltrix_daemon.verifier.ledger import (
    audit_hash_chain,
    canonicalize_json,
    compute_block_hash,
    compute_merkle_root,
    compute_payload_hash,
    derive_row_uuid,
    generate_ed25519_keypair,
    generate_merkle_proof,
    hash_merkle_leaf,
    hash_merkle_node,
    sign_checkpoint_block,
    verify_checkpoint_signature,
    verify_merkle_proof,
)
from veltrix_daemon.verifier.models import (
    AttributionMethod,
    CostBasis,
    EvidenceGrade,
    LedgerCheckpointDTO,
    LedgerEventDTO,
    LedgerEventType,
    SavingsClassification,
    VerificationStatus,
)
from veltrix_daemon.verifier.scm import (
    project_onto_simplex,
    run_synthetic_control_verification,
    solve_scm_weights,
)
from veltrix_daemon.verifier.service import SavingsVerificationService

__all__ = [
    "AttributionMethod",
    "CostBasis",
    "EvidenceGrade",
    "LedgerCheckpointDTO",
    "LedgerEventDTO",
    "LedgerEventType",
    "SavingsClassification",
    "SavingsVerificationService",
    "VerificationStatus",
    "audit_hash_chain",
    "canonicalize_json",
    "check_identification_preconditions",
    "compute_block_hash",
    "compute_financial_bridge",
    "compute_merkle_root",
    "compute_payload_hash",
    "compute_rambachan_roth_bounds",
    "compute_signed_cash_realization",
    "derive_row_uuid",
    "estimate_callaway_santanna_did",
    "generate_ed25519_keypair",
    "generate_merkle_proof",
    "hash_merkle_leaf",
    "hash_merkle_node",
    "project_onto_simplex",
    "run_synthetic_control_verification",
    "sign_checkpoint_block",
    "solve_scm_weights",
    "verify_checkpoint_signature",
    "verify_merkle_proof",
]
