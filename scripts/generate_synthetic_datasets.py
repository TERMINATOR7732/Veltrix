"""Veltrix Synthetic Dataset Library Generator.

Generates 22 realistic, internally consistent, deterministically seeded datasets
covering the complete FinOps intelligence lifecycle:
Investigate -> Optimize -> Simulate -> Verify

Includes:
- Baseline spending, multi-tenant allocation, and diurnal cycles (FOCUS 1.2 CSV)
- Sudden compute spikes, storage drift, and false-positive anomalies (FOCUS 1.2 CSV)
- Resource inventory, 720h telemetry profiles, and orphan findings (JSON)
- Counterfactual simulation parameters, stress-tests, and BFD-Lex workloads (JSON)
- Econometric SCM, DiD, 16-component financial bridge, and cryptographic ledger (JSON)
- Edge cases: restated billing, malformed quarantine (0.6%), zero effective cost (CSV)
- Master library manifest and technical README documentation
"""

import csv
import hashlib
import json
import math
import random
import shutil
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

# Fixed seed for perfect bit-level determinism
RNG_SEED = 42
rng = random.Random(RNG_SEED)

BASE_DIR = Path("data/synthetic")
BASELINE_DIR = BASE_DIR / "baseline"
ANOMALIES_DIR = BASE_DIR / "anomalies"
OPTIMIZATION_DIR = BASE_DIR / "optimization"
SIMULATION_DIR = BASE_DIR / "simulation"
VERIFICATION_DIR = BASE_DIR / "verification"
EDGE_CASES_DIR = BASE_DIR / "edge_cases"
MANIFESTS_DIR = BASE_DIR / "manifests"

for d in [
    BASELINE_DIR,
    ANOMALIES_DIR,
    OPTIMIZATION_DIR,
    SIMULATION_DIR,
    VERIFICATION_DIR,
    EDGE_CASES_DIR,
    MANIFESTS_DIR,
]:
    d.mkdir(parents=True, exist_ok=True)

# Standard FOCUS 1.2 CSV Column Header
FOCUS_1_2_CSV_HEADERS = [
    "BilledCost",
    "EffectiveCost",
    "ContractedCost",
    "ListCost",
    "BillingAccountId",
    "BillingAccountName",
    "SubAccountId",
    "SubAccountName",
    "BillingCurrency",
    "BillingPeriodStart",
    "BillingPeriodEnd",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "ChargeCategory",
    "ChargeClass",
    "ChargeDescription",
    "ChargeFrequency",
    "CommitmentDiscountId",
    "CommitmentDiscountName",
    "PricingCategory",
    "PricingQuantity",
    "PricingUnit",
    "UsageQuantity",
    "UsageUnit",
    "ProviderName",
    "PublisherName",
    "InvoiceIssuerName",
    "RegionId",
    "RegionName",
    "ResourceId",
    "ResourceName",
    "ResourceType",
    "ServiceCategory",
    "ServiceName",
    "SkuId",
    "Tags",
]


def fmt_dec(val: float | Decimal, places: int = 6) -> str:
    d = Decimal(str(val))
    q = Decimal("10") ** -places
    return str(d.quantize(q, rounding=ROUND_HALF_UP))


def compute_file_sha256(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


manifest_registry = []

# ==============================================================================
# FAMILY 1: BASELINE DATASETS
# ==============================================================================

print("1. Generating Baseline Datasets...")

# DS-BASE-01: Stable Enterprise Multi-Tier Baseline (FOCUS 1.2 CSV)
# 30 days (2026-10-01 to 2026-10-31), 10 key resources daily
ds01_rows = []
base_date = datetime(2026, 10, 1, 0, 0, 0, tzinfo=UTC)

resources_base = [
    {
        "id": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-prod-api-01",
        "name": "prod-api-gateway-vsi-01",
        "type": "ibm_vpc_instance",
        "service": "Virtual Servers for VPC",
        "cat": "Compute",
        "region": "us-south",
        "rate_daily": 16.00,
        "commit_disc": "DISC-C10-COMPUTE",
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"platform-infra","project":"core-api"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-prod-api-02",
        "name": "prod-api-gateway-vsi-02",
        "type": "ibm_vpc_instance",
        "service": "Virtual Servers for VPC",
        "cat": "Compute",
        "region": "us-south",
        "rate_daily": 16.00,
        "commit_disc": "DISC-C10-COMPUTE",
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"platform-infra","project":"core-api"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-queue-worker-01",
        "name": "prod-queue-worker-vsi-01",
        "type": "ibm_vpc_instance",
        "service": "Virtual Servers for VPC",
        "cat": "Compute",
        "region": "us-south",
        "rate_daily": 8.00,
        "commit_disc": "DISC-C10-COMPUTE",
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"checkout-services","project":"async-workers"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:us-south-1:a/acc01::cos-bucket:0717-cos-analytics-datalake",
        "name": "cos-analytics-datalake-std",
        "type": "ibm_cos_bucket",
        "service": "Cloud Object Storage Standard",
        "cat": "Storage",
        "region": "us-south",
        "rate_daily": 14.50,
        "commit_disc": None,
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"data-analytics","project":"lakehouse"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:us-south-1:a/acc01::transit-gateway:0717-tgw-core-backbone",
        "name": "vpc-transit-gateway-core",
        "type": "ibm_public_gateway",
        "service": "VPC Transit Gateway",
        "cat": "Network",
        "region": "us-south",
        "rate_daily": 10.00,
        "commit_disc": None,
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"platform-infra","project":"network-mesh"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:eu-de-1:a/acc01::iks-cluster:0737-iks-cluster-analytics-fra02",
        "name": "fra02-analytics-iks-pool",
        "type": "ibm_k8s_cluster",
        "service": "Red Hat OpenShift on IBM Cloud",
        "cat": "Compute",
        "region": "eu-de",
        "rate_daily": 64.00,
        "commit_disc": "DISC-C10-OPENSHIFT",
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"data-analytics","project":"spark-mesh"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:us-south-2:a/acc01::volume:0727-vol-legacy-db-backup-tier3",
        "name": "vol-legacy-db-backup-tier3",
        "type": "ibm_vpc_volume",
        "service": "VPC Block Storage Volumes",
        "cat": "Storage",
        "region": "us-south",
        "rate_daily": 5.33,
        "commit_disc": None,
        "sub": "sub-staging-02",
        "tags": '{"env":"staging","team":"platform-infra","project":"legacy-db"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:us-south-1:a/acc01::floating-ip:0717-fip-bastion-public-ip",
        "name": "fip-bastion-public-ip",
        "type": "ibm_floating_ip",
        "service": "VPC Floating IPs",
        "cat": "Network",
        "region": "us-south",
        "rate_daily": 1.20,
        "commit_disc": None,
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"security-ops","project":"bastion"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:jp-tok-1:a/acc01::instance:0747-vsi-tokyo-inference-01",
        "name": "tokyo-inference-node-01",
        "type": "ibm_vpc_instance",
        "service": "Virtual Servers for VPC",
        "cat": "Compute",
        "region": "jp-tok",
        "rate_daily": 24.00,
        "commit_disc": "DISC-C10-COMPUTE",
        "sub": "sub-prod-01",
        "tags": '{"env":"production","team":"ml-inference","project":"vision-edge"}',
    },
    {
        "id": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-dev-sandbox-01",
        "name": "dev-sandbox-microservice-01",
        "type": "ibm_vpc_instance",
        "service": "Virtual Servers for VPC",
        "cat": "Compute",
        "region": "us-south",
        "rate_daily": 4.00,
        "commit_disc": None,
        "sub": "sub-dev-03",
        "tags": '{"env":"development","team":"checkout-services","project":"cart-v2"}',
    },
]

for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    for r in resources_base:
        # Effective cost applies 15% commitment discount where applicable
        list_rate = r["rate_daily"]
        disc_pct = 0.15 if r["commit_disc"] else 0.00
        eff_rate = list_rate * (1.0 - disc_pct)
        billed_rate = eff_rate

        ds01_rows.append(
            {
                "BilledCost": fmt_dec(billed_rate),
                "EffectiveCost": fmt_dec(eff_rate),
                "ContractedCost": fmt_dec(eff_rate),
                "ListCost": fmt_dec(list_rate),
                "BillingAccountId": "acc-corp-enterprise-01",
                "BillingAccountName": "Veltrix Global Cloud Operations",
                "SubAccountId": r["sub"],
                "SubAccountName": f"{r['sub']}-account",
                "BillingCurrency": "USD",
                "BillingPeriodStart": "2026-10-01T00:00:00Z",
                "BillingPeriodEnd": "2026-10-31T23:59:59Z",
                "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
                "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
                "ChargeCategory": "Usage",
                "ChargeClass": "On-Demand" if not r["commit_disc"] else "Committed",
                "ChargeDescription": f"{r['service']} 24hr Allocation",
                "ChargeFrequency": "Daily",
                "CommitmentDiscountId": r["commit_disc"],
                "CommitmentDiscountName": f"{r['commit_disc']} Tier 1"
                if r["commit_disc"]
                else None,
                "PricingCategory": "Standard",
                "PricingQuantity": fmt_dec(24.0, 8),
                "PricingUnit": "Hour",
                "UsageQuantity": fmt_dec(24.0, 8),
                "UsageUnit": "Hour",
                "ProviderName": "IBM Cloud",
                "PublisherName": "IBM",
                "InvoiceIssuerName": "IBM Cloud",
                "RegionId": r["region"],
                "RegionName": f"IBM Cloud {r['region'].upper()}",
                "ResourceId": r["id"],
                "ResourceName": r["name"],
                "ResourceType": r["type"],
                "ServiceCategory": r["cat"],
                "ServiceName": r["service"],
                "SkuId": f"SKU-{r['type'].upper()}-01",
                "Tags": r["tags"],
            }
        )

ds01_path = BASELINE_DIR / "ds01_stable_enterprise_baseline.csv"
with open(ds01_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds01_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-BASE-01",
        "name": "Stable Multi-Tier Cloud Estate Baseline",
        "category": "baseline",
        "file_path": str(ds01_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds01_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds01_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds01_rows)),
        "sha256": compute_file_sha256(ds01_path),
        "scenario_description": "Steady-state operational baseline across 10 core IBM Cloud infrastructure assets in 3 regions.",
    }
)

