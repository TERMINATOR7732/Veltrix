"""Domain Models, DTOs, and State Enums for Billing Ingestion.

Specifies:
- 17-state finite state machine lifecycle enum (VELTRIX-SPEC-08-STATEMACHINE).
- Supported source format types and cost basis models.
- DTOs for cloud accounts, ingestion jobs, quarantine rows, and cryptographic manifests.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ImportStatus(StrEnum):
    """The authoritative 17-state finite state machine lifecycle for billing ingestion."""

    RECEIVED = "RECEIVED"
    FILE_VALIDATION = "FILE_VALIDATION"
    FORMAT_DETECTION = "FORMAT_DETECTION"
    VERSION_DETECTION = "VERSION_DETECTION"
    SCHEMA_MAPPING = "SCHEMA_MAPPING"
    STRUCTURAL_VALIDATION = "STRUCTURAL_VALIDATION"
    SEMANTIC_VALIDATION = "SEMANTIC_VALIDATION"
    DUPLICATE_ANALYSIS = "DUPLICATE_ANALYSIS"
    NORMALIZATION = "NORMALIZATION"
    STAGING = "STAGING"
    PERSISTENCE = "PERSISTENCE"
    VERIFICATION = "VERIFICATION"
    EVIDENCE_GENERATION = "EVIDENCE_GENERATION"
    COMPLETED = "COMPLETED"
    COMPLETED_WITH_WARNINGS = "COMPLETED_WITH_WARNINGS"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class SourceType(StrEnum):
    """Identified billing source format and version."""

    FOCUS_1_2 = "FOCUS_1_2"
    FOCUS_1_0 = "FOCUS_1_0"
    IBM_NATIVE = "IBM_NATIVE"
    GENERIC_CSV = "GENERIC_CSV"


class CostBasis(StrEnum):
    """Explicit financial cost accounting basis."""

    BILLED = "BILLED"
    EFFECTIVE = "EFFECTIVE"


class CloudProvider(StrEnum):
    """Supported cloud infrastructure providers."""

    IBM_CLOUD = "IBM_CLOUD"


class CloudAccountStatus(StrEnum):
    """Connection status for cloud accounts."""

    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    ERROR = "ERROR"


# --- Database Entity Models ---


class CloudAccount(BaseModel):
    """Represents a connected cloud provider billing account."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    provider: CloudProvider = CloudProvider.IBM_CLOUD
    account_id: str
    name: str
    status: CloudAccountStatus = CloudAccountStatus.ACTIVE
    last_sync_at: str | None = None
    created_at: str
    updated_at: str


class BillingImport(BaseModel):
    """Represents a billing data ingestion run tracked by the 17-state FSM."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    cloud_account_id: str | None = None
    source_type: SourceType
    file_name: str
    file_sha256: str
    raw_object_key: str | None = None
    raw_byte_size: int = 0
    row_count: int = 0
    error_count: int = 0
    billing_period_start: str | None = None
    billing_period_end: str | None = None
    status: ImportStatus = ImportStatus.RECEIVED
    error_message: str | None = None
    created_at: str
    updated_at: str


class QuarantineRecord(BaseModel):
    """A single malformed source row routed to quarantine during validation."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    import_id: str
    organization_id: str
    row_number: int
    raw_data: str
    error_reason: str
    created_at: str


