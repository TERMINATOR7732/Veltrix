"""FOCUS 1.2 Canonical Normalization Engine, Adapters, and Decimal Precision Math.

Enforces:
- Strictly zero floating-point arithmetic on financial amounts.
- Quantization to micro-units ($10^{-6}$) and pico-units ($10^{-12}$).
- ISO 8601 UTC timestamp validation and ISO 4217 currency checks.
- Adapters for FOCUS 1.2, FOCUS 1.0 (with explicit null backfilling), and IBM Native usage.
- Deterministic Row ID (UUID-v5) and cryptographic RowChecksum generation.
- Conversion to typed PyArrow Tables strictly adhering to FOCUS_1_2_ARROW_SCHEMA.
"""

import calendar
import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

import pyarrow as pa

from veltrix_daemon.ingestion.models import SourceType
from veltrix_daemon.storage.parquet import FOCUS_1_2_ARROW_SCHEMA

logger = logging.getLogger("veltrix_daemon.ingestion.normalizer")

# Decimal Quantization Exponents
MICRO_UNIT_QUANT = Decimal("0.000001")  # 6 decimal places ($10^-6)
PICO_UNIT_QUANT = Decimal("0.000000000001")  # 12 decimal places ($10^-12)
QUANTITY_QUANT = Decimal("0.00000001")  # 8 decimal places ($10^-8)

NAMESPACE_VELTRIX = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")  # RFC 4122 DNS namespace


class NormalizationError(Exception):
    """Raised when row normalization fails validation."""


