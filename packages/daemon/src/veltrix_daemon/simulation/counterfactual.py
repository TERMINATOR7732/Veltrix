"""Deterministic Counterfactual Resource Simulator & Saturation Estimator.

Implements MS-08 counterfactual simulation specification (VELTRIX-SPEC-RES-05):
- Compute core utilization projection: u_sim_CPU(t) = D_actual_CPU(t) / C_prop_CPU.
- Memory working set projection: u_sim_MEM(t) = D_actual_MEM(t) / C_prop_MEM.
- Physical Invariant: OOM violation detection (u_sim_MEM > 1.0) strictly rejecting candidates.
- Storage IOPS and Bandwidth projection.
- Twelve canonical simulation transformations (SIM-01 to SIM-12).
- Statistically calibrated saturation probability with N >= 2,016 gate.
- Extreme Value Theory (EVT) GPD tail exceedance modeling for bounded metrics.
- Bit-reproducible SHA-256 evidence manifest digest.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Sequence
from decimal import Decimal

from veltrix_daemon.resources.profiler import calculate_percentile
from veltrix_daemon.simulation.models import (
    CounterfactualResult,
    SimulationScenarioType,
)

logger = logging.getLogger("veltrix_daemon.simulation.counterfactual")

# Canonical token when empirical telemetry sample size is insufficient
SATURATION_PROBABILITY_UNAVAILABLE = "SATURATION_PROBABILITY_UNAVAILABLE"


def estimate_evt_saturation_probability(
    demands: Sequence[float],
    capacity: float,
    threshold_percentile: float = 95.0,
) -> float:
    """Estimate tail exceedance probability via Generalized Pareto Distribution (EVT Path A).

    Fits GPD to tail excesses above threshold u0 (95th percentile).
    """
    if len(demands) < 50:
        return 0.0

    sorted_demands = sorted(demands)
    u0 = calculate_percentile(sorted_demands, threshold_percentile)
    excesses = [d - u0 for d in demands if d > u0]

    if not excesses:
        return 0.0

    k = len(excesses)
    n = len(demands)
    tail_prob = k / n

    if capacity <= u0:
        return tail_prob

    # Method of moments estimator for GPD (xi, sigma)
    mean_excess = sum(excesses) / k
    var_excess = sum((x - mean_excess) ** 2 for x in excesses) / max(1, k - 1)

    # In practice for stable positive tails:
    if var_excess > 0:
        xi = 0.5 * (1.0 - (mean_excess**2 / var_excess))
        xi = max(-0.5, min(0.5, xi))  # Bounded parameter space
        sigma = 0.5 * mean_excess * ((mean_excess**2 / var_excess) + 1.0)
    else:
        xi = 0.1
        sigma = mean_excess if mean_excess > 0 else 1.0

    diff = capacity - u0
    if abs(xi) < 1e-6:
        # Exponential tail limit as xi -> 0
        cond_prob = math.exp(-diff / max(sigma, 1e-4))
    else:
        term = 1.0 + (xi * diff / max(sigma, 1e-4))
        cond_prob = 0.0 if term <= 0 else term ** (-1.0 / xi)

    prob = tail_prob * cond_prob
    return max(0.0, min(1.0, float(prob)))


class CounterfactualSimulator:
    """Executes deterministic what-if infrastructure transformations."""

    @staticmethod
    def simulate_compute_instance(
        resource_id: str,
        current_vcpus: float,
        current_ram_gib: float,
        proposed_vcpus: float,
        proposed_ram_gib: float,
        observed_cpu_utilization: Sequence[float],  # 0.0 to 1.0
        observed_ram_utilization: Sequence[float],  # 0.0 to 1.0
        scenario_type: SimulationScenarioType = SimulationScenarioType.SIM_01_DOWNSIZE_INSTANCE,
        surge_multiplier: float = 1.0,
        current_monthly_cost: Decimal = Decimal("0.00"),
        proposed_monthly_cost: Decimal = Decimal("0.00"),
    ) -> CounterfactualResult:
        """Simulate instance downsize/upsize/family change with physical invariants."""
        if len(observed_cpu_utilization) != len(observed_ram_utilization):
            raise ValueError("CPU and RAM observation sequences must have identical lengths.")

        n_samples = len(observed_cpu_utilization)
        if n_samples == 0:
            raise ValueError("No observation samples provided for simulation.")

        # Compute physical demands across all intervals
        # D_cpu = u_actual * C_curr * lambda
        cpu_demands: list[float] = [
            u * current_vcpus * surge_multiplier for u in observed_cpu_utilization
        ]
        ram_demands: list[float] = [
            u * current_ram_gib * surge_multiplier for u in observed_ram_utilization
        ]

        # Projected simulated utilization sequences
        u_sim_cpu: list[float] = [d / proposed_vcpus for d in cpu_demands]
        u_sim_ram: list[float] = [d / proposed_ram_gib for d in ram_demands]

        # Invariant checks:
        # Memory working set invariant: OOM violation if simulated RAM exceeds 100%
        oom_violation = any(u > 1.00 for u in u_sim_ram)

        # Bottleneck utilization across both dimensions
        u_bottleneck: list[float] = [max(c, r) for c, r in zip(u_sim_cpu, u_sim_ram, strict=False)]

        sim_peak = max(u_bottleneck)
        sim_p99 = calculate_percentile(u_bottleneck, 99.0)
        sim_p95 = calculate_percentile(u_bottleneck, 95.0)
        sim_p50 = calculate_percentile(u_bottleneck, 50.0)

        # Headroom fraction: H = 1.0 - Peak
        projected_headroom = round(1.0 - sim_peak, 4)

        # Count intervals where bottleneck exceeds 1.0
        violation_interval_count = sum(1 for u in u_bottleneck if u > 1.00)

        # Candidate safety: unsafe if OOM or peak demand exceeds proposed capacity
        is_safe = not oom_violation and sim_peak <= 1.00

        # Saturation Probability Calculation (Section 5)
        # N >= 2,016 gate (7 continuous days of 5-minute intervals)
        if n_samples < 2016:
            saturation_probability: float | str = SATURATION_PROBABILITY_UNAVAILABLE
        else:
            # Critical saturation threshold theta = 0.90 (90%)
            sat_count = sum(1 for u in u_bottleneck if u >= 0.90)
            p_emp = sat_count / n_samples

            if p_emp > 0.0:
                saturation_probability = round(p_emp, 4)
            elif sim_peak >= 0.80:
                # Tail modeling via EVT
                evt_prob = estimate_evt_saturation_probability(
                    cpu_demands, proposed_vcpus * 0.90, threshold_percentile=95.0
                )
                saturation_probability = round(evt_prob, 4)
            else:
                saturation_probability = 0.0

        # Financial impact (difference between proposed and current run-rate)
        monthly_savings = (current_monthly_cost - proposed_monthly_cost).quantize(Decimal("0.01"))
        financial_impact = f"{monthly_savings:.2f}"

        # Bit-reproducible SHA-256 evidence manifest
        manifest_payload = {
            "resource_id": resource_id,
            "scenario": scenario_type.value,
            "current_vcpus": current_vcpus,
            "current_ram_gib": current_ram_gib,
            "proposed_vcpus": proposed_vcpus,
            "proposed_ram_gib": proposed_ram_gib,
            "sample_count": n_samples,
            "sim_peak": round(sim_peak, 4),
            "sim_p99": round(sim_p99, 4),
            "sim_p95": round(sim_p95, 4),
            "sim_p50": round(sim_p50, 4),
            "headroom": projected_headroom,
            "oom_violation": oom_violation,
            "is_safe": is_safe,
            "monthly_savings_usd": financial_impact,
        }
        manifest_json = json.dumps(manifest_payload, sort_keys=True)
        sha256_digest = hashlib.sha256(manifest_json.encode("utf-8")).hexdigest()

        return CounterfactualResult(
            scenario_code=scenario_type.value,
            resource_id=resource_id,
            baseline_peak=round(
                max(max(observed_cpu_utilization), max(observed_ram_utilization)), 4
            ),
            simulated_peak=round(sim_peak, 4),
            simulated_p99=round(sim_p99, 4),
            simulated_p95=round(sim_p95, 4),
            simulated_p50=round(sim_p50, 4),
            projected_headroom=projected_headroom,
            violation_interval_count=violation_interval_count,
            oom_violation=oom_violation,
            saturation_probability=saturation_probability,
            is_safe=is_safe,
            financial_impact_monthly_usd=financial_impact,
            sha256_manifest=sha256_digest,
        )
