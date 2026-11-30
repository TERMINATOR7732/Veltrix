"""Automated regression test verifying Counterfactual Simulation correctness.

Verifies:
1. Varying proposed vCPUs changes simulated peak and headroom.
2. Varying surge multiplier increases demand and reduces headroom.
3. Varying baseline/proposed costs changes monthly financial savings.
4. Working set memory violations (OOM) strictly reject candidates.
"""

from __future__ import annotations

from decimal import Decimal

from veltrix_daemon.simulation.counterfactual import CounterfactualSimulator
from veltrix_daemon.simulation.models import SimulationScenarioType


def test_simulation_vcpus_sensitivity() -> None:
    """Verifies that downsizing compute produces different peak and headroom."""
    obs_cpu = [0.20, 0.25, 0.30, 0.35, 0.40]
    obs_ram = [0.30, 0.35, 0.40, 0.45, 0.50]

    res_8 = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res-01",
        current_vcpus=16.0,
        current_ram_gib=64.0,
        proposed_vcpus=8.0,
        proposed_ram_gib=32.0,
        observed_cpu_utilization=obs_cpu,
        observed_ram_utilization=obs_ram,
        scenario_type=SimulationScenarioType.SIM_01_DOWNSIZE_INSTANCE,
        surge_multiplier=1.0,
        current_monthly_cost=Decimal("480.00"),
        proposed_monthly_cost=Decimal("240.00"),
    )

    res_4 = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res-01",
        current_vcpus=16.0,
        current_ram_gib=64.0,
        proposed_vcpus=4.0,
        proposed_ram_gib=32.0,
        observed_cpu_utilization=obs_cpu,
        observed_ram_utilization=obs_ram,
        scenario_type=SimulationScenarioType.SIM_01_DOWNSIZE_INSTANCE,
        surge_multiplier=1.0,
        current_monthly_cost=Decimal("480.00"),
        proposed_monthly_cost=Decimal("160.00"),
    )

    # Peak demand is 0.40 * 16 = 6.4 vCPUs.
    # On 8 vCPUs: 6.4 / 8 = 0.80 (80% peak utilization, 20% headroom).
    # On 4 vCPUs: 6.4 / 4 = 1.60 (160% peak utilization, violation, negative headroom).
    assert res_8.simulated_peak > 0.5
    assert res_4.simulated_peak > res_8.simulated_peak
    assert res_8.projected_headroom > res_4.projected_headroom
    assert res_8.is_safe is True
    assert res_4.is_safe is False
    assert res_4.violation_interval_count > 0
    assert res_8.financial_impact_monthly_usd == "240.00"
    assert res_4.financial_impact_monthly_usd == "320.00"


def test_simulation_surge_multiplier_sensitivity() -> None:
    """Verifies that surge multiplier scales demand and compresses headroom."""
    obs_cpu = [0.20, 0.25, 0.30]
    obs_ram = [0.30, 0.35, 0.40]

    res_normal = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res-02",
        current_vcpus=16.0,
        current_ram_gib=64.0,
        proposed_vcpus=8.0,
        proposed_ram_gib=32.0,
        observed_cpu_utilization=obs_cpu,
        observed_ram_utilization=obs_ram,
        surge_multiplier=1.0,
        current_monthly_cost=Decimal("480.00"),
        proposed_monthly_cost=Decimal("240.00"),
    )

    res_surge = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res-02",
        current_vcpus=16.0,
        current_ram_gib=64.0,
        proposed_vcpus=8.0,
        proposed_ram_gib=32.0,
        observed_cpu_utilization=obs_cpu,
        observed_ram_utilization=obs_ram,
        surge_multiplier=1.5,
        current_monthly_cost=Decimal("480.00"),
        proposed_monthly_cost=Decimal("240.00"),
    )

    assert res_surge.simulated_peak > res_normal.simulated_peak
    assert res_surge.projected_headroom < res_normal.projected_headroom


def test_simulation_oom_memory_invariant() -> None:
    """Verifies physical memory invariant: OOM violation if simulated RAM exceeds 100%."""
    obs_cpu = [0.10]
    obs_ram = [0.80]  # 80% of 64 GiB = 51.2 GiB

    res = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res-03",
        current_vcpus=16.0,
        current_ram_gib=64.0,
        proposed_vcpus=8.0,
        proposed_ram_gib=32.0,  # 32 GiB proposed < 51.2 GiB actual -> OOM violation
        observed_cpu_utilization=obs_cpu,
        observed_ram_utilization=obs_ram,
        surge_multiplier=1.0,
        current_monthly_cost=Decimal("480.00"),
        proposed_monthly_cost=Decimal("240.00"),
    )

    assert res.oom_violation is True
    assert res.is_safe is False
