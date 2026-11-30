"""Unit test for MS-11 Migration 008 provenance backfill and segregation."""

import sqlite3
from pathlib import Path


def test_migration_008_backfill_and_provenance(tmp_path: Path) -> None:
    """Verifies migration 008 distinguishes synthetic records from production records.

    Ensures pre-existing synthetic fixtures are not falsely labeled as production,
    and genuine production records retain is_synthetic = 0.
    """
    db_path = tmp_path / "provenance_test.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # 1. Apply migrations 001 through 007
    migrations_dir = Path("packages/daemon/src/veltrix_daemon/storage/migrations")
    for i in range(1, 8):
        mig_file = next(migrations_dir.glob(f"{i:03d}_*.sql"))
        sql = mig_file.read_text(encoding="utf-8")
        conn.executescript(sql)

    # 2. Insert test organization
    conn.execute(
        """
        INSERT INTO organizations (id, name, slug, default_currency, created_at)
        VALUES ('org-test-1', 'Test Org', 'test-org', 'USD', '2026-11-10 12:00:00')
        """
    )

    crn_synth = "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:res-vsi-db-01"
    crn_prod = "crn:v1:bluemix:public:is:us-east:a/enterprise999::instance:vsi-app-prod-primary"

    # 3. Insert pre-existing synthetic benchmark verification
    conn.execute(
        """
        INSERT INTO savings_baselines
        (id, organization_id, target_resource_crn, workload_class, baseline_status)
        VALUES ('base-synth', 'org-test-1', ?, 'STANDARD_PRODUCTION', 'FROZEN')
        """,
        (crn_synth,),
    )
    conn.execute(
        """
        INSERT INTO baseline_versions (
            id, baseline_id, organization_id, version_number, window_start_utc,
            window_end_utc, total_observation_hours, mean_hourly_cost_micros,
            peak_hourly_cost_micros, version_hash_sha256
        ) VALUES ('ver-synth', 'base-synth', 'org-test-1', 1, '2026-10-01', '2026-10-15',
                  336, 200000, 200000, 'hash1')
        """
    )
    conn.execute(
        """
        INSERT INTO optimization_implementation_events (
            id, organization_id, target_resource_crn, detected_at_utc,
            pre_change_config_hash, post_change_config_hash
        ) VALUES ('impl-synth', 'org-test-1', ?, '2026-10-15', 'h1', 'h2')
        """,
        (crn_synth,),
    )
    conn.execute(
        """
        INSERT INTO savings_verifications (
            id, organization_id, implementation_event_id, baseline_version_id,
            verification_status, evidence_grade, savings_classification,
            primary_attribution_method, observation_period_start, observation_period_end,
            observation_hours, counterfactual_spend_micros, observed_spend_micros,
            gross_efficiency_savings_micros, verified_cash_savings_micros, manifest_sha256
        ) VALUES (
            'verif-synth-pre', 'org-test-1', 'impl-synth', 'ver-synth', 'VERIFIED',
            'G-01', 'VERIFIED', 'SYNTHETIC_CONTROL', '2026-10-15', '2026-10-22',
            336, 16000000, 8000000, 8000000, 8000000, 'sha1'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO savings_ledger_events (
            ledger_sequence, organization_id, event_id, event_type,
            related_verification_id, occurred_at_utc, canonical_payload_json,
            canonical_payload_hash, previous_event_hash, current_event_hash
        ) VALUES (
            1, 'org-test-1', 'evt-synth-1', 'SAVINGS_VERIFIED', 'verif-synth-pre',
            '2026-10-22', '{"dummy": 1}', 'hash_pay', 'genesis', 'cur_hash'
        )
        """
    )

    # 4. Insert pre-existing REAL PRODUCTION verification
    conn.execute(
        """
        INSERT INTO savings_baselines
        (id, organization_id, target_resource_crn, workload_class, baseline_status)
        VALUES ('base-prod', 'org-test-1', ?, 'STANDARD_PRODUCTION', 'FROZEN')
        """,
        (crn_prod,),
    )
    conn.execute(
        """
        INSERT INTO baseline_versions (
            id, baseline_id, organization_id, version_number, window_start_utc,
            window_end_utc, total_observation_hours, mean_hourly_cost_micros,
            peak_hourly_cost_micros, version_hash_sha256
        ) VALUES ('ver-prod', 'base-prod', 'org-test-1', 1, '2026-10-01', '2026-10-15',
                  336, 500000, 500000, 'hashprod')
        """
    )
    conn.execute(
        """
        INSERT INTO optimization_implementation_events (
            id, organization_id, target_resource_crn, detected_at_utc,
            pre_change_config_hash, post_change_config_hash
        ) VALUES ('impl-prod', 'org-test-1', ?, '2026-10-15', 'h1', 'h2')
        """,
        (crn_prod,),
    )
    conn.execute(
        """
        INSERT INTO savings_verifications (
            id, organization_id, implementation_event_id, baseline_version_id,
            verification_status, evidence_grade, savings_classification,
            primary_attribution_method, observation_period_start, observation_period_end,
            observation_hours, counterfactual_spend_micros, observed_spend_micros,
            gross_efficiency_savings_micros, verified_cash_savings_micros, manifest_sha256
        ) VALUES (
            'verif-prod-real', 'org-test-1', 'impl-prod', 'ver-prod', 'VERIFIED',
            'G-01', 'VERIFIED', 'SYNTHETIC_CONTROL', '2026-10-15', '2026-10-22',
            336, 40000000, 20000000, 20000000, 20000000, 'shaprod'
        )
        """
    )
    conn.execute(
        """
        INSERT INTO savings_ledger_events (
            ledger_sequence, organization_id, event_id, event_type,
            related_verification_id, occurred_at_utc, canonical_payload_json,
            canonical_payload_hash, previous_event_hash, current_event_hash
        ) VALUES (
            2, 'org-test-1', 'evt-prod-2', 'SAVINGS_VERIFIED', 'verif-prod-real',
            '2026-10-22', '{"dummy": 2}', 'hash_pay2', 'cur_hash', 'cur_hash2'
        )
        """
    )
    conn.commit()

    # 5. Apply migration 008
    mig008_file = migrations_dir / "008_ms11_synthetic_provenance.sql"
    conn.executescript(mig008_file.read_text(encoding="utf-8"))

    # 6. Verify provenance
    verif_synth = conn.execute(
        "SELECT is_synthetic FROM savings_verifications WHERE id = 'verif-synth-pre'"
    ).fetchone()
    verif_prod = conn.execute(
        "SELECT is_synthetic FROM savings_verifications WHERE id = 'verif-prod-real'"
    ).fetchone()
    ledger_synth = conn.execute(
        "SELECT is_synthetic FROM savings_ledger_events WHERE event_id = 'evt-synth-1'"
    ).fetchone()
    ledger_prod = conn.execute(
        "SELECT is_synthetic FROM savings_ledger_events WHERE event_id = 'evt-prod-2'"
    ).fetchone()

    # Synthetic fixtures must be identified
    assert verif_synth["is_synthetic"] == 1
    assert ledger_synth["is_synthetic"] == 1

    # Real production records must remain 0
    assert verif_prod["is_synthetic"] == 0
    assert ledger_prod["is_synthetic"] == 0