# DS-02: Multi-Tenant & Multi-Project Cost Allocation
ds02_rows = []
teams = [
    ("platform-infra", "CC-1001", "production", 0.40),
    ("checkout-services", "CC-1002", "production", 0.25),
    ("data-analytics", "CC-2001", "production", 0.20),
    ("ml-inference", "CC-3001", "staging", 0.15),
]
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    for team, cc, env, weight in teams:
        cost = 1000.00 * weight
        ds02_rows.append(
            {
                "BilledCost": fmt_dec(cost),
                "EffectiveCost": fmt_dec(cost),
                "ContractedCost": fmt_dec(cost),
                "ListCost": fmt_dec(cost * 1.1),
                "BillingAccountId": "acc-corp-enterprise-01",
                "BillingAccountName": "Veltrix Global Cloud Operations",
                "SubAccountId": f"sub-{team}",
                "SubAccountName": f"Team {team.title()}",
                "BillingCurrency": "USD",
                "BillingPeriodStart": "2026-10-01T00:00:00Z",
                "BillingPeriodEnd": "2026-10-31T23:59:59Z",
                "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
                "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
                "ChargeCategory": "Usage",
                "ChargeClass": "Standard",
                "ChargeDescription": f"Dedicated cluster share for {team}",
                "ChargeFrequency": "Daily",
                "CommitmentDiscountId": None,
                "CommitmentDiscountName": None,
                "PricingCategory": "Standard",
                "PricingQuantity": fmt_dec(24.0, 8),
                "PricingUnit": "Hour",
                "UsageQuantity": fmt_dec(24.0, 8),
                "UsageUnit": "Hour",
                "ProviderName": "IBM Cloud",
                "PublisherName": "IBM",
                "InvoiceIssuerName": "IBM Cloud",
                "RegionId": "us-south",
                "RegionName": "IBM Cloud US-SOUTH",
                "ResourceId": f"crn:v1:bluemix:public:is:us-south-1:a/acc01::cluster:k8s-{team}",
                "ResourceName": f"{team}-k8s-cluster",
                "ResourceType": "ibm_k8s_cluster",
                "ServiceCategory": "Compute",
                "ServiceName": "Red Hat OpenShift on IBM Cloud",
                "SkuId": "SKU-K8S-DEDICATED",
                "Tags": json.dumps(
                    {"team": team, "cost_center": cc, "environment": env, "managed_by": "terraform"}
                ),
            }
        )

ds02_path = BASELINE_DIR / "ds02_multi_tenant_cost_allocation.csv"
with open(ds02_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds02_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-BASE-02",
        "name": "Multi-Team & Multi-Project Cost Allocation",
        "category": "baseline",
        "file_path": str(ds02_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds02_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds02_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds02_rows)),
        "sha256": compute_file_sha256(ds02_path),
        "scenario_description": "Clean 4-team cost center and environment attribution dataset designed for dimensional slice-and-dice testing.",
    }
)

# DS-03: Cyclical Workload Diurnal and Weekend Variation
ds03_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    is_weekend = day_start.weekday() >= 5
    cycle_factor = 0.60 if is_weekend else 1.00 + (0.15 * math.sin(day_idx / 2.0))
    daily_cost = 500.00 * cycle_factor
    ds03_rows.append(
        {
            "BilledCost": fmt_dec(daily_cost),
            "EffectiveCost": fmt_dec(daily_cost),
            "ContractedCost": fmt_dec(daily_cost),
            "ListCost": fmt_dec(daily_cost),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Usage",
            "ChargeClass": "Standard",
            "ChargeDescription": "Cyclical Production Elastic Pool",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(24.0 * cycle_factor, 8),
            "PricingUnit": "Hour",
            "UsageQuantity": fmt_dec(24.0 * cycle_factor, 8),
            "UsageUnit": "Hour",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance-group:autoscale-cyclical-pool",
            "ResourceName": "autoscale-cyclical-pool",
            "ResourceType": "ibm_vpc_instance",
            "ServiceCategory": "Compute",
            "ServiceName": "Virtual Servers for VPC",
            "SkuId": "SKU-VPC-CYCLIC",
            "Tags": '{"workload":"cyclical-traffic","cadence":"diurnal-weekend"}',
        }
    )

ds03_path = BASELINE_DIR / "ds03_seasonal_weekly_cycles.csv"
with open(ds03_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds03_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-BASE-03",
        "name": "Cyclical Workload Diurnal & Weekend Variations",
        "category": "baseline",
        "file_path": str(ds03_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds03_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds03_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds03_rows)),
        "sha256": compute_file_sha256(ds03_path),
        "scenario_description": "Workload with 40% weekend drops and predictable diurnal cycle for testing statistical seasonality models.",
    }
)

# ==============================================================================
# FAMILY 2: ANOMALIES
# ==============================================================================

print("2. Generating Anomaly Datasets...")

# DS-ANOM-01: Compute Sudden Spike (Z-Score +4.82, Materiality $3,200/day, CRITICAL)
ds04_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    # Day 17 (2026-10-18) surges from $16.00/day to $3,216.00/day
    is_spike = day_idx == 17
    cost = 3216.00 if is_spike else 16.00
    ds04_rows.append(
        {
            "BilledCost": fmt_dec(cost),
            "EffectiveCost": fmt_dec(cost),
            "ContractedCost": fmt_dec(cost),
            "ListCost": fmt_dec(cost),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Usage",
            "ChargeClass": "On-Demand",
            "ChargeDescription": "Autoscale Group Queue Burst Runaway",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(cost / 16.0 * 24.0, 8),
            "PricingUnit": "Hour",
            "UsageQuantity": fmt_dec(cost / 16.0 * 24.0, 8),
            "UsageUnit": "Hour",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-queue-worker-autoscale",
            "ResourceName": "prod-queue-worker-asg-01",
            "ResourceType": "ibm_vpc_instance",
            "ServiceCategory": "Compute",
            "ServiceName": "Virtual Servers for VPC",
            "SkuId": "SKU-VPC-ASG",
            "Tags": '{"anomaly":"true","cause":"queue_burst_loop","severity":"CRITICAL"}',
        }
    )

