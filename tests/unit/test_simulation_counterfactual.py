"""Unit tests for Deterministic Counterfactual Resource Simulator (VELTRIX-SPEC-RES-05)."""

from __future__ import annotations

from decimal import Decimal

from veltrix_daemon.simulation.counterfactual import (
    SATURATION_PROBABILITY_UNAVAILABLE,
    CounterfactualSimulator,
)
from veltrix_daemon.simulation.models import SimulationScenarioType


def test_counterfactual_safe_downsize() -> None:
    """Test standard instance downsize projection with safe headroom."""
    # 8 cores, 32 GiB down to 4 cores, 16 GiB
    # Observations: CPU 25% (2 cores), RAM 25% (8 GiB)
    cpu_obs = [0.25] * 100
    ram_obs = [0.25] * 100

    result = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res_test_vm",
        current_vcpus=8.0,
        current_ram_gib=32.0,
        proposed_vcpus=4.0,
        proposed_ram_gib=16.0,
        observed_cpu_utilization=cpu_obs,
        observed_ram_utilization=ram_obs,
        current_monthly_cost=Decimal("256.96"),
        proposed_monthly_cost=Decimal("128.48"),
    )

    # Simulated: 2 cores / 4 cores = 50% CPU. 8 GiB / 16 GiB = 50% RAM.
    assert result.simulated_peak == 0.50
    assert result.projected_headroom == 0.50
    assert result.oom_violation is False
    assert result.is_safe is True
    assert result.financial_impact_monthly_usd == "128.48"
    assert len(result.sha256_manifest) == 64


def test_counterfactual_oom_violation_detection() -> None:
    """Test memory working set invariant rejecting candidates triggering OOM."""
    # 8 cores, 32 GiB down to 4 cores, 16 GiB
    # Observations: RAM peak at 60% of 32 GiB = 19.2 GiB.
    # 19.2 GiB on 16 GiB proposed capacity -> 120% RAM -> OOM VIOLATION!
    cpu_obs = [0.10] * 50
    ram_obs = [0.60] * 50

    result = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res_oom_vm",
        current_vcpus=8.0,
        current_ram_gib=32.0,
        proposed_vcpus=4.0,
        proposed_ram_gib=16.0,
        observed_cpu_utilization=cpu_obs,
        observed_ram_utilization=ram_obs,
    )

    assert result.oom_violation is True
    assert result.is_safe is False
    assert result.simulated_peak > 1.0


def test_counterfactual_demand_surge_multiplier() -> None:
    """Test demand surge scalar multiplier (SIM-12)."""
    cpu_obs = [0.30] * 50
    ram_obs = [0.30] * 50

    # Surge multiplier lambda = 2.0
    result = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res_surge_vm",
        current_vcpus=4.0,
        current_ram_gib=16.0,
        proposed_vcpus=4.0,
        proposed_ram_gib=16.0,
        observed_cpu_utilization=cpu_obs,
        observed_ram_utilization=ram_obs,
        scenario_type=SimulationScenarioType.SIM_12_DEMAND_SURGE,
        surge_multiplier=2.0,
    )

    # 30% * 2.0 = 60% simulated utilization
    assert result.simulated_peak == 0.60
    assert result.scenario_code == "SIM-12"


def test_counterfactual_saturation_probability_gate() -> None:
    """Test sample size gate for saturation probability calculation.

    If N < 2016 intervals (less than 7 continuous days), returns SATURATION_PROBABILITY_UNAVAILABLE.
    If N >= 2016 intervals, returns numerical probability.
    """
    # Case A: N = 500 (< 2016)
    res_small = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res_gate_vm",
        current_vcpus=4.0,
        current_ram_gib=16.0,
        proposed_vcpus=4.0,
        proposed_ram_gib=16.0,
        observed_cpu_utilization=[0.50] * 500,
        observed_ram_utilization=[0.50] * 500,
    )
    assert res_small.saturation_probability == SATURATION_PROBABILITY_UNAVAILABLE

    # Case B: N = 2050 (>= 2016)
    res_large = CounterfactualSimulator.simulate_compute_instance(
        resource_id="res_gate_vm",
        current_vcpus=4.0,
        current_ram_gib=16.0,
        proposed_vcpus=4.0,
        proposed_ram_gib=16.0,
        observed_cpu_utilization=[0.50] * 2050,
        observed_ram_utilization=[0.50] * 2050,
    )
    assert isinstance(res_large.saturation_probability, float)
    assert res_large.saturation_probability == 0.0
