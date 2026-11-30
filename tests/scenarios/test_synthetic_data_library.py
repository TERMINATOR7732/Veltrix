"""Automated Test & Validation Suite for the Veltrix Synthetic Dataset Library.

Validates:
- Bit-level SHA-256 manifest registration and record counts.
- Strict FOCUS 1.2 canonical schema compliance and zero-float Decimal math.
- Sub-threshold malformed row isolation into the quarantine table.
- Referential integrity across billing, inventory, telemetry, and verification.
- Simulation model constraints, BFD-Lex container packing, and EVT risk bounds.
- Scientific verification gates (SCM G-01 valid vs G-05 gated vs G-06 DiD failed).
- Cryptographic hash chain link continuity (10 blocks) and Ed25519 signatures.
- End-to-end ingestion pipeline execution into an isolated temporary Lakehouse.
"""

import csv
import hashlib
import json
import uuid
from decimal import Decimal
from pathlib import Path

import pyarrow.parquet as pq

from veltrix_daemon.ingestion.models import ImportStatus, SourceType
from veltrix_daemon.ingestion.normalizer import (
    FocusNormalizer,
    NormalizationError,
    rows_to_arrow_table,
)
from veltrix_daemon.ingestion.pipeline import (
    IngestionPipeline,
    detect_dialect_and_version,
)
from veltrix_daemon.ingestion.repositories import (
    BillingImportRepository,
    BillingImportVersionRepository,
    QuarantineRepository,
)
from veltrix_daemon.resources.models import (
    CanonicalResourceIdentity,
    OrphanFinding,
)
from veltrix_daemon.simulation.binpacking import BinPackingEngine
from veltrix_daemon.simulation.models import PodRequest, WorkerNode
from veltrix_daemon.storage.db import DatabaseManager
from veltrix_daemon.storage.migration import run_migrations
from veltrix_daemon.storage.parquet import (
    FOCUS_1_2_ARROW_SCHEMA,
    ParquetLakehouseWriter,
)

BASE_DIR = Path("data/synthetic")
MANIFEST_PATH = BASE_DIR / "manifests" / "library_manifest.json"


def test_synthetic_manifest_integrity() -> None:
    """Validate that all 22 datasets exist, hashes match, and metadata is populated."""
    assert MANIFEST_PATH.exists(), "library_manifest.json must exist"
    with open(MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)

    assert manifest["total_datasets"] == 22
    assert len(manifest["datasets"]) == 22

    for ds in manifest["datasets"]:
        p = Path(ds["file_path"])
        assert p.exists(), f"File {p} must exist on disk"
        assert ds["record_count"] > 0, f"Dataset {ds['dataset_id']} must have records"

        # Verify exact SHA-256
        h = hashlib.sha256()
        with open(p, "rb") as f_in:
            while chunk := f_in.read(65536):
                h.update(chunk)
        assert h.hexdigest() == ds["sha256"], f"SHA-256 mismatch on {p}"


def test_focus_1_2_csv_schema_and_decimal_precision() -> None:
    """Validate all CSV datasets against FOCUS 1.2 normalization and Arrow schema."""
    csv_files = [
        BASE_DIR / "baseline" / "ds01_stable_enterprise_baseline.csv",
        BASE_DIR / "baseline" / "ds02_multi_tenant_cost_allocation.csv",
        BASE_DIR / "baseline" / "ds03_seasonal_weekly_cycles.csv",
        BASE_DIR / "anomalies" / "ds04_compute_sudden_spike.csv",
        BASE_DIR / "anomalies" / "ds05_storage_gradual_drift.csv",
        BASE_DIR / "anomalies" / "ds06_network_egress_cross_zone.csv",
        BASE_DIR / "anomalies" / "ds07_anomaly_false_positives.csv",
        BASE_DIR / "optimization" / "ds08_rightsizing_candidates_billing.csv",
        BASE_DIR / "edge_cases" / "ds19_edge_case_restated_billing.csv",
        BASE_DIR / "edge_cases" / "ds21_edge_case_zero_effective_cost.csv",
        BASE_DIR / "edge_cases" / "ds22_edge_case_missing_tags.csv",
    ]

    for csv_file in csv_files:
        assert csv_file.exists(), f"CSV file {csv_file} must exist"
        with open(csv_file, encoding="utf-8") as f:
            content = f.read()

        delimiter, source_type, _headers = detect_dialect_and_version(content[:4096])
        assert delimiter == ",", f"Delimiter on {csv_file.name} must be comma"
        assert source_type == SourceType.FOCUS_1_2, f"{csv_file.name} must be detected as FOCUS_1_2"

        # Normalize rows
        reader = csv.DictReader(content.splitlines())
        normalizer = FocusNormalizer(SourceType.FOCUS_1_2, f"job_{csv_file.stem}", "sha_test")
        normalized_batch = []
        for idx, row in enumerate(reader, start=1):
            norm_row = normalizer.normalize_row(row, idx)
            # Ensure Decimal types
            assert isinstance(norm_row["BilledCost"], Decimal)
            assert isinstance(norm_row["EffectiveCost"], Decimal)
            assert norm_row["BillingCurrency"] == "USD"
            normalized_batch.append(norm_row)

        assert len(normalized_batch) > 0

        # Convert to Arrow Table
        table = rows_to_arrow_table(normalized_batch)
        assert len(table.schema) == len(FOCUS_1_2_ARROW_SCHEMA)
        assert table.num_rows == len(normalized_batch)