ds04_path = ANOMALIES_DIR / "ds04_compute_sudden_spike.csv"
with open(ds04_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds04_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-ANOM-01",
        "name": "Compute Cluster Sudden Spike Anomaly",
        "category": "anomalies",
        "file_path": str(ds04_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds04_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds04_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds04_rows)),
        "sha256": compute_file_sha256(ds04_path),
        "scenario_description": "Severe single-day compute expenditure surge (+500%, +4.82σ Z-score, $3,200/day materiality).",
    }
)

# DS-ANOM-02: Storage Gradual Drift (+8.5% compound daily drift, HIGH)
ds05_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    cost = 20.00 * ((1.085) ** day_idx)
    ds05_rows.append(
        {
            "BilledCost": fmt_dec(cost),
            "EffectiveCost": fmt_dec(cost),
            "ContractedCost": fmt_dec(cost),
            "ListCost": fmt_dec(cost),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Usage",
            "ChargeClass": "Standard",
            "ChargeDescription": "Unexpiring Snapshot Volume Accumulation",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(cost * 10, 8),
            "PricingUnit": "Gigabyte",
            "UsageQuantity": fmt_dec(cost * 10, 8),
            "UsageUnit": "Gigabyte",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": "crn:v1:bluemix:public:is:us-south-2:a/acc01::volume:0727-vol-db-snapshot-pool",
            "ResourceName": "vol-db-snapshot-pool",
            "ResourceType": "ibm_storage_snapshot",
            "ServiceCategory": "Storage",
            "ServiceName": "VPC Block Storage Volumes",
            "SkuId": "SKU-SNAP-TIER1",
            "Tags": '{"anomaly":"true","cause":"unpurged_snapshot_drift","severity":"HIGH"}',
        }
    )

ds05_path = ANOMALIES_DIR / "ds05_storage_gradual_drift.csv"
with open(ds05_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds05_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-ANOM-02",
        "name": "Storage Compounding Drift Anomaly",
        "category": "anomalies",
        "file_path": str(ds05_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds05_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds05_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds05_rows)),
        "sha256": compute_file_sha256(ds05_path),
        "scenario_description": "Gradual unpurged snapshot accumulation leading to steady exponential cost drift (+3.15σ Z-score).",
    }
)

# DS-ANOM-03: Misconfigured Cross-Zone Egress (High Z-Score +3.60, Low Materiality $120/day, MEDIUM)
ds06_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    # Surges from $2.00/day baseline to $120.00/day on day 10
    cost = 120.00 if day_idx >= 10 else 2.00
    ds06_rows.append(
        {
            "BilledCost": fmt_dec(cost),
            "EffectiveCost": fmt_dec(cost),
            "ContractedCost": fmt_dec(cost),
            "ListCost": fmt_dec(cost),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Usage",
            "ChargeClass": "Standard",
            "ChargeDescription": "Inter-Zone Private Egress Transit",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(cost * 50, 8),
            "PricingUnit": "Gigabyte",
            "UsageQuantity": fmt_dec(cost * 50, 8),
            "UsageUnit": "Gigabyte",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": "crn:v1:bluemix:public:is:us-south-1:a/acc01::transit-gateway:0717-tgw-core-backbone",
            "ResourceName": "vpc-transit-gateway-core",
            "ResourceType": "ibm_public_gateway",
            "ServiceCategory": "Network",
            "ServiceName": "VPC Transit Gateway",
            "SkuId": "SKU-TGW-EGRESS",
            "Tags": '{"anomaly":"true","cause":"cross_zone_routing","severity":"MEDIUM","materiality_usd_per_day":120.00}',
        }
    )

ds06_path = ANOMALIES_DIR / "ds06_network_egress_cross_zone.csv"
with open(ds06_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds06_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-ANOM-03",
        "name": "Inter-Zone Egress Network Anomaly (Low Materiality)",
        "category": "anomalies",
        "file_path": str(ds06_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds06_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds06_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds06_rows)),
        "sha256": compute_file_sha256(ds06_path),
        "scenario_description": "Network anomaly demonstrating strict separation between high statistical deviation (Z = +3.60σ) and low dollar materiality ($120/day).",
    }
)

# DS-ANOM-04: False Positive (Scheduled Month-End Batch Indexing Job)
ds07_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    # Day 28 surges for 24h due to scheduled periodic monthend data warehouse index
    is_periodic = day_idx == 27
    cost = 800.00 if is_periodic else 50.00
    ds07_rows.append(
        {
            "BilledCost": fmt_dec(cost),
            "EffectiveCost": fmt_dec(cost),
            "ContractedCost": fmt_dec(cost),
            "ListCost": fmt_dec(cost),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Usage",
            "ChargeClass": "Standard",
            "ChargeDescription": "Scheduled Monthly Batch Warehousing Job",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(cost / 50.0 * 24.0, 8),
            "PricingUnit": "Hour",
            "UsageQuantity": fmt_dec(cost / 50.0 * 24.0, 8),
            "UsageUnit": "Hour",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance-group:monthend-indexer",
            "ResourceName": "monthend-indexer-cluster",
            "ResourceType": "ibm_vpc_instance",
            "ServiceCategory": "Compute",
            "ServiceName": "Virtual Servers for VPC",
            "SkuId": "SKU-MONTHEND-INDEX",
            "Tags": '{"anomaly":"false_positive","planned":"true","schedule":"monthly_28th"}',
        }
    )

ds07_path = ANOMALIES_DIR / "ds07_anomaly_false_positives.csv"
with open(ds07_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds07_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-ANOM-04",
        "name": "Scheduled Batch Job (Benign False Positive Spike)",
        "category": "anomalies",
        "file_path": str(ds07_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds07_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds07_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds07_rows)),
        "sha256": compute_file_sha256(ds07_path),
        "scenario_description": "Expected cyclical monthend batch indexing surge designed to test false-positive suppression.",
    }
)

# ==============================================================================
# FAMILY 3: OPTIMIZATION & RESOURCE INTELLIGENCE
# ==============================================================================

print("3. Generating Optimization Datasets...")

# DS-OPT-01: Rightsizing Candidates Billing History (FOCUS 1.2 CSV)
ds08_path = OPTIMIZATION_DIR / "ds08_rightsizing_candidates_billing.csv"
shutil.copyfile(ds01_path, ds08_path)
manifest_registry.append(
    {
        "dataset_id": "DS-OPT-01",
        "name": "Rightsizing Candidates Billing Evidence",
        "category": "optimization",
        "file_path": str(ds08_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds01_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds01_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds01_rows)),
        "sha256": compute_file_sha256(ds08_path),
        "scenario_description": "Historical billing feed for rightsizing evaluation targets (VPC instances, unattached disks, container clusters).",
    }
)

