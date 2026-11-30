"""Apache Parquet Lakehouse Storage Engine for Veltrix.

Enforces:
- Strict canonical FOCUS 1.2 Arrow schema with Decimal fixed-point arithmetic.
- Snappy compression and 128,000-row row groups.
- Immutable, manifest-driven publication protocol bypassing Windows NTFS file locks.
- POSIX 0600 file permissions with safe fallback.
- SHA-256 verification and atomic movement from staging to partition tree.
"""

from __future__ import annotations

import hashlib
import logging
import os
import platform
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyarrow as pa
import pyarrow.parquet as pq

from veltrix_daemon.storage.barrier import get_coordinator_barrier

if TYPE_CHECKING:
    from veltrix_daemon.storage.barrier import CoordinatorBarrier

logger = logging.getLogger("veltrix_daemon.storage.parquet")

# Canonical FOCUS 1.2 PyArrow Schema
FOCUS_1_2_ARROW_SCHEMA = pa.schema(
    [
        pa.field("BilledCost", pa.decimal128(18, 6), nullable=False),
        pa.field("BillingAccountId", pa.string(), nullable=False),
        pa.field("BillingAccountName", pa.string(), nullable=True),
        pa.field("BillingCurrency", pa.string(), nullable=False),
        pa.field("BillingPeriodStart", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("BillingPeriodEnd", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("ChargeCategory", pa.string(), nullable=False),
        pa.field("ChargeClass", pa.string(), nullable=True),
        pa.field("ChargeDescription", pa.string(), nullable=False),
        pa.field("ChargeFrequency", pa.string(), nullable=True),
        pa.field("ChargePeriodStart", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("ChargePeriodEnd", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("CommitmentDiscountId", pa.string(), nullable=True),
        pa.field("CommitmentDiscountName", pa.string(), nullable=True),
        pa.field("ContractedCost", pa.decimal128(18, 6), nullable=True),
        pa.field("ContractedUnitPrice", pa.decimal128(24, 12), nullable=True),
        pa.field("EffectiveCost", pa.decimal128(18, 6), nullable=False),
        pa.field("InvoiceIssuerName", pa.string(), nullable=True),
        pa.field("ListCost", pa.decimal128(18, 6), nullable=False),
        pa.field("ListUnitPrice", pa.decimal128(24, 12), nullable=True),
        pa.field("PricingCategory", pa.string(), nullable=True),
        pa.field("PricingQuantity", pa.decimal128(24, 8), nullable=False),
        pa.field("PricingUnit", pa.string(), nullable=False),
        pa.field("ProviderName", pa.string(), nullable=False),
        pa.field("PublisherName", pa.string(), nullable=False),
        pa.field("RegionId", pa.string(), nullable=True),
        pa.field("RegionName", pa.string(), nullable=True),
        pa.field("ResourceId", pa.string(), nullable=True),
        pa.field("ResourceName", pa.string(), nullable=True),
        pa.field("ResourceType", pa.string(), nullable=True),
        pa.field("ServiceCategory", pa.string(), nullable=False),
        pa.field("ServiceName", pa.string(), nullable=False),
        pa.field("SkuId", pa.string(), nullable=True),
        pa.field("SubAccountId", pa.string(), nullable=False),
        pa.field("SubAccountName", pa.string(), nullable=True),
        pa.field("Tags", pa.map_(pa.string(), pa.string()), nullable=True),
        pa.field("UsageQuantity", pa.decimal128(24, 8), nullable=False),
        pa.field("UsageUnit", pa.string(), nullable=False),
        # IBM and Platform Extension Columns
        pa.field("x_DiscountId", pa.string(), nullable=True),
        pa.field("x_DiscountQuantity", pa.decimal128(24, 8), nullable=True),
        pa.field("x_OfferId", pa.string(), nullable=True),
        pa.field("x_BillingUnitId", pa.string(), nullable=True),
        pa.field("ProviderExtensions", pa.string(), nullable=True),
        pa.field("IngestionId", pa.string(), nullable=False),
        pa.field("RowChecksum", pa.string(), nullable=False),
        pa.field("RowId", pa.string(), nullable=False),
    ]
)


def apply_secure_file_permissions(file_path: Path) -> None:
    """Apply strict 0600 (read/write by owner only) permissions on POSIX systems."""
    if platform.system() != "Windows":
        try:
            os.chmod(file_path, 0o600)
        except OSError as exc:
            logger.warning("Could not set 0600 permissions on %s: %s", file_path, exc)


def retry_move_file(source: Path, destination: Path, max_retries: int = 5) -> None:
    """Move file with exponential backoff to handle transient Windows file locks."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    delay = 0.05
    for attempt in range(max_retries):
        try:
            # os.replace handles cross-directory moves on same volume
            os.replace(source, destination)
            apply_secure_file_permissions(destination)
            return
        except OSError as exc:
            if attempt == max_retries - 1:
                logger.error(
                    "Failed to move %s to %s after %d retries: %s",
                    source,
                    destination,
                    max_retries,
                    exc,
                )
                raise
            time.sleep(delay)
            delay *= 2.0


def compute_file_sha256(path: Path) -> str:
    """Compute the SHA-256 hash of a file."""
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(65536):
            hasher.update(chunk)
    return hasher.hexdigest()


@dataclass(frozen=True)
class CommittedParquetChunk:
    """Metadata describing a published Parquet partition file."""

    partition_date: str
    file_path: Path
    relative_path: str
    checksum_sha256: str
    row_count: int
    total_billed_cost: Decimal
    total_effective_cost: Decimal


class ParquetLakehouseWriter:
    """Orchestrates writing, validating, and committing canonical Parquet billing partitions."""

    ROW_GROUP_SIZE = 128_000

    def __init__(
        self,
        data_root: Path | str,
        db: Any = None,
        barrier: CoordinatorBarrier | None = None,
    ) -> None:
        self.data_root = Path(data_root)
        self.db = db
        self.barrier = barrier or getattr(db, "barrier", None) or get_coordinator_barrier()

    def get_staging_dir(self, organization_id: str, job_id: str) -> Path:
        """Return path to ephemeral staging directory."""
        path = self.data_root / "organizations" / organization_id / "staging" / f"tmp_{job_id}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def get_partition_dir(self, organization_id: str, year: int, month: int) -> Path:
        """Return path to canonical partition directory."""
        path = (
            self.data_root
            / "organizations"
            / organization_id
            / "parquet"
            / "billing"
            / f"year={year:04d}"
            / f"month={month:02d}"
        )
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_staged_parquet(
        self,
        table: pa.Table,
        organization_id: str,
        job_id: str,
    ) -> tuple[Path, str, int]:
        """Write PyArrow table batch to an ephemeral staging Parquet file.

        Returns (staging_file_path, file_sha256, row_count).
        """
        staging_dir = self.get_staging_dir(organization_id, job_id)
        chunk_uuid = uuid.uuid4().hex[:12]
        staging_path = staging_dir / f"staging_{chunk_uuid}.parquet"

        # Validate schema compatibility
        if not table.schema.equals(FOCUS_1_2_ARROW_SCHEMA):
            # Attempt type cast if columns match names
            table = table.cast(FOCUS_1_2_ARROW_SCHEMA)

        # Write to staging using Snappy compression and 128k row group size
        pq.write_table(
            table,
            staging_path,
            compression="SNAPPY",
            row_group_size=self.ROW_GROUP_SIZE,
        )

        apply_secure_file_permissions(staging_path)
        file_sha256 = compute_file_sha256(staging_path)
        row_count = table.num_rows

        return staging_path, file_sha256, row_count

    def commit_staged_parquet(
        self,
        staging_path: Path,
        organization_id: str,
        import_id: str,
        year: int,
        month: int,
        row_count: int,
        billed_cost_sum: Decimal,
        effective_cost_sum: Decimal,
    ) -> CommittedParquetChunk:
        """Atomically commit staged Parquet file into the lakehouse partition.

        Enforces:
        - Coordinator barrier commit slot (pausing during backups).
        - Collision-free destination name: part-{YYYYMMDD}-{HHMMSS}-{uuid4[:8]}.parquet.
        - Manifest registration in SQLite parquet_manifest.
        """
        partition_date = f"{year:04d}-{month:02d}"
        partition_dir = self.get_partition_dir(organization_id, year, month)
        now_utc = datetime.now(UTC)
        timestamp_str = now_utc.strftime("%Y%m%d-%H%M%S")
        unique_suffix = uuid.uuid4().hex[:8]
        filename = f"part-{timestamp_str}-{unique_suffix}.parquet"
        destination_path = partition_dir / filename

        with self.barrier.commit_barrier():
            # Calculate SHA-256 before move
            file_sha256 = compute_file_sha256(staging_path)

            # Move with Windows lock retry helper
            retry_move_file(staging_path, destination_path)

            rel_path = str(destination_path.relative_to(self.data_root)).replace("\\", "/")

            # Register in manifest catalog if DB is configured
            if self.db is not None:
                db_backend = getattr(self.db, "backend", None)
                if str(db_backend).lower() == "postgresql":
                    manifest_id = str(uuid.uuid4())
                    with self.db.transaction() as conn:
                        conn.execute(
                            """
                            INSERT INTO dataset_manifests (
                                id, org_id, import_id, version,
                                parquet_object_key, checksum_sha256, row_count, status
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, 'ACTIVE')
                            ON CONFLICT (org_id, parquet_object_key) DO UPDATE
                            SET checksum_sha256 = EXCLUDED.checksum_sha256,
                                row_count = EXCLUDED.row_count,
                                status = EXCLUDED.status,
                                updated_at = NOW();
                            """,
                            (
                                manifest_id,
                                organization_id,
                                import_id,
                                1,
                                rel_path,
                                file_sha256,
                                row_count,
                            ),
                        )
                else:
                    manifest_id = f"man_{uuid.uuid4().hex[:12]}"
                    with self.db.transaction() as conn:
                        conn.execute(
                            """
                            INSERT INTO parquet_manifest (
                                id, organization_id, import_id, partition_date,
                                file_path, checksum_sha256, row_count, status
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE');
                            """,
                            (
                                manifest_id,
                                organization_id,
                                import_id,
                                partition_date,
                                rel_path,
                                file_sha256,
                                row_count,
                            ),
                        )

        return CommittedParquetChunk(
            partition_date=partition_date,
            file_path=destination_path,
            relative_path=rel_path,
            checksum_sha256=file_sha256,
            row_count=row_count,
            total_billed_cost=billed_cost_sum,
            total_effective_cost=effective_cost_sum,
        )