class BillingImportVersion(BaseModel):
    """Cryptographic evidence manifest of an accepted ingestion batch."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    import_id: str
    organization_id: str
    version_number: int = 1
    manifest_json: str
    created_at: str


# --- Request and Response DTOs ---


class CloudAccountCreateRequest(BaseModel):
    """Payload to register a new cloud billing account."""

    account_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=255)
    provider: CloudProvider = CloudProvider.IBM_CLOUD
    api_key: str | None = Field(
        default=None, description="Optional IBM IAM API Key (stored encrypted)"
    )


class CloudAccountResponse(BaseModel):
    """Public representation of a cloud account (credentials never returned)."""

    id: str
    organization_id: str
    provider: CloudProvider
    account_id: str
    name: str
    status: CloudAccountStatus
    last_sync_at: str | None
    created_at: str
    updated_at: str


class BillingImportResponse(BaseModel):
    """Public projection of an ingestion job."""

    id: str
    organization_id: str
    cloud_account_id: str | None
    source_type: SourceType
    file_name: str
    file_sha256: str
    raw_object_key: str | None = None
    raw_byte_size: int
    row_count: int
    error_count: int
    billing_period_start: str | None
    billing_period_end: str | None
    status: ImportStatus
    error_message: str | None
    created_at: str
    updated_at: str


class RawArtifactResponse(BaseModel):
    """Public projection of an immutable raw vault artifact and provenance."""

    import_id: str
    organization_id: str
    file_name: str
    file_sha256: str
    raw_object_key: str
    raw_byte_size: int
    status: ImportStatus
    created_at: str


class DatasetSummary(BaseModel):
    """Public projection of a published Lakehouse dataset partition."""

    id: str
    organization_id: str
    import_id: str
    version: int = 1
    partition_date: str
    file_path: str
    checksum_sha256: str
    row_count: int
    status: str = "ACTIVE"
    created_at: str


class ManifestFileEntry(BaseModel):
    """Entry describing a committed Parquet partition file."""

    partition: str
    relative_path: str
    checksum_sha256: str
    row_count: int
    billed_cost_sum: str
    effective_cost_sum: str


class ManifestEvidence(BaseModel):
    """Complete cryptographic provenance and verification manifest."""

    import_id: str
    organization_id: str
    source_file_name: str
    source_file_sha256: str
    raw_byte_size: int
    source_type: SourceType
    total_rows: int
    quarantined_rows: int
    billed_cost_total: str
    effective_cost_total: str
    currency: str
    created_at: str
    format_version: str = "FOCUS-1.2"
    raw_object_key: str | None = None
    files: list[ManifestFileEntry] = Field(default_factory=list)


# --- MS-04 Models: Billing Periods, Reconciliation & Stream Checkpoints ---


class PeriodStatus(StrEnum):
    """Lifecycle status of a calendar billing period."""

    OPEN = "OPEN"
    CLOSED = "CLOSED"


class BillingPeriod(BaseModel):
    """Represents a governed calendar billing month."""

    model_config = ConfigDict(from_attributes=True)

    organization_id: str
    period_key: str  # Format: YYYY-MM
    status: PeriodStatus = PeriodStatus.OPEN
    closed_at: str | None = None
    closed_by: str | None = None
    created_at: str
    updated_at: str


class ReconciliationCategory(StrEnum):
    """Classification of individual record reconciliation outcomes."""

    NEW_RECORD = "NEW_RECORD"
    REMOVED_RECORD = "REMOVED_RECORD"
    CHANGED_RECORD = "CHANGED_RECORD"
    UNCHANGED_RECORD = "UNCHANGED_RECORD"


class DeltaRecord(BaseModel):
    """Detailed financial variance for a single resource/charge fingerprint."""

    fingerprint: str
    resource_id: str | None = None
    category: ReconciliationCategory
    base_billed_cost: str
    restated_billed_cost: str
    delta_billed_cost: str
    base_effective_cost: str
    restated_effective_cost: str
    delta_effective_cost: str


class ReconciliationReport(BaseModel):
    """Delta reconciliation manifest comparing a base import with a restated import."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    base_import_id: str
    restated_import_id: str
    billing_period: str
    new_records_count: int = 0
    removed_records_count: int = 0
    changed_records_count: int = 0
    unchanged_records_count: int = 0
    total_base_cost: str
    total_restated_cost: str
    net_cost_delta: str
    is_conserved: bool = True
    report_json: str
    created_at: str


class IngestionCheckpoint(BaseModel):
    """State record for resilient stream pagination and recovery."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    organization_id: str
    import_id: str
    cursor: str | None = None
    page_index: int = 0
    records_processed: int = 0
    state_data: str | None = None
    created_at: str
    updated_at: str