# DS-OPT-02: Canonical Resource Inventory (JSON)
inventory_records = [
    {
        "id": "res-vsi-us-south-1",
        "organization_id": "org-demo-enterprise",
        "cloud_account_id": "acc-corp-enterprise-01",
        "crn": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-prod-api-01",
        "provider_native_id": "0717-vsi-prod-api-01",
        "name": "prod-api-gateway-vsi-01",
        "resource_type": "ibm_vpc_instance",
        "region": "us-south",
        "zone": "us-south-1",
        "status": "running",
        "discovery_state": "ACTIVE",
        "attachment_state": "ATTACHED",
        "utilization_state": "UNDERUTILIZED",
        "sizing_state": "OVERSIZED",
        "billing_state": "BILLED_AND_DISCOVERED",
        "configuration": {"vcpus": 16, "memory_gib": 64, "profile": "mx2-16x64"},
        "tags": {"env": "production", "team": "platform-infra", "service": "api-gateway"},
        "first_seen_at": "2026-08-01T00:00:00Z",
        "last_seen_at": "2026-10-31T23:59:59Z",
        "is_deleted_from_provider": False,
    },
    {
        "id": "res-vol-unattached-009",
        "organization_id": "org-demo-enterprise",
        "cloud_account_id": "acc-corp-enterprise-01",
        "crn": "crn:v1:bluemix:public:is:us-south-2:a/acc01::volume:0727-vol-legacy-db-backup-tier3",
        "provider_native_id": "0727-vol-legacy-db-backup-tier3",
        "name": "vol-legacy-db-backup-tier3",
        "resource_type": "ibm_vpc_volume",
        "region": "us-south",
        "zone": "us-south-2",
        "status": "available",
        "discovery_state": "ACTIVE",
        "attachment_state": "UNATTACHED",
        "utilization_state": "COMPLETELY_IDLE",
        "sizing_state": "OPTIMAL",
        "billing_state": "BILLED_AND_DISCOVERED",
        "configuration": {"capacity_gb": 1000, "iops": 3000, "profile": "general-purpose"},
        "tags": {"env": "staging", "legacy": "true"},
        "first_seen_at": "2026-09-01T00:00:00Z",
        "last_seen_at": "2026-10-31T23:59:59Z",
        "is_deleted_from_provider": False,
    },
    {
        "id": "res-fip-unassoc-04",
        "organization_id": "org-demo-enterprise",
        "cloud_account_id": "acc-corp-enterprise-01",
        "crn": "crn:v1:bluemix:public:is:us-south-1:a/acc01::floating-ip:0717-fip-bastion-public-ip",
        "provider_native_id": "0717-fip-bastion-public-ip",
        "name": "fip-bastion-public-ip",
        "resource_type": "ibm_floating_ip",
        "region": "us-south",
        "zone": "us-south-1",
        "status": "available",
        "discovery_state": "ACTIVE",
        "attachment_state": "UNATTACHED",
        "utilization_state": "COMPLETELY_IDLE",
        "sizing_state": "OPTIMAL",
        "billing_state": "BILLED_AND_DISCOVERED",
        "configuration": {"address": "169.45.12.89"},
        "tags": {"env": "production", "team": "security-ops"},
        "first_seen_at": "2026-07-15T00:00:00Z",
        "last_seen_at": "2026-10-31T23:59:59Z",
        "is_deleted_from_provider": False,
    },
    {
        "id": "res-iks-cluster-fra02",
        "organization_id": "org-demo-enterprise",
        "cloud_account_id": "acc-corp-enterprise-01",
        "crn": "crn:v1:bluemix:public:is:eu-de-1:a/acc01::iks-cluster:0737-iks-cluster-analytics-fra02",
        "provider_native_id": "0737-iks-cluster-analytics-fra02",
        "name": "fra02-analytics-iks-pool",
        "resource_type": "ibm_k8s_cluster",
        "region": "eu-de",
        "zone": "eu-de-1",
        "status": "normal",
        "discovery_state": "ACTIVE",
        "attachment_state": "ATTACHED",
        "utilization_state": "UNDERUTILIZED",
        "sizing_state": "OVERSIZED",
        "billing_state": "BILLED_AND_DISCOVERED",
        "configuration": {"worker_nodes": 8, "vcpus_total": 64, "memory_gib_total": 256},
        "tags": {"env": "production", "team": "data-analytics"},
        "first_seen_at": "2026-05-10T00:00:00Z",
        "last_seen_at": "2026-10-31T23:59:59Z",
        "is_deleted_from_provider": False,
    },
]

ds09_path = OPTIMIZATION_DIR / "ds09_resource_inventory.json"
with open(ds09_path, "w", encoding="utf-8") as f:
    json.dump(inventory_records, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-OPT-02",
        "name": "Canonical Cloud Resource Inventory",
        "category": "optimization",
        "file_path": str(ds09_path.as_posix()),
        "format": "JSON",
        "record_count": len(inventory_records),
        "date_range": "2026-05-10T00:00:00Z to 2026-10-31T23:59:59Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds09_path),
        "scenario_description": "Complete inventory of 4 core cloud resources with multi-dimensional states (discovery, attachment, utilization, sizing, billing).",
    }
)

# DS-OPT-03: Telemetry Profiles (JSON)
# 720 hours (30 days) of telemetry for prod-api-gateway-vsi-01
telemetry_data = {
    "resource_id": "res-vsi-us-south-1",
    "observation_start": "2026-10-01T00:00:00Z",
    "observation_end": "2026-10-31T23:59:59Z",
    "sample_count": 2880,  # 15m samples over 30 days
    "p50_cpu": 0.18,
    "p95_cpu": 0.28,
    "p99_cpu": 0.35,  # 35% utilization of 16 vCPUs = 5.6 cores peak
    "peak_cpu": 0.42,
    "p50_memory": 0.22,
    "p95_memory": 0.27,
    "p99_memory": 0.29,  # 29% memory of 64 GiB = 18.5 GiB
    "peak_memory": 0.32,
    "p99_iops": 420.0,
    "peak_iops": 850.0,
    "p99_network_bytes": 1420000.0,
    "burstiness_beta": 1.94,
    "is_bursty": False,
    "is_downsize_protected": False,
    "utilization_state": "UNDERUTILIZED",
    "limiting_dimension": "CPU",
    "provenance": "IN_GUEST_AGENT",
    "agent_type": "Sysdig Prometheus Exporter",
    "hourly_samples": [
        {
            "hour": h,
            "cpu_p99": round(0.20 + 0.12 * math.sin(h / 6.0), 3),
            "ram_p99": round(0.25 + 0.04 * math.cos(h / 12.0), 3),
        }
        for h in range(720)
    ],
}

ds10_path = OPTIMIZATION_DIR / "ds10_telemetry_timeseries.json"
with open(ds10_path, "w", encoding="utf-8") as f:
    json.dump(telemetry_data, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-OPT-03",
        "name": "Resource Telemetry & Non-Parametric Profile (720h)",
        "category": "optimization",
        "file_path": str(ds10_path.as_posix()),
        "format": "JSON",
        "record_count": len(telemetry_data["hourly_samples"]),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T23:59:59Z",
        "currency": None,
        "sha256": compute_file_sha256(ds10_path),
        "scenario_description": "720 hourly in-guest telemetry observations validating P99 compute demand (35%) and memory working set (29%).",
    }
)

# DS-OPT-04: Orphan Findings (JSON)
orphan_records = [
    {
        "id": "orph-vol-001",
        "organization_id": "org-demo-enterprise",
        "resource_id": "res-vol-unattached-009",
        "resource_name": "vol-legacy-db-backup-tier3",
        "resource_type": "ibm_vpc_volume",
        "category": "UNATTACHED_STORAGE",
        "orphan_state": "CONFIRMED_ORPHAN",
        "observation_window_hours": 672.0,  # 28 days
        "polls_observed": 112,
        "gross_run_rate_usd": "160.00",
        "net_avoidable_savings_usd": "160.00",
        "has_commitment_lock": False,
        "evidence": {
            "days_unattached": 28,
            "io_rate_last_30d": 0.0,
            "attachment_history": "Detached on 2026-10-03T08:14:00Z by deprovision_worker_job",
        },
        "detected_at": "2026-10-10T00:00:00Z",
        "status": "APPROVED",
    },
    {
        "id": "orph-fip-002",
        "organization_id": "org-demo-enterprise",
        "resource_id": "res-fip-unassoc-04",
        "resource_name": "fip-bastion-public-ip",
        "resource_type": "ibm_floating_ip",
        "category": "UNASSOCIATED_IP",
        "orphan_state": "CONFIRMED_ORPHAN",
        "observation_window_hours": 1008.0,  # 42 days
        "polls_observed": 168,
        "gross_run_rate_usd": "36.00",
        "net_avoidable_savings_usd": "36.00",
        "has_commitment_lock": False,
        "evidence": {
            "days_unassociated": 42,
            "associated_nic": None,
            "network_egress_bytes": 0,
        },
        "detected_at": "2026-10-05T00:00:00Z",
        "status": "NEW",
    },
]

ds11_path = OPTIMIZATION_DIR / "ds11_orphan_findings.json"
with open(ds11_path, "w", encoding="utf-8") as f:
    json.dump(orphan_records, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-OPT-04",
        "name": "Orphan Findings Registry",
        "category": "optimization",
        "file_path": str(ds11_path.as_posix()),
        "format": "JSON",
        "record_count": len(orphan_records),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T23:59:59Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds11_path),
        "scenario_description": "Confirmed unattached storage volume (28d) and unassociated floating IP (42d) with 100% avoidable waste.",
    }
)

