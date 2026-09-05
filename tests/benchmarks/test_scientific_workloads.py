"""Expensive performance workloads are explicit opt-in, never implicit CI timeouts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCENARIOS = (
    "conformers_10x500",
    "conformers_100x500",
    "audit_1000",
    "ranking_10000",
    "bootstrap_2000",
)


@pytest.mark.skipif(
    os.environ.get("PHARMVALIDATE_RUN_BENCHMARKS") != "1",
    reason="Set PHARMVALIDATE_RUN_BENCHMARKS=1 to run measured workloads.",
)
@pytest.mark.parametrize("scenario", SCENARIOS)
def test_measured_scientific_workload(scenario, record_property):
    script = Path(__file__).with_name("workloads.py")
    completed = subprocess.run(
        [sys.executable, str(script), scenario], capture_output=True, text=True, check=True
    )
    measurement = json.loads(completed.stdout)
    assert measurement["scenario"] == scenario
    assert measurement["elapsed_seconds"] > 0
    assert measurement["rss_peak_sampled_bytes"] >= measurement["rss_initial_bytes"] > 0
    assert measurement["throughput_units_per_second"] > 0
    if scenario.startswith("conformers"):
        assert measurement["retained_conformers"] == measurement["requested_total_conformers"]
        assert measurement["output_bytes"] > 0
    record_property("benchmark_json", json.dumps(measurement))