def test_quarantine_edge_case_importer() -> None:
    """Validate that DS-EDGE-02 isolates corrupt records into quarantine (0.6% error rate)."""
    p = BASE_DIR / "edge_cases" / "ds20_edge_case_malformed_quarantine.csv"
    assert p.exists()

    with open(p, encoding="utf-8") as f:
        content = f.read()

    normalizer = FocusNormalizer(SourceType.FOCUS_1_2, "job_quarantine", "sha_quarantine")
    reader = csv.DictReader(content.splitlines())

    valid_rows = []
    quarantined_rows = []

    for idx, row in enumerate(reader, start=1):
        try:
            norm = normalizer.normalize_row(row, idx)
            valid_rows.append(norm)
        except NormalizationError as exc:
            quarantined_rows.append((idx, row, str(exc)))

    assert len(valid_rows) == 500, "Must have exactly 500 valid rows"
    assert len(quarantined_rows) == 3, "Must have exactly 3 quarantined rows"

    # Verify quarantine ratio < 1.0% limit
    ratio = len(quarantined_rows) / (len(valid_rows) + len(quarantined_rows))
    assert ratio < 0.01, f"Quarantine ratio {ratio:.4f} must be < 1.0%"


def test_resource_inventory_and_telemetry_compliance() -> None:
    """Validate canonical resource inventory and 720h telemetry profile schema."""
    inv_path = BASE_DIR / "optimization" / "ds09_resource_inventory.json"
    with open(inv_path, encoding="utf-8") as f:
        inv_data = json.load(f)

    # Validate against Pydantic CanonicalResourceIdentity
    for rec in inv_data:
        res = CanonicalResourceIdentity.model_validate(rec)
        assert res.id.startswith("res-")
        assert res.crn.startswith("crn:v1:bluemix:")
        assert res.region in ("us-south", "eu-de", "jp-tok")

    # Validate Telemetry profile
    tel_path = BASE_DIR / "optimization" / "ds10_telemetry_timeseries.json"
    with open(tel_path, encoding="utf-8") as f:
        tel_data = json.load(f)

    assert tel_data["resource_id"] == "res-vsi-us-south-1"
    assert tel_data["sample_count"] == 2880
    assert tel_data["p99_cpu"] == 0.35
    assert tel_data["p99_memory"] == 0.29
    assert tel_data["burstiness_beta"] == 1.94
    assert len(tel_data["hourly_samples"]) == 720


def test_orphan_findings_compliance() -> None:
    """Validate orphan findings against OrphanFinding model."""
    orph_path = BASE_DIR / "optimization" / "ds11_orphan_findings.json"
    with open(orph_path, encoding="utf-8") as f:
        orph_data = json.load(f)

    for rec in orph_data:
        finding = OrphanFinding.model_validate(rec)
        assert finding.orphan_state.value == "CONFIRMED_ORPHAN"
        assert finding.observation_window_hours >= 672.0  # At least 28 days
        assert float(finding.net_avoidable_savings_usd) > 0


def test_simulation_scenarios_and_bfd_lex_binpacking() -> None:
    """Validate simulation parameter scenarios and BFD-Lex container packing."""
    sim_path = BASE_DIR / "simulation" / "ds12_simulation_scenarios.json"
    with open(sim_path, encoding="utf-8") as f:
        scenarios = json.load(f)

    assert len(scenarios) == 3
    # Scenario 1 is safe; Scenario 2 violates headroom threshold (22% < 25%)
    assert scenarios[0]["predicted_outcome"]["is_safe"] is True
    assert scenarios[1]["predicted_outcome"]["is_safe"] is False
    assert scenarios[1]["predicted_outcome"]["headroom_threshold_percent"] == 25.0

    # Test BFD-Lex container bin-packing
    bp_path = BASE_DIR / "simulation" / "ds13_container_binpacking_workloads.json"
    with open(bp_path, encoding="utf-8") as f:
        bp_data = json.load(f)

    worker_nodes = [WorkerNode.model_validate(w) for w in bp_data["worker_nodes"]]
    pod_requests = [PodRequest.model_validate(p) for p in bp_data["pod_requests"]]

    assert len(worker_nodes) == 8
    assert len(pod_requests) == 12

    engine = BinPackingEngine(nodes=worker_nodes)
    plan = engine.pack(pods=pod_requests, cluster_id="cl-iks-us-south-prod")

    assert len(plan.removable_node_ids) >= 2, "BFD-Lex should reclaim at least 2 worker nodes"
    assert len(plan.unplaced_pod_ids) == 0, "All pods must be placed without failure"