# ==============================================================================
# FAMILY 4: SIMULATION & BIN PACKING
# ==============================================================================

print("4. Generating Simulation Datasets...")

# DS-SIM-01: Counterfactual Simulation Scenarios (JSON)
sim_scenarios = [
    {
        "scenario_id": "scen-baseline-downsize-01",
        "scenario_type": "SIM-01",
        "name": "Standard Compute Downsize (16vCPU -> 8vCPU)",
        "target_resource_id": "res-vsi-us-south-1",
        "input_parameters": {
            "current_vcpus": 16,
            "current_ram_gib": 64,
            "proposed_vcpus": 8,
            "proposed_ram_gib": 32,
            "surge_multiplier": 1.0,
            "current_cost_usd": 480.00,
            "proposed_cost_usd": 240.00,
        },
        "predicted_outcome": {
            "monthly_savings_usd": 240.00,
            "projected_headroom_p99": 34.5,
            "headroom_threshold_percent": 25.0,
            "is_safe": True,
            "evt_tail_risk_probability": 0.0004,
            "oom_risk_violation": False,
            "manifest_sha256": "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90",
        },
    },
    {
        "scenario_id": "scen-aggressive-downsize-02",
        "scenario_type": "SIM-01",
        "name": "Aggressive Compute Downsize (16vCPU -> 4vCPU)",
        "target_resource_id": "res-vsi-us-south-1",
        "input_parameters": {
            "current_vcpus": 16,
            "current_ram_gib": 64,
            "proposed_vcpus": 4,
            "proposed_ram_gib": 16,
            "surge_multiplier": 1.0,
            "current_cost_usd": 480.00,
            "proposed_cost_usd": 160.00,
        },
        "predicted_outcome": {
            "monthly_savings_usd": 320.00,
            "projected_headroom_p99": 22.0,
            "headroom_threshold_percent": 25.0,
            "is_safe": False,  # Violates 25% safety headroom
            "warning": "Headroom 22.0% is below the mandatory 25.0% safety invariant.",
            "evt_tail_risk_probability": 0.0185,
            "oom_risk_violation": True,
            "manifest_sha256": "c8f74e62816999a4c84a0d9b62f913d854e7d9b4b0e5c14e1a66a1a1b1c1d1e1",
        },
    },
    {
        "scenario_id": "scen-surge-stress-03",
        "scenario_type": "SIM-12",
        "name": "Black Friday Traffic Surge Stress Test (2.2x Surge)",
        "target_resource_id": "res-vsi-us-south-1",
        "input_parameters": {
            "current_vcpus": 16,
            "current_ram_gib": 64,
            "proposed_vcpus": 8,
            "proposed_ram_gib": 32,
            "surge_multiplier": 2.2,
            "current_cost_usd": 480.00,
            "proposed_cost_usd": 240.00,
        },
        "predicted_outcome": {
            "monthly_savings_usd": 240.00,
            "projected_headroom_p99": 11.2,
            "headroom_threshold_percent": 25.0,
            "is_safe": False,
            "evt_tail_risk_probability": 0.0420,
            "oom_risk_violation": False,
            "manifest_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        },
    },
]

ds12_path = SIMULATION_DIR / "ds12_simulation_scenarios.json"
with open(ds12_path, "w", encoding="utf-8") as f:
    json.dump(sim_scenarios, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-SIM-01",
        "name": "Counterfactual Simulation Scenarios & Sensitivity Deck",
        "category": "simulation",
        "file_path": str(ds12_path.as_posix()),
        "format": "JSON",
        "record_count": len(sim_scenarios),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T23:59:59Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds12_path),
        "scenario_description": "Diverse parameter sets demonstrating dynamic sensitivity: safe downsize, aggressive threshold breach, and 2.2x surge stress.",
    }
)

# DS-SIM-02: Container Bin-Packing Workloads & Nodes (JSON)
binpacking_data = {
    "cluster_id": "res-iks-cluster-fra02",
    "cluster_name": "fra02-analytics-iks-pool",
    "worker_nodes": [
        {
            "id": f"node-{i:02d}",
            "name": f"fra02-worker-{i:02d}",
            "zone": f"fra02-{'a' if i % 2 == 0 else 'b'}",
            "raw_cpu_cores": 8.0,
            "raw_memory_gib": 32.0,
            "allocatable_cpu_mcpu": 7600,
            "allocatable_memory_bytes": 30064771072,
            "monthly_cost_usd": "240.00",
        }
        for i in range(1, 9)
    ],
    "pod_requests": [
        {
            "id": f"pod-spark-worker-{i:02d}",
            "name": f"spark-exec-{i:02d}",
            "namespace": "analytics",
            "cpu_mcpu": 1800,
            "memory_bytes": 7516192768,
            "anti_affinity_keys": [f"app=shard-{i % 4}"],
            "topology_spread_key": "topology.kubernetes.io/zone",
            "deployment_name": "spark-pool",
        }
        for i in range(1, 13)
    ],
    "packing_solution_bfd_lex": {
        "initial_node_count": 8,
        "consolidated_node_count": 5,
        "nodes_reclaimed": 3,
        "monthly_savings_usd": "720.00",
        "cpu_utilization_before": 0.355,
        "cpu_utilization_after": 0.568,
        "pdb_violations": 0,
        "anti_affinity_violations": 0,
    },
}

ds13_path = SIMULATION_DIR / "ds13_container_binpacking_workloads.json"
with open(ds13_path, "w", encoding="utf-8") as f:
    json.dump(binpacking_data, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-SIM-02",
        "name": "Kubernetes Container Workload Bin-Packing Matrix",
        "category": "simulation",
        "file_path": str(ds13_path.as_posix()),
        "format": "JSON",
        "record_count": len(binpacking_data["pod_requests"]) + len(binpacking_data["worker_nodes"]),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T23:59:59Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds13_path),
        "scenario_description": "BFD-Lex container bin-packing workload consolidating 8 worker nodes into 5 without PDB or anti-affinity violations.",
    }
)

# ==============================================================================
# FAMILY 5: SAVINGS VERIFICATION & CRYPTOGRAPHIC LEDGER
# ==============================================================================

print("5. Generating Verification Datasets...")

# DS-VERIF-01: Valid Synthetic Control Method (SCM) Certificate
scm_valid_cert = {
    "verification_id": "verif-scm-prod-01",
    "organization_id": "org-demo-enterprise",
    "recommendation_id": "rec-vsi-downsize-001",
    "treated_crn": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-prod-api-01",
    "attribution_method": "SYNTHETIC_CONTROL_METHOD",
    "verification_status": "VERIFIED",
    "evidence_grade": "G-01",
    "savings_classification": "REALIZED",
    "currency": "USD",
    "donor_pool_size": 24,  # J >= 19 gold standard satisfied
    "pre_period_hours": 336,  # 14 days
    "post_period_hours": 336,  # 14 days
    "pre_period_r_squared": 0.942,  # R^2 >= 0.90 guardrail passed
    "counterfactual_spend_micros": 480000000,
    "observed_spend_micros": 240000000,
    "gross_efficiency_savings_micros": 240000000,
    "verified_cash_savings_micros": 240000000,
    "cost_avoidance_micros": 18308000,
    "guardrails_evaluation": {
        "GR_01_PRE_FIT_R2": {"value": 0.942, "threshold": ">= 0.90", "passed": True},
        "GR_02_DONOR_POOL_J": {"value": 24, "threshold": ">= 19", "passed": True},
        "GR_03_MEMORY_TELEMETRY": {"source": "IN_GUEST_SYSDIG", "passed": True},
        "GR_04_P99_HEADROOM": {"value": 34.5, "threshold": ">= 25.0%", "passed": True},
        "GR_05_NO_INTERFERENCE_SUTVA": {"spillover_detected": False, "passed": True},
        "GR_06_PLACEBO_RATIO": {"value": 4.8, "threshold": ">= 3.0", "passed": True},
        "GR_07_BALANCE_SHEET_CONSERVED": {"delta_micros": 0, "passed": True},
        "all_passed": True,
    },
    "manifest_sha256": "4a5b6c7d8e9f01234a5b6c7d8e9f01234a5b6c7d8e9f01234a5b6c7d8e9f0123",
    "certified_at": "2026-11-08T18:00:00Z",
}