def to_micro_units(val: Any) -> Decimal:
    """Parse and quantize monetary amount to 6-decimal micro-units (Decimal)."""
    if val is None or val == "":
        return Decimal("0.000000")
    try:
        clean_str = str(val).strip().replace("$", "").replace(",", "")
        d = Decimal(clean_str)
        return d.quantize(MICRO_UNIT_QUANT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise NormalizationError(f"Invalid monetary decimal '{val}': {exc}") from exc


def to_pico_units(val: Any) -> Decimal | None:
    """Parse and quantize unit rate to 12-decimal pico-units (Decimal)."""
    if val is None or val == "":
        return None
    try:
        clean_str = str(val).strip().replace("$", "").replace(",", "")
        d = Decimal(clean_str)
        return d.quantize(PICO_UNIT_QUANT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise NormalizationError(f"Invalid unit rate decimal '{val}': {exc}") from exc


def to_quantity(val: Any) -> Decimal:
    """Parse and quantize consumption volume to 8-decimal fixed-point (Decimal)."""
    if val is None or val == "":
        return Decimal("0.00000000")
    try:
        clean_str = str(val).strip().replace(",", "")
        d = Decimal(clean_str)
        return d.quantize(QUANTITY_QUANT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise NormalizationError(f"Invalid quantity decimal '{val}': {exc}") from exc


def parse_iso8601_utc(val: Any, default_month: str | None = None) -> datetime:
    """Parse ISO 8601 timestamp and enforce UTC timezone."""
    if not val:
        if default_month:
            # Format YYYY-MM
            parts = default_month.split("-")
            return datetime(int(parts[0]), int(parts[1]), 1, 0, 0, 0, tzinfo=UTC)
        raise NormalizationError("Missing mandatory ISO 8601 timestamp")

    val_str = str(val).strip()
    try:
        # Replace trailing 'Z' with +00:00 for fromisoformat compatibility in Python 3.10+
        if val_str.endswith("Z"):
            val_str = val_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(val_str)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except Exception as exc:
        # Fallback parsing for simple formats: YYYY-MM-DD or YYYY-MM
        try:
            if len(val_str) == 7 and "-" in val_str:
                parts = val_str.split("-")
                return datetime(int(parts[0]), int(parts[1]), 1, 0, 0, 0, tzinfo=UTC)
            if len(val_str) == 10 and "-" in val_str:
                parts = val_str.split("-")
                return datetime(int(parts[0]), int(parts[1]), int(parts[2]), 0, 0, 0, tzinfo=UTC)
        except Exception:
            pass
        raise NormalizationError(f"Cannot parse timestamp '{val}': {exc}") from exc


def validate_iso4217_currency(currency: str | None) -> str:
    """Validate currency string as 3-letter uppercase ISO 4217 code."""
    if not currency:
        return "USD"
    clean = currency.strip().upper()
    if len(clean) != 3 or not clean.isalpha():
        raise NormalizationError(f"Invalid ISO 4217 currency code: '{currency}'")
    return clean


def compute_row_checksum(row_dict: dict[str, Any]) -> str:
    """Compute deterministic cryptographic SHA-256 checksum of canonical row values."""
    keys = sorted(k for k in row_dict if k not in ("RowChecksum", "RowId"))
    serialized = "|".join(f"{k}:{row_dict[k]!s}" for k in keys)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


class FocusNormalizer:
    """Transforms heterogeneous raw source rows into canonical FOCUS 1.2 records."""

    def __init__(self, source_type: SourceType, ingestion_id: str, file_sha256: str) -> None:
        self.source_type = source_type
        self.ingestion_id = ingestion_id
        self.file_sha256 = file_sha256

    def normalize_row(self, raw_row: dict[str, Any], row_num: int) -> dict[str, Any]:
        """Normalize a single raw record based on source type."""
        if self.source_type == SourceType.FOCUS_1_2:
            return self._normalize_focus_1_2(raw_row, row_num)
        elif self.source_type == SourceType.FOCUS_1_0:
            return self._normalize_focus_1_0(raw_row, row_num)
        elif self.source_type == SourceType.IBM_NATIVE:
            return self._normalize_ibm_native(raw_row, row_num)
        elif self.source_type == SourceType.GENERIC_CSV:
            return self._normalize_generic_csv(raw_row, row_num)
        else:
            raise NormalizationError(f"Unsupported source type: {self.source_type}")

    def _normalize_focus_1_2(self, row: dict[str, Any], row_num: int) -> dict[str, Any]:
        """Direct normalization for native FOCUS 1.2 rows."""
        # Case-insensitive column lookup
        lrow = {k.lower().strip(): v for k, v in row.items()}

        def get(k: str, default: Any = None) -> Any:
            return lrow.get(k.lower(), default)

        # Mandatory fields
        billed_cost = to_micro_units(get("billedcost"))
        effective_cost = to_micro_units(get("effectivecost", get("billedcost")))
        list_cost = to_micro_units(get("listcost", get("billedcost")))
        currency = validate_iso4217_currency(get("billingcurrency", "USD"))

        charge_start = parse_iso8601_utc(get("chargeperiodstart"))
        charge_end = parse_iso8601_utc(get("chargeperiodend"))
        bill_start = parse_iso8601_utc(get("billingperiodstart", get("chargeperiodstart")))
        bill_end = parse_iso8601_utc(get("billingperiodend", get("chargeperiodend")))

        billing_account_id = str(get("billingaccountid", "default_account")).strip()
        sub_account_id = str(get("subaccountid", billing_account_id)).strip()
        service_category = str(get("servicecategory", "Compute")).strip()
        service_name = str(get("servicename", "Unknown Service")).strip()
        charge_category = str(get("chargecategory", "Usage")).strip()
        charge_desc = str(get("chargedescription", service_name)).strip()

        pricing_qty = to_quantity(get("pricingquantity", "1.0"))
        pricing_unit = str(get("pricingunit", "Hour")).strip()
        usage_qty = to_quantity(get("usagequantity", pricing_qty))
        usage_unit = str(get("usageunit", pricing_unit)).strip()

        # Optional / conditional
        contracted_cost = (
            to_micro_units(get("contractedcost")) if get("contractedcost") is not None else None
        )
        contracted_unit_price = to_pico_units(get("contractedunitprice"))
        list_unit_price = to_pico_units(get("listunitprice"))

        # Tags parsing
        raw_tags = get("tags")
        tags: list[tuple[str, str]] | None = None
        if raw_tags:
            if isinstance(raw_tags, dict):
                tags = [(str(k), str(v)) for k, v in raw_tags.items()]
            elif isinstance(raw_tags, str) and raw_tags.strip():
                try:
                    parsed = json.loads(raw_tags)
                    if isinstance(parsed, dict):
                        tags = [(str(k), str(v)) for k, v in parsed.items()]
                except Exception:
                    # Key=value; key2=value2 format
                    tags = []
                    for part in raw_tags.split(";"):
                        if "=" in part:
                            k, v = part.split("=", 1)
                            tags.append((k.strip(), v.strip()))

        row_id = str(uuid.uuid5(NAMESPACE_VELTRIX, f"{self.file_sha256}:{row_num}"))

        res: dict[str, Any] = {
            "BilledCost": billed_cost,
            "BillingAccountId": billing_account_id,
            "BillingAccountName": get("billingaccountname") or billing_account_id,
            "BillingCurrency": currency,
            "BillingPeriodStart": bill_start,
            "BillingPeriodEnd": bill_end,
            "ChargeCategory": charge_category,
            "ChargeClass": get("chargeclass"),
            "ChargeDescription": charge_desc,
            "ChargeFrequency": get("chargefrequency"),
            "ChargePeriodStart": charge_start,
            "ChargePeriodEnd": charge_end,
            "CommitmentDiscountId": get("commitmentdiscountid"),
            "CommitmentDiscountName": get("commitmentdiscountname"),
            "ContractedCost": contracted_cost,
            "ContractedUnitPrice": contracted_unit_price,
            "EffectiveCost": effective_cost,
            "InvoiceIssuerName": get("invoiceissuername", "IBM Cloud"),
            "ListCost": list_cost,
            "ListUnitPrice": list_unit_price,
            "PricingCategory": get("pricingcategory"),
            "PricingQuantity": pricing_qty,
            "PricingUnit": pricing_unit,
            "ProviderName": str(get("providername", "IBM Cloud")),
            "PublisherName": str(get("publishername", "IBM")),
            "RegionId": get("regionid"),
            "RegionName": get("regionname"),
            "ResourceId": get("resourceid"),
            "ResourceName": get("resourcename"),
            "ResourceType": get("resourcetype"),
            "ServiceCategory": service_category,
            "ServiceName": service_name,
            "SkuId": get("skuid"),
            "SubAccountId": sub_account_id,
            "SubAccountName": get("subaccountname"),
            "Tags": tags,
            "UsageQuantity": usage_qty,
            "UsageUnit": usage_unit,
            "x_DiscountId": get("x_discountid"),
            "x_DiscountQuantity": to_quantity(get("x_discountquantity"))
            if get("x_discountquantity")
            else None,
            "x_OfferId": get("x_offerid"),
            "x_BillingUnitId": get("x_billingunitid"),
            "ProviderExtensions": get("providerextensions"),
            "IngestionId": self.ingestion_id,
            "RowId": row_id,
        }
        res["RowChecksum"] = compute_row_checksum(res)
        return res

    def _normalize_focus_1_0(self, row: dict[str, Any], row_num: int) -> dict[str, Any]:
        """Adapter for legacy FOCUS 1.0 datasets with explicit NULL backfilling."""
        lrow = {k.lower().strip(): v for k, v in row.items()}

        def get(k: str, default: Any = None) -> Any:
            return lrow.get(k.lower(), default)

        # Standard FOCUS 1.0 mapping
        billed_cost = to_micro_units(get("billedcost"))
        effective_cost = to_micro_units(get("effectivecost", get("billedcost")))
        list_cost = to_micro_units(get("listcost", get("billedcost")))
        currency = validate_iso4217_currency(get("billingcurrency", "USD"))

        charge_start = parse_iso8601_utc(get("chargeperiodstart"))
        charge_end = parse_iso8601_utc(get("chargeperiodend"))
        bill_start = parse_iso8601_utc(get("billingperiodstart", get("chargeperiodstart")))
        bill_end = parse_iso8601_utc(get("billingperiodend", get("chargeperiodend")))

        billing_account_id = str(get("billingaccountid", "default_account")).strip()
        sub_account_id = str(get("subaccountid", billing_account_id)).strip()
        service_category = str(get("servicecategory", "Compute")).strip()
        service_name = str(get("servicename", "Unknown Service")).strip()
        charge_category = str(get("chargecategory", "Usage")).strip()
        charge_desc = str(get("chargedescription", service_name)).strip()

        pricing_qty = to_quantity(get("pricingquantity", "1.0"))
        pricing_unit = str(get("pricingunit", "Hour")).strip()

        # In FOCUS 1.0, UsageQuantity and UsageUnit were not separate fields; map from Pricing
        usage_qty = to_quantity(get("usagequantity", pricing_qty))
        usage_unit = str(get("usageunit", pricing_unit)).strip()

        # AUDIT INVARIANT: FOCUS 1.2 fields absent in 1.0 MUST remain explicitly None (NULL)
        contracted_cost = None
        contracted_unit_price = None
        list_unit_price = to_pico_units(get("listunitprice"))

        row_id = str(uuid.uuid5(NAMESPACE_VELTRIX, f"{self.file_sha256}:{row_num}"))

        res: dict[str, Any] = {
            "BilledCost": billed_cost,
            "BillingAccountId": billing_account_id,
            "BillingAccountName": get("billingaccountname") or billing_account_id,
            "BillingCurrency": currency,
            "BillingPeriodStart": bill_start,
            "BillingPeriodEnd": bill_end,
            "ChargeCategory": charge_category,
            "ChargeClass": get("chargeclass"),
            "ChargeDescription": charge_desc,
            "ChargeFrequency": get("chargefrequency"),
            "ChargePeriodStart": charge_start,
            "ChargePeriodEnd": charge_end,
            "CommitmentDiscountId": get("commitmentdiscountid"),
            "CommitmentDiscountName": get("commitmentdiscountname"),
            "ContractedCost": contracted_cost,
            "ContractedUnitPrice": contracted_unit_price,
            "EffectiveCost": effective_cost,
            "InvoiceIssuerName": get("invoiceissuername", "IBM Cloud"),
            "ListCost": list_cost,
            "ListUnitPrice": list_unit_price,
            "PricingCategory": get("pricingcategory"),
            "PricingQuantity": pricing_qty,
            "PricingUnit": pricing_unit,
            "ProviderName": str(get("providername", "IBM Cloud")),
            "PublisherName": str(get("publishername", "IBM")),
            "RegionId": get("regionid"),
            "RegionName": get("regionname"),
            "ResourceId": get("resourceid"),
            "ResourceName": get("resourcename"),
            "ResourceType": get("resourcetype"),
            "ServiceCategory": service_category,
            "ServiceName": service_name,
            "SkuId": get("skuid"),
            "SubAccountId": sub_account_id,
            "SubAccountName": get("subaccountname"),
            "Tags": None,
            "UsageQuantity": usage_qty,
            "UsageUnit": usage_unit,
            "x_DiscountId": get("x_discountid"),
            "x_DiscountQuantity": None,
            "x_OfferId": None,
            "x_BillingUnitId": None,
            "ProviderExtensions": json.dumps({"source_version": "FOCUS-1.0"}),
            "IngestionId": self.ingestion_id,
            "RowId": row_id,
        }
        res["RowChecksum"] = compute_row_checksum(res)
        return res

    def _normalize_ibm_native(self, row: dict[str, Any], row_num: int) -> dict[str, Any]:
        """Adapter mapping IBM Cloud Usage Reports API & CSV to FOCUS 1.2."""
        lrow = {k.lower().strip(): v for k, v in row.items()}

        def get(k: str, default: Any = None) -> Any:
            return lrow.get(k.lower(), default)

        # Mapping rules per VELTRIX-SPEC-06-FOCUS-IBM (Section 3)
        account_id = str(get("account_id", get("accountid", "ibm-account"))).strip()
        resource_id = get("resource_instance_id", get("resource_id", get("crn")))
        service_name = str(get("resource_name", get("resource_id", "IBM Cloud Resource"))).strip()
        sub_account_id = str(
            get("resource_group_id", get("resource_group_name", account_id))
        ).strip()

        # Financial values
        cost_val = get("billable_cost", get("cost", get("billed_cost", "0.0")))
        billed_cost = to_micro_units(cost_val)
        effective_cost = billed_cost
        list_cost = billed_cost
        currency = validate_iso4217_currency(get("currency", "USD"))

        # Quantity and metrics
        quantity_val = get("metric_quantity", get("quantity", "1.0"))
        pricing_qty = to_quantity(quantity_val)
        pricing_unit = str(get("metric", get("unit", "Hour"))).strip()

        # Timestamps
        billing_month = get("billing_month", get("month", "2026-11"))
        parts = str(billing_month).split("-")
        year, month = int(parts[0]), int(parts[1])
        last_day = calendar.monthrange(year, month)[1]

        bill_start = datetime(year, month, 1, 0, 0, 0, tzinfo=UTC)
        bill_end = datetime(year, month, last_day, 23, 59, 59, tzinfo=UTC)
        charge_start = parse_iso8601_utc(
            get("charge_period_start"), default_month=str(billing_month)
        )
        charge_end = parse_iso8601_utc(get("charge_period_end"), default_month=str(billing_month))

        # Extensions
        discount_id = get("discount_id")
        discount_qty = to_quantity(get("discount_quantity")) if get("discount_quantity") else None

        # Unknown provider fields packed into ProviderExtensions JSON
        known_ibm_keys = {
            "account_id",
            "accountid",
            "resource_instance_id",
            "resource_id",
            "crn",
            "resource_name",
            "resource_group_id",
            "resource_group_name",
            "billable_cost",
            "cost",
            "billed_cost",
            "currency",
            "metric_quantity",
            "quantity",
            "metric",
            "unit",
            "billing_month",
            "month",
            "charge_period_start",
            "charge_period_end",
            "plan_id",
            "pricing_plan_id",
            "discount_id",
            "discount_quantity",
        }
        extra = {k: v for k, v in row.items() if k.lower().strip() not in known_ibm_keys}
        ext_json = json.dumps(extra) if extra else None

        row_id = str(uuid.uuid5(NAMESPACE_VELTRIX, f"{self.file_sha256}:{row_num}"))

        res: dict[str, Any] = {
            "BilledCost": billed_cost,
            "BillingAccountId": account_id,
            "BillingAccountName": get("account_name") or account_id,
            "BillingCurrency": currency,
            "BillingPeriodStart": bill_start,
            "BillingPeriodEnd": bill_end,
            "ChargeCategory": "Usage",
            "ChargeClass": None,
            "ChargeDescription": f"{service_name} ({pricing_unit})",
            "ChargeFrequency": "Usage-Based",
            "ChargePeriodStart": charge_start,
            "ChargePeriodEnd": charge_end,
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "ContractedCost": None,
            "ContractedUnitPrice": None,
            "EffectiveCost": effective_cost,
            "InvoiceIssuerName": "IBM Cloud",
            "ListCost": list_cost,
            "ListUnitPrice": None,
            "PricingCategory": "Standard",
            "PricingQuantity": pricing_qty,
            "PricingUnit": pricing_unit,
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "RegionId": get("region"),
            "RegionName": get("region"),
            "ResourceId": resource_id,
            "ResourceName": service_name,
            "ResourceType": get("resource_id"),
            "ServiceCategory": "Infrastructure",
            "ServiceName": service_name,
            "SkuId": get("plan_id", get("pricing_plan_id")),
            "SubAccountId": sub_account_id,
            "SubAccountName": get("resource_group_name") or sub_account_id,
            "Tags": None,
            "UsageQuantity": pricing_qty,
            "UsageUnit": pricing_unit,
            "x_DiscountId": discount_id,
            "x_DiscountQuantity": discount_qty,
            "x_OfferId": get("offer_id"),
            "x_BillingUnitId": get("billing_unit_id"),
            "ProviderExtensions": ext_json,
            "IngestionId": self.ingestion_id,
            "RowId": row_id,
        }
        res["RowChecksum"] = compute_row_checksum(res)
        return res

    def _normalize_generic_csv(self, row: dict[str, Any], row_num: int) -> dict[str, Any]:
        """Fallback adapter for generic cost CSV feeds."""
        # Standardize via generic mapping
        return self._normalize_focus_1_2(row, row_num)


def rows_to_arrow_table(normalized_rows: list[dict[str, Any]]) -> pa.Table:
    """Convert a batch of normalized row dictionaries into a typed PyArrow Table."""
    if not normalized_rows:
        return pa.Table.from_batches([], schema=FOCUS_1_2_ARROW_SCHEMA)

    arrays: list[pa.Array] = []
    for field in FOCUS_1_2_ARROW_SCHEMA:
        name = field.name
        col_type = field.type
        vals = [r.get(name) for r in normalized_rows]

        is_direct_type = (
            pa.types.is_decimal(col_type)
            or pa.types.is_timestamp(col_type)
            or pa.types.is_map(col_type)
        )
        if is_direct_type:
            arr = pa.array(vals, type=col_type)
        elif pa.types.is_string(col_type):
            arr = pa.array([str(v) if v is not None else None for v in vals], type=col_type)
        else:
            arr = pa.array(vals, type=col_type)
        arrays.append(arr)

    return pa.Table.from_arrays(arrays, schema=FOCUS_1_2_ARROW_SCHEMA)