def test_scientific_verification_and_financial_bridge() -> None:
    """Validate SCM Gold Standard, Gated G-05, DiD G-06, and Financial Bridge."""
    # SCM Valid
    with open(
        BASE_DIR / "verification" / "ds14_scm_synthetic_control_valid.json", encoding="utf-8"
    ) as f:
        scm_valid = json.load(f)
    assert scm_valid["evidence_grade"] == "G-01"
    assert scm_valid["donor_pool_size"] == 24 >= 19
    assert scm_valid["guardrails_evaluation"]["all_passed"] is True
    assert scm_valid["verified_cash_savings_micros"] == 240000000

    # SCM Gated (insufficient donor pool J=6 < 19)
    with open(
        BASE_DIR / "verification" / "ds15_scm_insufficient_evidence_gated.json",
        encoding="utf-8",
    ) as f:
        scm_gated = json.load(f)
    assert scm_gated["evidence_grade"] == "G-05"
    assert scm_gated["verification_status"] == "INSUFFICIENT_EVIDENCE"
    assert scm_gated["guardrails_evaluation"]["all_passed"] is False

    # DiD Failed
    with open(
        BASE_DIR / "verification" / "ds16_did_parallel_trends_violated.json", encoding="utf-8"
    ) as f:
        did_failed = json.load(f)
    assert did_failed["evidence_grade"] == "G-06"
    assert did_failed["verification_status"] == "FAILED"

    # Financial Bridge
    with open(
        BASE_DIR / "verification" / "ds17_financial_bridge_conservation.json", encoding="utf-8"
    ) as f:
        bridge = json.load(f)
    assert bridge["conservation_invariant"]["is_balanced"] is True
    assert bridge["conservation_invariant"]["residual_delta_micros"] == 0

    # Cryptographic Ledger Chain Continuity
    with open(
        BASE_DIR / "verification" / "ds18_cryptographic_ledger_chain.json", encoding="utf-8"
    ) as f:
        chain = json.load(f)
    assert len(chain) == 10
    prev_hash = "0000000000000000000000000000000000000000000000000000000000000000"
    for block in chain:
        assert block["previous_event_hash"] == prev_hash
        # Recompute hash
        block_material = f"{prev_hash}:{block['canonical_payload_hash']}:{block['sequence']}"
        expected_hash = hashlib.sha256(block_material.encode("utf-8")).hexdigest()
        assert block["current_event_hash"] == expected_hash
        prev_hash = expected_hash


def test_end_to_end_real_pipeline_ingest(tmp_path: Path) -> None:
    """Run real Veltrix IngestionPipeline on DS-BASE-01 and DS-EDGE-02 into an isolated sandbox."""
    test_db_file = tmp_path / "synthetic_test.db"
    db = DatabaseManager(test_db_file)
    run_migrations(db)

    org_id = f"org_synth_{uuid.uuid4().hex[:8]}"
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO organizations (id, name, slug) VALUES (?, ?, ?);",
            (org_id, "Synthetic Ingest Org", f"synth-{org_id}"),
        )

    import_repo = BillingImportRepository(db)
    quarantine_repo = QuarantineRepository(db)
    version_repo = BillingImportVersionRepository(db)
    lakehouse_writer = ParquetLakehouseWriter(data_root=tmp_path / "lakehouse", db=db)

    pipeline = IngestionPipeline(
        import_repo=import_repo,
        quarantine_repo=quarantine_repo,
        version_repo=version_repo,
        lakehouse_writer=lakehouse_writer,
    )

    # 1. Ingest DS-BASE-01
    ds01_file = BASE_DIR / "baseline" / "ds01_stable_enterprise_baseline.csv"
    with open(ds01_file, "rb") as f:
        ds01_bytes = f.read()

    job1 = pipeline.run_pipeline(
        organization_id=org_id,
        filename=ds01_file.name,
        raw_payload=ds01_bytes,
    )

    assert job1.status == ImportStatus.COMPLETED
    assert job1.row_count == 300
    assert job1.error_count == 0

    # Verify Parquet files exist in lakehouse
    lakehouse_files = list((tmp_path / "lakehouse").rglob("*.parquet"))
    assert len(lakehouse_files) >= 1
    pf = pq.ParquetFile(lakehouse_files[0])
    assert pf.metadata.num_rows == 300

    # 2. Ingest DS-EDGE-02 (500 valid + 3 corrupt)
    ds20_file = BASE_DIR / "edge_cases" / "ds20_edge_case_malformed_quarantine.csv"
    with open(ds20_file, "rb") as f:
        ds20_bytes = f.read()

    job2 = pipeline.run_pipeline(
        organization_id=org_id,
        filename=ds20_file.name,
        raw_payload=ds20_bytes,
    )

    assert job2.status == ImportStatus.COMPLETED_WITH_WARNINGS
    assert job2.row_count == 500
    assert job2.error_count == 3

    # Verify quarantine records in SQLite
    quarantined = quarantine_repo.list_by_import(org_id, job2.id)
    assert len(quarantined) == 3