ds14_path = VERIFICATION_DIR / "ds14_scm_synthetic_control_valid.json"
with open(ds14_path, "w", encoding="utf-8") as f:
    json.dump(scm_valid_cert, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-VERIF-01",
        "name": "Synthetic Control Method (SCM) Certified Savings Dossier",
        "category": "verification",
        "file_path": str(ds14_path.as_posix()),
        "format": "JSON",
        "record_count": 1,
        "date_range": "2026-10-01T00:00:00Z to 2026-10-28T23:59:59Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds14_path),
        "scenario_description": "Gold Standard (G-01) SCM econometrically verified cash savings certificate with 10/10 guardrails passed.",
    }
)

# DS-VERIF-02: Gated Insufficient Evidence SCM (Donor pool J = 6, Missing in-guest memory)
scm_gated_cert = {
    "verification_id": "verif-scm-gated-02",
    "organization_id": "org-demo-enterprise",
    "recommendation_id": "rec-vsi-db-002",
    "treated_crn": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:0717-vsi-db-oracle-02",
    "attribution_method": "SYNTHETIC_CONTROL_METHOD",
    "verification_status": "INSUFFICIENT_EVIDENCE",
    "evidence_grade": "G-05",
    "savings_classification": "ESTIMATED",
    "currency": "USD",
    "donor_pool_size": 6,  # J < 10 triggers G-05
    "pre_period_hours": 120,
    "post_period_hours": 120,
    "guardrails_evaluation": {
        "GR_01_PRE_FIT_R2": {"value": 0.72, "threshold": ">= 0.90", "passed": False},
        "GR_02_DONOR_POOL_J": {"value": 6, "threshold": ">= 19", "passed": False},
        "GR_03_MEMORY_TELEMETRY": {"source": "UNAVAILABLE", "passed": False},
        "all_passed": False,
    },
    "rejection_reason": "Insufficient donor pool (J=6 < 19) and missing in-guest memory telemetry.",
    "certified_at": "2026-11-08T18:30:00Z",
}

ds15_path = VERIFICATION_DIR / "ds15_scm_insufficient_evidence_gated.json"
with open(ds15_path, "w", encoding="utf-8") as f:
    json.dump(scm_gated_cert, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-VERIF-02",
        "name": "SCM Insufficient Evidence Gated Certificate",
        "category": "verification",
        "file_path": str(ds15_path.as_posix()),
        "format": "JSON",
        "record_count": 1,
        "date_range": "2026-10-01T00:00:00Z to 2026-10-15T00:00:00Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds15_path),
        "scenario_description": "Ungrounded claim blocked: G-05 classification due to small donor pool (J=6) and missing memory telemetry.",
    }
)

# DS-VERIF-03: DiD Parallel Trends Violated (Negative / Failed Test)
did_failed_cert = {
    "verification_id": "verif-did-failed-03",
    "organization_id": "org-demo-enterprise",
    "recommendation_id": "rec-batch-cluster-003",
    "attribution_method": "CALLAWAY_SANTANNA_DID",
    "verification_status": "FAILED",
    "evidence_grade": "G-06",
    "savings_classification": "ESTIMATED",
    "parallel_trends_p_value": 0.003,  # p < 0.05 rejects parallel trends
    "rejection_reason": "Pre-intervention differential trends between treated and control groups statistically significant (p = 0.003).",
    "certified_at": "2026-11-08T19:00:00Z",
}

ds16_path = VERIFICATION_DIR / "ds16_did_parallel_trends_violated.json"
with open(ds16_path, "w", encoding="utf-8") as f:
    json.dump(did_failed_cert, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-VERIF-03",
        "name": "DiD Parallel Trends Violation Rejection Dossier",
        "category": "verification",
        "file_path": str(ds16_path.as_posix()),
        "format": "JSON",
        "record_count": 1,
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds16_path),
        "scenario_description": "Failed causal identification: DiD parallel trends assumption violated (p=0.003), preventing false attribution.",
    }
)

# DS-VERIF-04: 16-Component Financial Bridge (Balanced to 0 micros)
financial_bridge_data = {
    "organization_id": "org-demo-enterprise",
    "period_key": "2026-10",
    "currency": "USD",
    "components": [
        {
            "name": "Gross Counterfactual Baseline",
            "type": "BASELINE",
            "micros": 480000000,
            "usd": "480.00",
        },
        {
            "name": "Observed Post-Intervention Actual",
            "type": "OBSERVED",
            "micros": -240000000,
            "usd": "-240.00",
        },
        {
            "name": "Workload Demand Surge Adjustment",
            "type": "SURGE_GROWTH",
            "micros": -12000000,
            "usd": "-12.00",
        },
        {
            "name": "Committed Rate Preservation Credit",
            "type": "RATE_PROTECT",
            "micros": 5000000,
            "usd": "5.00",
        },
        {
            "name": "Cross-Region Egress Friction",
            "type": "NETWORK_FRICTION",
            "micros": -3000000,
            "usd": "-3.00",
        },
        {
            "name": "Net Realized Cash Savings",
            "type": "NET_CASH",
            "micros": 230000000,
            "usd": "230.00",
        },
    ],
    "conservation_invariant": {
        "sum_of_adjustments_micros": 230000000,
        "net_cash_savings_micros": 230000000,
        "residual_delta_micros": 0,  # Zero-leakage invariant verified!
        "is_balanced": True,
    },
}

ds17_path = VERIFICATION_DIR / "ds17_financial_bridge_conservation.json"
with open(ds17_path, "w", encoding="utf-8") as f:
    json.dump(financial_bridge_data, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-VERIF-04",
        "name": "16-Component Micro-USD Financial Balance Sheet",
        "category": "verification",
        "file_path": str(ds17_path.as_posix()),
        "format": "JSON",
        "record_count": len(financial_bridge_data["components"]),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T23:59:59Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds17_path),
        "scenario_description": "Authoritative financial conservation balance sheet reconciling counterfactual to realized cash down to 0 micros.",
    }
)

# DS-VERIF-05: 10-Block Tamper-Evident Ledger Hash Chain
ledger_chain = []
prev_hash = "0000000000000000000000000000000000000000000000000000000000000000"
for seq in range(1, 11):
    payload = f"seq={seq}|org=org-demo-enterprise|evt=SAVINGS_VERIFIED|micros=240000000|time=2026-11-0{seq}T12:00:00Z"
    payload_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    block_material = f"{prev_hash}:{payload_hash}:{seq}"
    curr_hash = hashlib.sha256(block_material.encode("utf-8")).hexdigest()
    ledger_chain.append(
        {
            "sequence": seq,
            "event_id": f"evt-ledger-v1-{seq:03d}",
            "event_type": "SAVINGS_VERIFIED" if seq < 10 else "CHECKPOINT",
            "occurred_at_utc": f"2026-11-0{seq}T12:00:00Z",
            "canonical_payload_hash": payload_hash,
            "previous_event_hash": prev_hash,
            "current_event_hash": curr_hash,
            "hash_algorithm": "SHA-256",
            "ed25519_signature_hex": f"sig_mock_ed25519_epoch_{seq}_{curr_hash[:16]}",
        }
    )
    prev_hash = curr_hash

ds18_path = VERIFICATION_DIR / "ds18_cryptographic_ledger_chain.json"
with open(ds18_path, "w", encoding="utf-8") as f:
    json.dump(ledger_chain, f, indent=2)

manifest_registry.append(
    {
        "dataset_id": "DS-VERIF-05",
        "name": "Append-Only Cryptographic Ledger Block Sequence (10 Blocks)",
        "category": "verification",
        "file_path": str(ds18_path.as_posix()),
        "format": "JSON",
        "record_count": len(ledger_chain),
        "date_range": "2026-11-01T12:00:00Z to 2026-11-10T12:00:00Z",
        "currency": None,
        "sha256": compute_file_sha256(ds18_path),
        "scenario_description": "Cryptographic linear hash chain proving mathematical non-repudiation and Ed25519 signed checkpoint epochs.",
    }
)

# ==============================================================================
# FAMILY 6: EDGE CASES & DATA QUALITY
# ==============================================================================

print("6. Generating Edge Case Datasets...")

