"""Opt-in isolated-process scientific benchmarks; JSON measurements on stdout."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import random
import threading
import time
import tracemalloc
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

SCENARIOS = (
    "conformers_10x500",
    "conformers_100x500",
    "audit_1000",
    "ranking_10000",
    "bootstrap_2000",
)


def _rss_bytes():
    if os.name == "nt":

        class Counters(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + [
                (name, ctypes.c_size_t)
                for name in (
                    "PeakWorkingSetSize",
                    "WorkingSetSize",
                    "QuotaPeakPagedPoolUsage",
                    "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage",
                    "QuotaNonPagedPoolUsage",
                    "PagefileUsage",
                    "PeakPagefileUsage",
                    "PrivateUsage",
                )
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong]
        if not psapi.GetProcessMemoryInfo(
            kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return counters.WorkingSetSize
    statm = Path("/proc/self/statm")
    if statm.is_file():
        return int(statm.read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    raise RuntimeError("RSS measurement requires Windows or Linux /proc.")


def _measure(action, *, trace_python):
    initial = _rss_bytes()
    samples = [initial]
    stop = threading.Event()

    def sample():
        while not stop.wait(0.05):
            samples.append(_rss_bytes())

    monitor = threading.Thread(target=sample, daemon=True)
    monitor.start()
    if trace_python:
        tracemalloc.start(1)
    start = time.perf_counter()
    try:
        details = action()
    finally:
        elapsed = time.perf_counter() - start
        peak_python = tracemalloc.get_traced_memory()[1] if trace_python else None
        if trace_python:
            tracemalloc.stop()
        samples.append(_rss_bytes())
        stop.set()
        monitor.join()
    return {
        "elapsed_seconds": elapsed,
        "rss_initial_bytes": initial,
        "rss_peak_sampled_bytes": max(samples),
        "rss_growth_bytes": max(samples) - initial,
        "python_peak_traced_bytes": peak_python,
        "rss_sample_interval_ms": 50,
        "measurement_overhead": "RSS sampling plus tracemalloc(1)"
        if trace_python
        else "RSS sampling only",
        **details,
    }


def _parent(index, smiles):
    from rdkit import Chem

    from pharmvalidate.domain.molecules import MoleculeRecord
    from pharmvalidate.jobs.models import ConformerBatchParent

    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    parent_id = UUID(int=index + 1)
    return ConformerBatchParent.from_structure(
        parent_record=MoleculeRecord(
            uuid=parent_id,
            user_id=f"BENCH-{index:03d}",
            canonical_smiles=smiles,
            original_smiles=smiles,
            isomeric_smiles=smiles,
        ),
        microspecies_uuid=UUID(int=1001 + index),
        microspecies_id=f"BENCH-{index:03d}__ms01",
        microspecies_index=1,
        formal_charge=0,
        stereoisomer_uuid=UUID(int=2001 + index),
        stereoisomer_id=f"BENCH-{index:03d}__ms01__st01",
        stereoisomer_index=1,
        molecule=molecule,
    )


def _conformers(size):
    from pharmvalidate.chemistry.conformers import ConformerGenerationConfig
    from pharmvalidate.jobs.cancellation import CancellationToken
    from pharmvalidate.jobs.models import ConformerBatchConfig
    from pharmvalidate.jobs.workers import run_conformer_batch

    smiles = ("CCO", "CCN", "CCC", "CCCl", "CC(=O)O")
    parents = tuple(_parent(index, smiles[index % len(smiles)]) for index in range(size))
    config = ConformerBatchConfig(
        conformer_config=ConformerGenerationConfig(
            master_seed=137,
            max_conformers=500,
            prune_rms_threshold=None,
            minimization="none",
            num_threads=1,
        ),
        write_manifest_xlsx=False,
        write_mol2=False,
    )

    def action():
        with TemporaryDirectory(prefix="pharmvalidate-benchmark-") as scratch:
            root = Path(scratch)
            progress = []
            start = time.perf_counter()

            def on_progress(**payload):
                count = payload.get("completed_units")
                if isinstance(count, int) and (not progress or progress[-1]["parents"] != count):
                    progress.append(
                        {
                            "parents": count,
                            "seconds": time.perf_counter() - start,
                            "rss_bytes": _rss_bytes(),
                        }
                    )

            result = run_conformer_batch(
                parents,
                config,
                root / "batch",
                root / "checkpoint.json",
                CancellationToken(),
                on_progress,
            )
            assert result.completed_parent_count == size and not result.cancelled
            output_bytes = sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
            return {
                "units": size,
                "unit_label": "molecules",
                "requested_max_conformers_per_parent": 500,
                "requested_total_conformers": size * 500,
                "retained_conformers": result.total_conformer_count,
                "output_bytes": output_bytes,
                "progress": progress,
                "config": config.model_dump(mode="json"),
                "smiles_corpus": smiles,
                "result_retains_coordinate_objects": False,
                "writer": "run_conformer_batch: shards, checkpoint, ensemble SDF, Parquet manifest",
            }

    return action


def _ranking_input(size):
    from pharmvalidate.domain import (
        ColumnMapping,
        DatasetClass,
        DatasetSourceFormat,
        HitStatus,
        PharmacophoreObservation,
        PharmacophoreSourceProvenance,
        ResultState,
        ScoreDirection,
    )
    from pharmvalidate.domain.validation import ValidationInput
    from pharmvalidate.validation import AggregationPolicy, collapse_to_parent

    scores = random.Random(137).sample(range(size), size)
    observations = tuple(
        PharmacophoreObservation(
            parent_molecule_id=f"P-{index:05d}",
            experimental_class=DatasetClass.ACTIVE if index < size // 2 else DatasetClass.DECOY,
            score=float(score),
            result_state=ResultState.VALID_SCORE,
            hit_status=HitStatus.HIT,
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="benchmark-synthetic",
                source_sha256="1" * 64,
                source_format=DatasetSourceFormat.CSV,
                header_row=1,
                source_row_number=index + 2,
                adapter_name="benchmark",
                adapter_version="1",
                adapter_schema_version="1",
                score_direction=ScoreDirection.HIGHER_IS_BETTER,
                column_mapping=ColumnMapping(
                    molecule_id="id",
                    experimental_class="class",
                    score="score",
                    result_state="state",
                ),
            ),
        )
        for index, score in enumerate(scores)
    )
    return ValidationInput.from_parent_results(
        collapse_to_parent(observations, AggregationPolicy())
    )


def _audit():
    from pharmvalidate.datasets.audit import audit_dataset
    from pharmvalidate.domain.datasets import DatasetClass, DatasetRow

    structures = ("CCO", "CCN", "CCC", "CCCl", "CC(=O)O")
    rows = tuple(
        DatasetRow(
            source_row_number=i + 2,
            molecule_id=f"P-{i:04d}",
            experimental_class=DatasetClass.ACTIVE if i < 50 else DatasetClass.DECOY,
            structure=structures[i % 5],
        )
        for i in range(1000)
    )

    def action():
        result = audit_dataset(rows)
        assert len(result.rows) == 1000
        return {
            "units": 1000,
            "unit_label": "molecules",
            "issues": len(result.issues),
            "active_count": result.active_count,
            "decoy_count": result.decoy_count,
            "config": {"distinct_structures": 5, "duplicate_structure_audit": True},
        }

    return action


def _rankings():
    data = _ranking_input(10000)
    from pharmvalidate.validation.pr import run_pr_analysis
    from pharmvalidate.validation.roc import run_roc_analysis

    def action():
        roc, pr = run_roc_analysis(data), run_pr_analysis(data)
        assert roc.ranked_sample_count == pr.included_sample_count == 10000
        return {
            "units": 10000,
            "unit_label": "parent scores",
            "roc_auc": roc.requested_direction_auc,
            "ap": pr.average_precision,
            "roc_points": len(roc.points),
            "pr_points": len(pr.points),
            "config": {
                "seed": 137,
                "actives": 5000,
                "decoys": 5000,
                "direction": "higher_is_better",
            },
        }

    return action


def _bootstrap():
    data = _ranking_input(200)
    from pharmvalidate.validation.bootstrap import bootstrap_metrics

    def action():
        result = bootstrap_metrics(data, seed=137, replicates=2000)
        assert result.replicates == 2000
        return {
            "units": 2000,
            "unit_label": "replicates",
            "config": {
                "samples": 200,
                "actives": 100,
                "decoys": 100,
                "seed": 137,
                "confidence": 0.95,
                "metrics": [metric.value for metric in result.requested_metrics],
            },
            "valid_replicates": {
                summary.metric.value: summary.successful_replicates
                for summary in result.metric_summaries
            },
        }

    return action


def run(scenario, *, trace_python=False):
    prepare = time.perf_counter()
    builders = {
        "conformers_10x500": lambda: _conformers(10),
        "conformers_100x500": lambda: _conformers(100),
        "audit_1000": _audit,
        "ranking_10000": _rankings,
        "bootstrap_2000": _bootstrap,
    }
    action = builders[scenario]()
    preparation_seconds = time.perf_counter() - prepare
    result = _measure(action, trace_python=trace_python)
    return {
        "scenario": scenario,
        "preparation_seconds": preparation_seconds,
        "throughput_units_per_second": result["units"] / result["elapsed_seconds"],
        "environment": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "processor": platform.processor(),
            "logical_cpus": os.cpu_count(),
            "versions": {
                name: version(name) for name in ("rdkit", "numpy", "pydantic", "pandas", "pyarrow")
            },
        },
        **result,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--trace-python", action="store_true")
    options = parser.parse_args()
    print(json.dumps(run(options.scenario, trace_python=options.trace_python), allow_nan=False))
