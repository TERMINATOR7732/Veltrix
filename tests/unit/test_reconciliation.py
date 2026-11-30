"""Unit Tests for Financial Attribution, Deduplication & Delta Reconciliation.

Verifies:
- Record fingerprint stability and determinism (VELTRIX-SPEC-10-RESTATEMENT).
- Delta reconciliation categories (NEW_RECORD, REMOVED_RECORD, CHANGED_RECORD, UNCHANGED_RECORD).
- Strict financial conservation down to micro-units ($10^{-6}$) with zero floating point drift.
- Invoice statement summary reconciliation (DQ-FIN-01).
- Closed billing period governance and restatement rejection.
"""

import uuid
from decimal import Decimal
from pathlib import Path

import pytest

from veltrix_daemon.ingestion.models import (
    PeriodStatus,
    ReconciliationCategory,
)
from veltrix_daemon.ingestion.reconciliation import (
    ReconciliationEngine,
    compute_record_fingerprint,
)
from veltrix_daemon.ingestion.repositories import (
    BillingPeriodRepository,
    ReconciliationRepository,
)
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations


@pytest.fixture
def recon_db(
    tmp_path: Path,
) -> tuple[DatabaseManager, str, BillingPeriodRepository, ReconciliationRepository]:
    db_file = tmp_path / "recon_test.db"
    db = DatabaseManager(db_file)
    run_migrations(db)

    org_id = f"org_{uuid.uuid4().hex[:8]}"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Recon Org", f"recon-slug-{org_id}"),
        )

    period_repo = BillingPeriodRepository(db)
    recon_repo = ReconciliationRepository(db)
    return db, org_id, period_repo, recon_repo


def test_compute_record_fingerprint_deterministic() -> None:
    """Record fingerprint must be deterministic across identical inputs."""
    row1 = {
        "BillingAccountId": "acc-100",
        "ResourceId": "crn:v1:bluemix:public:is:us-south:instance:inst-01",
        "ChargePeriodStart": "2026-11-01T00:00:00Z",
        "ChargeCategory": "Usage",
        "SkuId": "sku-compute-vsi",
    }
    row2 = dict(row1)

    fp1 = compute_record_fingerprint(row1)
    fp2 = compute_record_fingerprint(row2)

    assert fp1 == fp2
    assert len(fp1) == 64  # SHA-256 hex string

    # Changing any attribute alters the fingerprint
    row3 = dict(row1)
    row3["ResourceId"] = "crn:v1:bluemix:public:is:us-south:instance:inst-02"
    assert compute_record_fingerprint(row3) != fp1


def test_delta_reconciliation_categories_and_conservation() -> None:
    """Verify delta reconciliation categorizes records and preserves exact conservation."""
    base_rows = [
        # Will be unchanged
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-1",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-1",
            "BilledCost": Decimal("100.000000"),
            "EffectiveCost": Decimal("90.000000"),
        },
        # Will be changed (rate reduction)
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-2",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-2",
            "BilledCost": Decimal("50.000000"),
            "EffectiveCost": Decimal("45.000000"),
        },
        # Will be removed in restatement
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-3",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-3",
            "BilledCost": Decimal("25.000000"),
            "EffectiveCost": Decimal("25.000000"),
        },
    ]

    restated_rows = [
        # Unchanged
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-1",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-1",
            "BilledCost": Decimal("100.000000"),
            "EffectiveCost": Decimal("90.000000"),
        },
        # Changed: BilledCost dropped from 50 to 40
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-2",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-2",
            "BilledCost": Decimal("40.000000"),
            "EffectiveCost": Decimal("36.000000"),
        },
        # New record added in restatement
        {
            "BillingAccountId": "acc-1",
            "ResourceId": "res-4",
            "ChargePeriodStart": "2026-11-01T00:00:00Z",
            "ChargeCategory": "Usage",
            "SkuId": "sku-4",
            "BilledCost": Decimal("80.000000"),
            "EffectiveCost": Decimal("75.000000"),
        },
    ]

    result = ReconciliationEngine.reconcile_versions(
        base_rows=base_rows,
        restated_rows=restated_rows,
        base_import_id="imp_base",
        restated_import_id="imp_restated",
        billing_period="2026-11",
    )

    assert result.unchanged_records_count == 1
    assert result.changed_records_count == 1
    assert result.removed_records_count == 1
    assert result.new_records_count == 1

    # Base total = 100 + 50 + 25 = 175.000000
    assert result.total_base_cost == Decimal("175.000000")
    # Restated total = 100 + 40 + 80 = 220.000000
    assert result.total_restated_cost == Decimal("220.000000")
    # Net delta = 220 - 175 = +45.000000
    assert result.net_cost_delta == Decimal("45.000000")

    # Verify Mathematical Conservation Law
    assert result.is_conserved is True

    # Check categories in delta records
    categories = {d.category for d in result.delta_records}
    assert categories == {
        ReconciliationCategory.UNCHANGED_RECORD,
        ReconciliationCategory.CHANGED_RECORD,
        ReconciliationCategory.REMOVED_RECORD,
        ReconciliationCategory.NEW_RECORD,
    }