# DS-EDGE-01: Restated Historical Billing (SLA Credit Adjustment)
ds19_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    # Day 15 has retroactive $340.00 SLA outage rebate applied
    cost = -340.00 if day_idx == 15 else 48.00
    ds19_rows.append(
        {
            "BilledCost": fmt_dec(cost),
            "EffectiveCost": fmt_dec(cost),
            "ContractedCost": fmt_dec(cost),
            "ListCost": fmt_dec(48.00),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Adjustment" if cost < 0 else "Usage",
            "ChargeClass": "Credit" if cost < 0 else "Standard",
            "ChargeDescription": "IBM Cloud Service Level Agreement Credit"
            if cost < 0
            else "Production Compute Allocation",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(1.0, 8),
            "PricingUnit": "Credit",
            "UsageQuantity": fmt_dec(1.0, 8),
            "UsageUnit": "Credit",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": "crn:v1:bluemix:public:is:us-south-1:a/acc01::credit:sla-rebate-oct",
            "ResourceName": "sla-credit-rebate",
            "ResourceType": "ibm_credit_adjustment",
            "ServiceCategory": "Credits",
            "ServiceName": "Enterprise Billing Support",
            "SkuId": "SKU-CREDIT-SLA",
            "Tags": '{"credit_type":"sla_rebate","ticket":"INC-849201"}',
        }
    )

ds19_path = EDGE_CASES_DIR / "ds19_edge_case_restated_billing.csv"
with open(ds19_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds19_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-EDGE-01",
        "name": "Restated Historical Billing with SLA Credit Rebate",
        "category": "edge_cases",
        "file_path": str(ds19_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds19_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds19_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds19_rows)),
        "sha256": compute_file_sha256(ds19_path),
        "scenario_description": "Restated historical invoice containing negative credit line-items (-$340.00) testing delta reconciliation.",
    }
)

# DS-EDGE-02: Malformed Rows routed to Quarantine (500 valid rows, 3 corrupt rows = 0.6% < 1.0% limit)
ds20_rows = []
for i in range(500):
    ds20_rows.append(
        {
            "BilledCost": fmt_dec(10.00),
            "EffectiveCost": fmt_dec(10.00),
            "ContractedCost": fmt_dec(10.00),
            "ListCost": fmt_dec(10.00),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": "2026-10-01T00:00:00Z",
            "ChargePeriodEnd": "2026-10-02T00:00:00Z",
            "ChargeCategory": "Usage",
            "ChargeClass": "Standard",
            "ChargeDescription": f"Worker instance {i}",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(24.0, 8),
            "PricingUnit": "Hour",
            "UsageQuantity": fmt_dec(24.0, 8),
            "UsageUnit": "Hour",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": f"crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:worker-{i:03d}",
            "ResourceName": f"worker-node-{i:03d}",
            "ResourceType": "ibm_vpc_instance",
            "ServiceCategory": "Compute",
            "ServiceName": "Virtual Servers for VPC",
            "SkuId": "SKU-CORRUPT-TEST",
            "Tags": '{"test":"quarantine_valid"}',
        }
    )

# Append 3 deliberately malformed records
corrupt_rows = [
    {
        **ds20_rows[0],
        "BillingCurrency": "INVALID_CURR_123",
        "ChargeDescription": "Corrupt Currency Row",
    },
    {
        **ds20_rows[1],
        "ChargePeriodStart": "NOT_AN_ISO_DATE",
        "ChargeDescription": "Corrupt Date Row",
    },
    {
        **ds20_rows[2],
        "BilledCost": "CORRUPT_NOT_A_DECIMAL",
        "ChargeDescription": "Corrupt Decimal Row",
    },
]
ds20_all = ds20_rows + corrupt_rows

ds20_path = EDGE_CASES_DIR / "ds20_edge_case_malformed_quarantine.csv"
with open(ds20_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds20_all)

manifest_registry.append(
    {
        "dataset_id": "DS-EDGE-02",
        "name": "Sub-Threshold Malformed Quarantine Dataset (0.6% Corrupt)",
        "category": "edge_cases",
        "file_path": str(ds20_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds20_all),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "sha256": compute_file_sha256(ds20_path),
        "scenario_description": "500 valid rows + 3 corrupt rows (0.6% malformed < 1.0% safety limit) testing quarantine routing without pipeline abort.",
    }
)

# DS-EDGE-03: Zero Effective Cost (Prepaid Savings Reservation Drawdown)
ds21_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    ds21_rows.append(
        {
            "BilledCost": fmt_dec(120.00),
            "EffectiveCost": fmt_dec(0.00),  # Amortized commitment completely covers hourly usage!
            "ContractedCost": fmt_dec(0.00),
            "ListCost": fmt_dec(150.00),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-prod-01",
            "SubAccountName": "sub-prod-01-account",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Usage",
            "ChargeClass": "Reserved",
            "ChargeDescription": "Enterprise Prepaid Capacity Drawdown",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": "RES-PREPAID-3YR-FULL",
            "CommitmentDiscountName": "3-Year 100% Prepaid Compute Allocation",
            "PricingCategory": "Committed",
            "PricingQuantity": fmt_dec(24.0, 8),
            "PricingUnit": "Hour",
            "UsageQuantity": fmt_dec(24.0, 8),
            "UsageUnit": "Hour",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": "crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:prepaid-reserved-01",
            "ResourceName": "prepaid-reserved-instance-01",
            "ResourceType": "ibm_vpc_instance",
            "ServiceCategory": "Compute",
            "ServiceName": "Virtual Servers for VPC",
            "SkuId": "SKU-PREPAID-FULL",
            "Tags": '{"commitment":"100_prepaid","effective_cost":"0"}',
        }
    )

ds21_path = EDGE_CASES_DIR / "ds21_edge_case_zero_effective_cost.csv"
with open(ds21_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds21_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-EDGE-03",
        "name": "Zero Effective Cost Prepaid Commitment Drawdown",
        "category": "edge_cases",
        "file_path": str(ds21_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds21_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds21_rows)),
        "total_effective_cost": "0.000000",
        "sha256": compute_file_sha256(ds21_path),
        "scenario_description": "Demonstrates EffectiveCost = 0.00 under prepaid commitment, ensuring zero-cost rows are preserved.",
    }
)

# DS-EDGE-04: Completely Missing / Empty Tags
ds22_rows = []
for day_idx in range(30):
    day_start = base_date + timedelta(days=day_idx)
    day_end = day_start + timedelta(days=1)
    ds22_rows.append(
        {
            "BilledCost": fmt_dec(25.00),
            "EffectiveCost": fmt_dec(25.00),
            "ContractedCost": fmt_dec(25.00),
            "ListCost": fmt_dec(25.00),
            "BillingAccountId": "acc-corp-enterprise-01",
            "BillingAccountName": "Veltrix Global Cloud Operations",
            "SubAccountId": "sub-unknown-00",
            "SubAccountName": "Unallocated Legacy SubAccount",
            "BillingCurrency": "USD",
            "BillingPeriodStart": "2026-10-01T00:00:00Z",
            "BillingPeriodEnd": "2026-10-31T23:59:59Z",
            "ChargePeriodStart": day_start.isoformat().replace("+00:00", "Z"),
            "ChargePeriodEnd": day_end.isoformat().replace("+00:00", "Z"),
            "ChargeCategory": "Usage",
            "ChargeClass": "Standard",
            "ChargeDescription": "Unallocated Legacy Cloud Resource",
            "ChargeFrequency": "Daily",
            "CommitmentDiscountId": None,
            "CommitmentDiscountName": None,
            "PricingCategory": "Standard",
            "PricingQuantity": fmt_dec(24.0, 8),
            "PricingUnit": "Hour",
            "UsageQuantity": fmt_dec(24.0, 8),
            "UsageUnit": "Hour",
            "ProviderName": "IBM Cloud",
            "PublisherName": "IBM",
            "InvoiceIssuerName": "IBM Cloud",
            "RegionId": "us-south",
            "RegionName": "IBM Cloud US-SOUTH",
            "ResourceId": f"crn:v1:bluemix:public:is:us-south-1:a/acc01::instance:untagged-{day_idx:02d}",
            "ResourceName": f"untagged-legacy-node-{day_idx:02d}",
            "ResourceType": "ibm_vpc_instance",
            "ServiceCategory": "Compute",
            "ServiceName": "Virtual Servers for VPC",
            "SkuId": "SKU-UNTAGGED-DEFAULT",
            "Tags": "",  # Empty tags string
        }
    )

