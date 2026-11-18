"""Identification Gating Dispatch Engine (MS-09 / WP-09.4).

Enforces strict econometric identification assumptions:
1. Prohibits unprincipled fallback to alternative estimators upon assumption failure.
2. Checks donor pool size bounds (J >= 19 for p <= 0.05).
3. Enforces the Mandatory In-Guest Memory Invariant (CORR-P05-05).
4. Verifies observation window sufficiency (N_pre >= 14d, N_post >= 7d).
"""

from typing import Final

from veltrix_daemon.verifier.models import (
    AttributionMethod,
    EvidenceGrade,
    VerificationStatus,
)

MIN_PRE_HOURS: Final[int] = 336  # 14 days
MIN_POST_HOURS: Final[int] = 168  # 7 days


class IdentificationCheckResult:
    """Result of econometric identification screening."""

    def __init__(
        self,
        is_admissible: bool,
        status: VerificationStatus,
        evidence_grade: EvidenceGrade,
        error_code: str | None = None,
        reason: str | None = None,
    ) -> None:
        self.is_admissible = is_admissible
        self.status = status
        self.evidence_grade = evidence_grade
        self.error_code = error_code
        self.reason = reason


def check_identification_preconditions(
    method: AttributionMethod,
    donor_count: int = 0,
    observation_hours_pre: int = MIN_PRE_HOURS,
    observation_hours_post: int = MIN_POST_HOURS,
    in_guest_memory_available: bool = True,
    parallel_trends_p_value: float | None = None,
    allow_downgrades: bool = False,
) -> IdentificationCheckResult:
    """Evaluates whether an econometric verification request satisfies identification gates.

    Strictly returns INSUFFICIENT_EVIDENCE upon precondition failure,
    preventing ungrounded fallbacks or unverified claims.
    """
    # 1. Mandatory in-guest memory telemetry invariant (CORR-P05-05 / Fixture 23)
    if not in_guest_memory_available:
        return IdentificationCheckResult(
            is_admissible=False,
            status=VerificationStatus.INSUFFICIENT_EVIDENCE,
            evidence_grade=EvidenceGrade.G_05,
            error_code="MISSING_IN_GUEST_MEMORY_TELEMETRY",
            reason=(
                "Mandatory in-guest memory working set telemetry is unavailable. "
                "Capped at INSUFFICIENT_EVIDENCE to prevent dangerous rightsizing regressions."
            ),
        )

    # 2. Observation window sufficiency check (min 14 days = 336h pre, min 7 days = 168h post)
    if observation_hours_pre < MIN_PRE_HOURS or observation_hours_post < MIN_POST_HOURS:
        return IdentificationCheckResult(
            is_admissible=False,
            status=VerificationStatus.INSUFFICIENT_EVIDENCE,
            evidence_grade=EvidenceGrade.G_04,
            error_code="INSUFFICIENT_OBSERVATION_SPAN",
            reason=(
                f"Observation span too short: pre={observation_hours_pre}h (min {MIN_PRE_HOURS}h), "
                f"post={observation_hours_post}h (min {MIN_POST_HOURS}h)."
            ),
        )

    # 3. Method-specific identification checks
    if method == AttributionMethod.SYNTHETIC_CONTROL:
        if donor_count < 10:
            return IdentificationCheckResult(
                is_admissible=False,
                status=VerificationStatus.INSUFFICIENT_EVIDENCE,
                evidence_grade=EvidenceGrade.G_05,
                error_code="FAIL_DONOR_POOL_SIZE",
                reason=f"Donor pool J={donor_count} < 10 is inadequate for permutation inference.",
            )
        if donor_count < 19 and not allow_downgrades:
            return IdentificationCheckResult(
                is_admissible=False,
                status=VerificationStatus.INSUFFICIENT_EVIDENCE,
                evidence_grade=EvidenceGrade.G_05,
                error_code="FAIL_DONOR_POOL_SIZE",
                reason=(
                    f"Donor pool J={donor_count} < 19 cannot attain classical p <= 0.05 "
                    f"significance floor (minimum achievable p_min={1.0 / (donor_count + 1):.4f})."
                ),
            )

    elif (
        method in (AttributionMethod.DID_TWFE, AttributionMethod.CALLAWAY_SANTANNA_DID)
        and parallel_trends_p_value is not None
        and parallel_trends_p_value < 0.05
    ):
        # Parallel trends violated (Fixture 12 / SCN-P07-2-023)
        return IdentificationCheckResult(
            is_admissible=False,
            status=VerificationStatus.INSUFFICIENT_EVIDENCE,
            evidence_grade=EvidenceGrade.G_06,
            error_code="FAIL_PARALLEL_TRENDS",
            reason=(
                f"Parallel trends assumption violated: pre-trend F-test p-value "
                f"{parallel_trends_p_value:.4f} < 0.05."
            ),
        )

    return IdentificationCheckResult(
        is_admissible=True,
        status=VerificationStatus.VERIFIED,
        evidence_grade=EvidenceGrade.G_01,
    )