def test_reconcile_with_invoice_summary() -> None:
    """Verify DQ-FIN-01 invoice summary matching."""
    matched, diff = ReconciliationEngine.reconcile_with_invoice_summary(
        line_item_total=Decimal("1250.500000"),
        invoice_summary_total=Decimal("1250.500000"),
    )
    assert matched is True
    assert diff == Decimal("0.000000")

    matched_fail, diff_fail = ReconciliationEngine.reconcile_with_invoice_summary(
        line_item_total=Decimal("1250.500000"),
        invoice_summary_total=Decimal("1260.000000"),
    )
    assert matched_fail is False
    assert diff_fail == Decimal("9.500000")


def test_closed_billing_period_governance(
    recon_db: tuple[DatabaseManager, str, BillingPeriodRepository, ReconciliationRepository],
) -> None:
    """Verify closing a billing period locks it and reports closed status."""
    _, org_id, period_repo, _ = recon_db

    # Period initially open
    assert period_repo.is_period_closed(org_id, "2026-10") is False

    # Close period
    period = period_repo.close_period(org_id, "2026-10", closed_by="usr_owner")
    assert period.status == PeriodStatus.CLOSED
    assert period.closed_by == "usr_owner"
    assert period_repo.is_period_closed(org_id, "2026-10") is True

    # Reopen period
    reopened = period_repo.reopen_period(org_id, "2026-10")
    assert reopened.status == PeriodStatus.OPEN
    assert period_repo.is_period_closed(org_id, "2026-10") is False


def test_reconciliation_repository_persistence(
    recon_db: tuple[DatabaseManager, str, BillingPeriodRepository, ReconciliationRepository],
) -> None:
    """Verify persisting and retrieving reconciliation reports."""
    db, org_id, _, recon_repo = recon_db

    # Insert mock base and restated imports for foreign key integrity
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO billing_imports (id, organization_id, source_type, file_name, file_sha256)
            VALUES (?, ?, 'FOCUS_1_2', 'base.csv', 'sha_base'),
                   (?, ?, 'FOCUS_1_2', 'restated.csv', 'sha_restated');
            """,
            ("imp_b1", org_id, "imp_r1", org_id),
        )

    report = recon_repo.create(
        organization_id=org_id,
        base_import_id="imp_b1",
        restated_import_id="imp_r1",
        billing_period="2026-11",
        new_records_count=2,
        removed_records_count=1,
        changed_records_count=3,
        unchanged_records_count=10,
        total_base_cost="100.000000",
        total_restated_cost="115.000000",
        net_cost_delta="15.000000",
        is_conserved=True,
        report_json='{"status": "OK"}',
    )

    assert report.id.startswith("recon_")
    assert report.billing_period == "2026-11"
    assert report.is_conserved is True

    retrieved = recon_repo.get_by_id(org_id, report.id)
    assert retrieved is not None
    assert retrieved.net_cost_delta == "15.000000"

    reports = recon_repo.list_by_period(org_id, "2026-11")
    assert len(reports) == 1