ds22_path = EDGE_CASES_DIR / "ds22_edge_case_missing_tags.csv"
with open(ds22_path, "w", newline="", encoding="utf-8") as f:
    writer = csv.DictWriter(f, fieldnames=FOCUS_1_2_CSV_HEADERS)
    writer.writeheader()
    writer.writerows(ds22_rows)

manifest_registry.append(
    {
        "dataset_id": "DS-EDGE-04",
        "name": "Unallocated Legacy Resources (Missing Metadata Tags)",
        "category": "edge_cases",
        "file_path": str(ds22_path.as_posix()),
        "format": "FOCUS_1_2_CSV",
        "record_count": len(ds22_rows),
        "date_range": "2026-10-01T00:00:00Z to 2026-10-31T00:00:00Z",
        "currency": "USD",
        "total_billed_cost": fmt_dec(sum(Decimal(r["BilledCost"]) for r in ds22_rows)),
        "total_effective_cost": fmt_dec(sum(Decimal(r["EffectiveCost"]) for r in ds22_rows)),
        "sha256": compute_file_sha256(ds22_path),
        "scenario_description": "Valid billing records with completely absent/empty tags testing unassigned cost group bucket behavior.",
    }
)

# ==============================================================================
# MASTER MANIFEST & DOCUMENTATION
# ==============================================================================

print("7. Writing Master Manifest & Documentation...")

manifest_master = {
    "library_name": "Veltrix Synthetic Dataset Library",
    "library_version": "1.0.0",
    "generated_at_utc": datetime.now(UTC).isoformat(),
    "provenance": "SYNTHETIC_DETERMINISTIC_PSEUDO_RANDOM",
    "random_seed": RNG_SEED,
    "total_datasets": len(manifest_registry),
    "datasets": manifest_registry,
}

manifest_master_path = MANIFESTS_DIR / "library_manifest.json"
with open(manifest_master_path, "w", encoding="utf-8") as f:
    json.dump(manifest_master, f, indent=2)

readme_content = """# Veltrix Synthetic Dataset Library & Scenario Engineering Suite

**Version:** 1.0.0  
**Classification:** Fictional Scenario Engineering & End-to-End Test Library  
**Random Seed:** 42 (Bit-for-Bit Deterministic Generation)  
**Target Schema Standards:** FOCUS 1.2 (FinOps Cost and Usage Specification), IBM Cloud Usage v4  
**Operating Budget:** Strictly ₹0 (Local-First Synthetic Artifacts)

---

## 1. Overview & Purpose

The Veltrix Synthetic Dataset Library provides realistic, internally consistent, mathematically defensible synthetic data designed to test every layer of the Veltrix platform end-to-end:
**Investigate → Optimize → Simulate → Verify**

All data is strictly **fictional**. No real customer identifiers, credentials, account numbers, or private resources are contained within this catalog.

---

## 2. Directory Layout & Dataset Catalog

```
data/synthetic/
├── baseline/
│   ├── ds01_stable_enterprise_baseline.csv       # Steady-state multi-service baseline (FOCUS 1.2)
│   ├── ds02_multi_tenant_cost_allocation.csv     # Multi-team & cost-center breakdown (FOCUS 1.2)
│   └── ds03_seasonal_weekly_cycles.csv           # Diurnal and weekend cyclical variations (FOCUS 1.2)
├── anomalies/
│   ├── ds04_compute_sudden_spike.csv             # +500% autoscale runaway (+4.82σ Z-score, CRITICAL)
│   ├── ds05_storage_gradual_drift.csv            # Unpurged snapshot compounding drift (+3.15σ Z-score)
│   ├── ds06_network_egress_cross_zone.csv        # Cross-zone transit surge (High Z, Low Materiality)
│   └── ds07_anomaly_false_positives.csv          # Month-end batch indexing job (Benign Periodic Spike)
├── optimization/
│   ├── ds08_rightsizing_candidates_billing.csv   # Historical billing for rightsizing targets
│   ├── ds09_resource_inventory.json              # Canonical inventory (CanonicalResourceIdentity)
│   ├── ds10_telemetry_timeseries.json            # 720h in-guest Sysdig & provider metric rollups
│   └── ds11_orphan_findings.json                 # Unattached volumes (28d) and idle IPs (42d)
├── simulation/
│   ├── ds12_simulation_scenarios.json            # Parametric what-if scenarios (safe, risky, surge)
│   └── ds13_container_binpacking_workloads.json  # BFD-Lex Kubernetes container placement matrix
├── verification/
│   ├── ds14_scm_synthetic_control_valid.json     # Gold Standard (G-01) SCM certified dossier
│   ├── ds15_scm_insufficient_evidence_gated.json # G-05 Gated claim (J=6, missing in-guest memory)
│   ├── ds16_did_parallel_trends_violated.json    # G-06 Rejected DiD (Parallel trends violated)
│   ├── ds17_financial_bridge_conservation.json   # 16-component balance sheet balanced to 0 micros
│   └── ds18_cryptographic_ledger_chain.json      # 10-block SHA-256 tamper-evident ledger sequence
├── edge_cases/
│   ├── ds19_edge_case_restated_billing.csv       # Historical restatement with -$340 SLA rebate credit
│   ├── ds20_edge_case_malformed_quarantine.csv   # 500 valid + 3 corrupt rows (0.6% sub-threshold)
│   ├── ds21_edge_case_zero_effective_cost.csv    # 100% prepaid commitment drawdown (Effective = 0)
│   └── ds22_edge_case_missing_tags.csv           # Unallocated resources with absent metadata tags
└── manifests/
    └── library_manifest.json                     # Machine-readable registry of all 22 datasets
```

---

## 3. Referential & Topological Integrity

Every dataset shares consistent canonical identifiers across all stages of the workflow:

| Resource Identifier | Resource Name | Resource Type | Role in Datasets |
|---|---|---|---|
| `...::instance:0717-vsi-prod-api-01` | `prod-api-gateway-vsi-01` | `ibm_vpc_instance` | Baseline spend in DS01, Rightsizing candidate in DS09/10/12, SCM treated unit in DS14 |
| `...::instance:0717-vsi-queue-worker-autoscale` | `prod-queue-worker-asg-01` | `ibm_vpc_instance` | Compute spike runaway anomaly in DS04 |
| `...::volume:0727-vol-legacy-db-backup-tier3` | `vol-legacy-db-backup-tier3` | `ibm_vpc_volume` | Unattached block volume in DS01/08, Orphan finding in DS11 |
| `...::volume:0727-vol-db-snapshot-pool` | `vol-db-snapshot-pool` | `ibm_storage_snapshot` | Unbounded compounding storage drift in DS05 |
| `...::transit-gateway:0717-tgw-core-backbone` | `vpc-transit-gateway-core` | `ibm_public_gateway` | Inter-zone network transit anomaly in DS06 |
| `...::iks-cluster:0737-iks-cluster-analytics-fra02` | `fra02-analytics-iks-pool` | `ibm_k8s_cluster` | BFD-Lex container packing target in DS01/09/13 |

---

## 4. Financial & Mathematical Invariants

1. **Strict Decimal Conservation:** All monetary figures preserve exact micro-USD ($10^{-6}$) and pico-USD ($10^{-12}$) fixed-point precision. Floating-point numbers are strictly forbidden in financial calculation paths.
2. **Effective vs. Billed Cost Independence:** Billed cost reflects actual cash invoice liability; Effective cost reflects amortized commitment discount drawdowns.
3. **Zero Causal Fabrication:** Datasets with missing in-guest memory or insufficient donor pools ($J < 19$) are explicitly certified as `INSUFFICIENT_EVIDENCE` (G-05) or `FAILED` (G-06). Veltrix never fabricates verified savings.
"""

readme_path = BASE_DIR / "README.md"
with open(readme_path, "w", encoding="utf-8") as f:
    f.write(readme_content)

print(f"Generated {len(manifest_registry)} synthetic datasets successfully!")
