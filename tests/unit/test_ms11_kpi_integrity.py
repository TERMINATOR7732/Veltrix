"""Unit test for MS-11 KPI integrity and verified savings aggregation.

Verifies:
- Production vs synthetic segregation.
- Gated (all_guardrails_passed = 0) and non-VERIFIED statuses excluded.
- Cross-tenant organization boundaries strictly enforced.
- Ledger events cannot duplicate/inflate totals.
"""

from pathlib import Path

from veltrix_daemon.analytics.connection import DuckDBConnectionManager
from veltrix_daemon.analytics.service import AnalyticsService
from veltrix_daemon.security.models import Permission, Role, TenantContext
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


def test_kpi_verified_savings_aggregation_integrity(tmp_path: Path) -> None:
    """Rigorous test of AnalyticsService.get_financial_kpis verified savings."""
    db_path = tmp_path / "kpi_integrity.db"
    db = DatabaseManager(db_path)
    run_migrations(db)

    org_primary = "018d45f3-1111-7000-8000-111122223333"
    org_secondary = "018d45f3-2222-7000-8000-444455556666"

    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO organizations (id, name, slug, default_currency, created_at)
            VALUES (?, 'Org 1', 'org-1', 'USD', '2026-11-10 12:00:00'),
                   (?, 'Org 2', 'org-2', 'USD', '2026-11-10 12:00:00')
            """,
            (org_primary, org_secondary),
        )

        cols = (
            "id, organization_id, verification_status, evidence_grade, "
            "savings_classification, primary_attribution_method, "
            "observation_period_start, observation_period_end, "
            "observation_hours, counterfactual_spend_micros, "
            "observed_spend_micros, gross_efficiency_savings_micros, "
            "verified_cash_savings_micros, cost_avoidance_micros, "
            "all_guardrails_passed, is_synthetic, manifest_sha256"
        )

        # 1. Eligible production verification for Org 1 ($100 cash, $20 avoidance)
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-prod-1', ?, 'VERIFIED', 'G-01', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336,
                200000000, 100000000, 100000000, 100000000, 20000000,
                1, 0, 'sha_v1'
            )
            """,
            (org_primary,),
        )

        # 2. Eligible production verification for Org 1 ($50 cash, $10 avoidance)
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-prod-2', ?, 'VERIFIED', 'G-02', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336,
                150000000, 100000000, 50000000, 50000000, 10000000,
                1, 0, 'sha_v2'
            )
            """,
            (org_primary,),
        )

        # 3. GATED record (all_guardrails_passed = 0): MUST NOT COUNT in verified cash
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-gated', ?, 'VERIFIED', 'G-04', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336,
                100000000, 50000000, 50000000, 50000000, 5000000,
                0, 0, 'sha_gated'
            )
            """,
            (org_primary,),
        )

        # 4. INSUFFICIENT_EVIDENCE record: MUST NOT COUNT
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-insufficient', ?, 'INSUFFICIENT_EVIDENCE', 'G-05', 'ESTIMATED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336,
                100000000, 50000000, 50000000, 50000000, 5000000,
                1, 0, 'sha_inconcl'
            )
            """,
            (org_primary,),
        )

        # 5. SYNTHETIC record ($500 cash, $100 avoidance): MUST BE EXCLUDED from production
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-synth', ?, 'VERIFIED', 'G-01', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336,
                1000000000, 500000000, 500000000, 500000000, 100000000,
                1, 1, 'sha_synth'
            )
            """,
            (org_primary,),
        )

        # 6. Record belonging to SECONDARY ORG ($800 cash): MUST NOT COUNT for Org 1
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-org2', ?, 'VERIFIED', 'G-01', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336,
                1600000000, 800000000, 800000000, 800000000, 100000000,
                1, 0, 'sha_org2'
            )
            """,
            (org_secondary,),
        )

        # 7. Add multiple ledger events for v-prod-1 (confirm ledger replay does not duplicate)
        for seq in range(1, 5):
            conn.execute(
                """
                INSERT INTO savings_ledger_events (
                    ledger_sequence, organization_id, event_id, event_type,
                    related_verification_id, occurred_at_utc, canonical_payload_json,
                    canonical_payload_hash, previous_event_hash, current_event_hash, is_synthetic
                ) VALUES (
                    ?, ?, ?, 'SAVINGS_VERIFIED',
                    'v-prod-1', '2026-10-22', '{"dummy": 1}',
                    'h1', 'h0', 'h2', 0
                )
                """,
                (seq, org_primary, f"evt-dup-{seq}"),
            )
        conn.commit()

    duckdb_mgr = DuckDBConnectionManager(tmp_path / "kpi_analytics.duckdb")
    service = AnalyticsService(connection_manager=duckdb_mgr, db_manager=db)

    ctx_primary = TenantContext(
        organization_id=org_primary,
        user_id="usr-1",
        role=Role.ORG_ADMIN,
        permissions={Permission.COSTS_READ},
        storage_dir=tmp_path,
    )
    ctx_secondary = TenantContext(
        organization_id=org_secondary,
        user_id="usr-2",
        role=Role.ORG_ADMIN,
        permissions={Permission.COSTS_READ},
        storage_dir=tmp_path,
    )
    ctx_empty = TenantContext(
        organization_id="018d45f3-9999-7000-8000-000000000000",
        user_id="usr-3",
        role=Role.ORG_ADMIN,
        permissions={Permission.COSTS_READ},
        storage_dir=tmp_path,
    )

    # Expected calculation:
    # Production verified cash = v-prod-1 (100_000_000) + v-prod-2 (50_000_000) = $150.00
    # Production avoidance = v-prod-1 (20_000_000) + v-prod-2 (10_000_000) = $30.00
    # Synthetic verified cash = v-synth (500_000_000) ($500.00)
    # Synthetic avoidance = v-synth (100_000_000) ($100.00)
    kpis = service.get_financial_kpis(org_primary, context=ctx_primary)

    assert kpis.verified_cash_savings_micros == 150_000_000
    assert kpis.cost_avoidance_micros == 30_000_000
    assert kpis.synthetic_verified_cash_savings_micros == 500_000_000
    assert kpis.synthetic_cost_avoidance_micros == 100_000_000

    # Test Secondary Org: strictly isolated
    kpis_org2 = service.get_financial_kpis(org_secondary, context=ctx_secondary)
    assert kpis_org2.verified_cash_savings_micros == 800_000_000
    assert kpis_org2.synthetic_verified_cash_savings_micros == 0

    # Test Empty Org: returns 0 without crashing
    kpis_empty = service.get_financial_kpis(
        "018d45f3-9999-7000-8000-000000000000", context=ctx_empty
    )
    assert kpis_empty.verified_cash_savings_micros == 0
    assert kpis_empty.cost_avoidance_micros == 0
    assert kpis_empty.synthetic_verified_cash_savings_micros == 0


def test_kpi_excludes_non_usd_and_checkpoint_isolates_synthetic(tmp_path: Path) -> None:
    """Verify native-currency USD boundary on KPIs and synthetic/gated exclusion in checkpoints."""
    from veltrix_daemon.verifier.models import (
        AttributionMethod,
        CostBasis,
        SavingsVerificationRequest,
        VerificationStatus,
    )
    from veltrix_daemon.verifier.service import SavingsVerificationService

    db_path = tmp_path / "currency_chk.db"
    db = DatabaseManager(db_path)
    run_migrations(db)

    org_id = "018d45f3-3333-7000-8000-111122223333"
    with db.connection() as conn:
        conn.execute(
            """
            INSERT INTO organizations (id, name, slug, default_currency, created_at)
            VALUES (?, 'Org 3', 'org-3', 'USD', '2026-11-10 12:00:00')
            """,
            (org_id,),
        )
        cols = (
            "id, organization_id, verification_status, evidence_grade, "
            "savings_classification, primary_attribution_method, "
            "observation_period_start, observation_period_end, "
            "observation_hours, currency, counterfactual_spend_micros, "
            "observed_spend_micros, gross_efficiency_savings_micros, "
            "verified_cash_savings_micros, cost_avoidance_micros, "
            "all_guardrails_passed, is_synthetic, manifest_sha256"
        )
        # Production USD verified ($75)
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-usd', ?, 'VERIFIED', 'G-01', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336, 'USD',
                150000000, 75000000, 75000000, 75000000, 10000000,
                1, 0, 'sha_usd'
            )
            """,
            (org_id,),
        )
        # Non-USD verified EUR (must NOT be silently summed as USD)
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-eur', ?, 'VERIFIED', 'G-01', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336, 'EUR',
                200000000, 100000000, 100000000, 100000000, 0,
                1, 0, 'sha_eur'
            )
            """,
            (org_id,),
        )
        # Synthetic USD verified ($500)
        conn.execute(
            f"""
            INSERT INTO savings_verifications ({cols}) VALUES (
                'v-synth-usd', ?, 'VERIFIED', 'G-01', 'VERIFIED',
                'SYNTHETIC_CONTROL', '2026-10-01', '2026-10-15', 336, 'USD',
                1000000000, 500000000, 500000000, 500000000, 50000000,
                1, 1, 'sha_synth_usd'
            )
            """,
            (org_id,),
        )
        conn.execute(
            """
            INSERT INTO savings_ledger_events (
                ledger_sequence, organization_id, event_id, event_type,
                related_verification_id, occurred_at_utc, canonical_payload_json,
                canonical_payload_hash, previous_event_hash, current_event_hash, is_synthetic
            ) VALUES (
                1, ?, 'evt-1', 'SAVINGS_VERIFIED',
                'v-usd', '2026-10-22', '{"v": 1}',
                'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
                '0000000000000000000000000000000000000000000000000000000000000000',
                'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 0
            )
            """,
            (org_id,),
        )
        conn.commit()

    duckdb_mgr = DuckDBConnectionManager(tmp_path / "kpi_currency.duckdb")
    analytics = AnalyticsService(connection_manager=duckdb_mgr, db_manager=db)
    verifier = SavingsVerificationService(db_manager=db)
    ctx = TenantContext(
        organization_id=org_id,
        user_id="usr-1",
        role=Role.ORG_ADMIN,
        permissions={Permission.COSTS_READ, Permission.SAVINGS_CERTIFY, Permission.AUDIT_EXPORT},
        storage_dir=tmp_path,
    )

    kpis = analytics.get_financial_kpis(org_id, context=ctx)
    assert kpis.verified_cash_savings_micros == 75_000_000
    assert kpis.synthetic_verified_cash_savings_micros == 500_000_000

    # Checkpoint totals exclude synthetic and unverified records
    chk = verifier.create_ledger_checkpoint(ctx, org_id)
    assert chk.cumulative_verified_cash_micros == 75_000_000
    assert chk.cumulative_cost_avoidance_micros == 10_000_000

    # Gated synthetic request preserves is_synthetic=True on early return
    gated_req = SavingsVerificationRequest(
        target_resource_crn="crn:v1:bluemix:public:is:us-south:a/org::instance:synth-gated",
        method=AttributionMethod.SYNTHETIC_CONTROL,
        observation_period_start="2026-10-01T00:00:00Z",
        observation_period_end="2026-10-15T00:00:00Z",
        observation_hours=336,
        cost_basis=CostBasis.EFFECTIVE_COST,
        currency="USD",
        treated_pre_series=[100.0] * 10,
        treated_post_series=[50.0] * 10,
        donor_crns=["d1"],
        donor_pre_series=[[100.0] for _ in range(10)],
        donor_post_series=[[100.0] for _ in range(10)],
        in_guest_memory_available=False,
        is_synthetic=True,
    )
    gated_res = verifier.verify_savings(ctx, org_id, gated_req)
    assert gated_res.verification_status == VerificationStatus.INSUFFICIENT_EVIDENCE
    assert gated_res.is_synthetic is True
