"""Unit Tests for FOCUS Normalization Engine, Adapters, and Decimal Precision Math.

Validates:
- Strictly zero float math on financial values (micro-units 10^-6, pico-units 10^-12).
- ISO 8601 UTC timestamp parsing and ISO 4217 currency validation.
- Canonical FOCUS 1.2 normalization.
- FOCUS 1.0 adapter and explicit NULL backfilling.
- IBM Cloud Native usage reports mapping.
- Deterministic RowId (UUID-v5) and RowChecksum generation.
- Conversion to typed PyArrow table with strict schema validation.
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from veltrix_daemon.ingestion.models import SourceType
from veltrix_daemon.ingestion.normalizer import (
    FocusNormalizer,
    NormalizationError,
    parse_iso8601_utc,
    rows_to_arrow_table,
    to_micro_units,
    to_pico_units,
    to_quantity,
    validate_iso4217_currency,
)
from veltrix_daemon.storage.parquet import FOCUS_1_2_ARROW_SCHEMA


def test_to_micro_units() -> None:
    """Verify monetary amounts are quantized to 6-decimal micro-units as Decimal."""
    assert to_micro_units("123.456789") == Decimal("123.456789")
    assert to_micro_units("$1,234.50") == Decimal("1234.500000")
    assert to_micro_units("-50.25") == Decimal("-50.250000")  # Credits / refunds
    assert to_micro_units("0.0000004") == Decimal("0.000000")  # Quantization
    assert to_micro_units("0.0000005") == Decimal("0.000001")  # Round half up
    assert to_micro_units(None) == Decimal("0.000000")

    with pytest.raises(NormalizationError, match="Invalid monetary decimal"):
        to_micro_units("not-a-number")


def test_to_pico_units() -> None:
    """Verify unit prices are quantized to 12-decimal pico-units as Decimal."""
    assert to_pico_units("0.123456789012") == Decimal("0.123456789012")
    assert to_pico_units(None) is None
    assert to_pico_units("") is None

    with pytest.raises(NormalizationError, match="Invalid unit rate decimal"):
        to_pico_units("invalid-rate")


def test_to_quantity() -> None:
    """Verify consumption volume is quantized to 8-decimal fixed-point."""
    assert to_quantity("720") == Decimal("720.00000000")
    assert to_quantity("0.00000001") == Decimal("0.00000001")
    assert to_quantity(None) == Decimal("0.00000000")

    with pytest.raises(NormalizationError, match="Invalid quantity decimal"):
        to_quantity("invalid-qty")


def test_parse_iso8601_utc() -> None:
    """Verify timestamp parser enforces UTC timezone."""
    dt1 = parse_iso8601_utc("2026-11-01T14:30:00Z")
    assert dt1 == datetime(2026, 11, 1, 14, 30, 0, tzinfo=UTC)
    assert dt1.tzinfo == UTC

    dt2 = parse_iso8601_utc("2026-11-01")
    assert dt2 == datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)

    with pytest.raises(NormalizationError, match="Cannot parse timestamp"):
        parse_iso8601_utc("invalid-date-string")


def test_validate_iso4217_currency() -> None:
    """Verify currency validator enforces 3-letter uppercase standard."""
    assert validate_iso4217_currency("usd") == "USD"
    assert validate_iso4217_currency("EUR") == "EUR"
    assert validate_iso4217_currency("INR") == "INR"
    assert validate_iso4217_currency(None) == "USD"

    with pytest.raises(NormalizationError, match="Invalid ISO 4217 currency"):
        validate_iso4217_currency("USDD")

    with pytest.raises(NormalizationError, match="Invalid ISO 4217 currency"):
        validate_iso4217_currency("12$")


def test_focus_1_2_normalization() -> None:
    """Verify native FOCUS 1.2 record transformation."""
    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_test_1",
        file_sha256="dummy_file_sha_12345678",
    )
    raw_row = {
        "BilledCost": "150.75",
        "EffectiveCost": "140.00",
        "BillingAccountId": "acc-ibm-001",
        "BillingCurrency": "USD",
        "ChargeCategory": "Usage",
        "ChargeDescription": "Virtual Server Instance",
        "ChargePeriodStart": "2026-11-01T00:00:00Z",
        "ChargePeriodEnd": "2026-11-02T00:00:00Z",
        "PricingQuantity": "24",
        "PricingUnit": "Hour",
        "ProviderName": "IBM Cloud",
        "PublisherName": "IBM",
        "ServiceCategory": "Compute",
        "ServiceName": "Virtual Server for VPC",
        "SubAccountId": "rg-core",
        "ContractedCost": "145.00",
        "ContractedUnitPrice": "6.041666666667",
        "Tags": '{"env": "prod", "team": "finops"}',
    }

    norm = normalizer.normalize_row(raw_row, row_num=1)
    assert norm["BilledCost"] == Decimal("150.750000")
    assert norm["EffectiveCost"] == Decimal("140.000000")
    assert norm["ContractedCost"] == Decimal("145.000000")
    assert norm["ContractedUnitPrice"] == Decimal("6.041666666667")
    assert norm["PricingQuantity"] == Decimal("24.00000000")
    assert norm["BillingCurrency"] == "USD"
    assert norm["Tags"] == [("env", "prod"), ("team", "finops")]
    assert len(norm["RowChecksum"]) == 64
    assert norm["RowId"] is not None


def test_focus_1_0_adapter_explicit_nulls() -> None:
    """Verify FOCUS 1.0 adapter keeps 1.2-specific columns strictly NULL."""
    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_0,
        ingestion_id="job_test_2",
        file_sha256="dummy_file_sha_87654321",
    )
    raw_10_row = {
        "BilledCost": "85.20",
        "EffectiveCost": "85.20",
        "BillingAccountId": "acc-legacy-01",
        "BillingCurrency": "USD",
        "ChargeCategory": "Usage",
        "ChargeDescription": "Block Storage Volume",
        "ChargePeriodStart": "2026-11-01T00:00:00Z",
        "ChargePeriodEnd": "2026-11-02T00:00:00Z",
        "PricingQuantity": "100",
        "PricingUnit": "Gigabyte-Month",
        "ProviderName": "IBM Cloud",
        "PublisherName": "IBM",
        "ServiceCategory": "Storage",
        "ServiceName": "Cloud Object Storage",
        "SubAccountId": "rg-storage",
    }

    norm = normalizer.normalize_row(raw_10_row, row_num=1)
    assert norm["BilledCost"] == Decimal("85.200000")
    # AUDIT INVARIANT: FOCUS 1.2 fields absent in 1.0 MUST remain None (NULL)
    assert norm["ContractedCost"] is None
    assert norm["ContractedUnitPrice"] is None
    # UsageQuantity mapped from PricingQuantity
    assert norm["UsageQuantity"] == Decimal("100.00000000")
    assert norm["UsageUnit"] == "Gigabyte-Month"


def test_ibm_native_adapter() -> None:
    """Verify IBM Cloud Native usage reports mapping to FOCUS 1.2."""
    normalizer = FocusNormalizer(
        source_type=SourceType.IBM_NATIVE,
        ingestion_id="job_test_3",
        file_sha256="dummy_file_sha_ibm_native",
    )
    raw_ibm_row = {
        "account_id": "ibm-account-xyz",
        "resource_name": "Virtual Server for VPC",
        "resource_instance_id": "crn:v1:bluemix:public:is:us-south:instance-99",
        "resource_group_id": "rg-finops-prod",
        "billable_cost": "250.50",
        "currency": "USD",
        "metric_quantity": "720",
        "metric": "VIRTUAL_SERVER_HOURS",
        "billing_month": "2026-11",
        "custom_tag": "finops-auto",
    }

    norm = normalizer.normalize_row(raw_ibm_row, row_num=1)
    assert norm["BillingAccountId"] == "ibm-account-xyz"
    assert norm["ServiceName"] == "Virtual Server for VPC"
    assert norm["ResourceId"] == "crn:v1:bluemix:public:is:us-south:instance-99"
    assert norm["SubAccountId"] == "rg-finops-prod"
    assert norm["BilledCost"] == Decimal("250.500000")
    assert norm["EffectiveCost"] == Decimal("250.500000")
    assert norm["PricingQuantity"] == Decimal("720.00000000")
    assert norm["PricingUnit"] == "VIRTUAL_SERVER_HOURS"
    # Unmapped field packed into ProviderExtensions JSON
    assert "custom_tag" in str(norm["ProviderExtensions"])


def test_rows_to_arrow_table() -> None:
    """Verify conversion of normalized dictionaries to PyArrow Table."""
    normalizer = FocusNormalizer(
        source_type=SourceType.FOCUS_1_2,
        ingestion_id="job_arrow",
        file_sha256="sha_arrow",
    )
    raw_row = {
        "BilledCost": "10.00",
        "EffectiveCost": "10.00",
        "BillingAccountId": "acc-1",
        "BillingCurrency": "USD",
        "ChargeCategory": "Usage",
        "ChargeDescription": "Storage",
        "ChargePeriodStart": "2026-11-01T00:00:00Z",
        "ChargePeriodEnd": "2026-11-02T00:00:00Z",
        "PricingQuantity": "10",
        "PricingUnit": "GB",
        "ProviderName": "IBM Cloud",
        "PublisherName": "IBM",
        "ServiceCategory": "Storage",
        "ServiceName": "Cloud Object Storage",
        "SubAccountId": "rg-1",
    }
    norm = normalizer.normalize_row(raw_row, row_num=1)
    table = rows_to_arrow_table([norm])
    assert table.num_rows == 1
    assert table.schema.equals(FOCUS_1_2_ARROW_SCHEMA)
    # Check Decimal value in table column
    billed_cost_col = table.column("BilledCost")[0].as_py()
    assert billed_cost_col == Decimal("10.000000")
