# Scientific workload performance baseline

Task 39 measurements use the real production engines and batch writer in
`tests/benchmarks/workloads.py`. Expensive workloads are opt-in; the two small
streaming correctness tests run in ordinary CI.

## Workloads and reproduction

```console
uv run python tests/benchmarks/workloads.py conformers_10x500 --trace-python
uv run python tests/benchmarks/workloads.py conformers_100x500 --trace-python
uv run python tests/benchmarks/workloads.py audit_1000 --trace-python
uv run python tests/benchmarks/workloads.py ranking_10000 --trace-python
uv run python tests/benchmarks/workloads.py bootstrap_2000 --trace-python
```

Each invocation starts a new process and prints one JSON measurement. To run the
five workloads as pytest tests, explicitly set `PHARMVALIDATE_RUN_BENCHMARKS=1`
and run `uv run pytest tests/benchmarks/test_scientific_workloads.py -v`.
Pytest stores each measurement as a `benchmark_json` report property. Its default
measurement uses RSS sampling without Python allocation tracing; add
`--trace-python` to the standalone commands when comparing traced baselines.

Conformer workloads use 10 or 100 parent IDs, each requesting 500 conformers,
with ETKDGv3, seed 137, one thread, no RMS pruning, no minimization, and no energy
filter. Five small structures repeat across distinct parent IDs: ethanol,
ethylamine, propane, chloroethane, and acetic acid. This measures deterministic
generation and writing capacity for that declared corpus; it does not represent
the conformational difficulty of large flexible molecules. Requested and
actually retained counts are reported separately. No claim of unique 3D
conformations is inferred from the number retained without pruning.

The measured operation is `run_conformer_batch`, including parent SDF shards,
validated checkpoints, combined SDF ensemble and Parquet manifest. Optional
XLSX/MOL2 exports are disabled for these baseline runs. The output lives in an
isolated temporary directory, is measured for size, and is removed at completion;
cleanup is included in elapsed time. The result object retains paths and counts,
not a molecular coordinate collection.

Dataset audit processes 1,000 rows with 50 active and 950 decoy labels, including
repeated structures deliberately exercising duplicate/overlap diagnostics.
The ROC/PR fixture contains 10,000 unique parent IDs with 5,000 actives and 5,000
decoys; integer scores are shuffled with seed 137. Bootstrap runs 2,000 stratified
replicates on 200 parents (100 actives, 100 decoys), seed 137, with the five default
metrics: ROC-AUC, AP, EF1%, EF5%, and BEDROC alpha 20. Input construction and
imports are measured separately as preparation time and excluded from throughput.

## Memory measurement and streaming invariant

RSS is sampled every 50 ms through Windows `GetProcessMemoryInfo` or Linux
`/proc/self/statm`. It includes resident Python and native allocations, including
RDKit, NumPy, Arrow and allocator caches. It is a sampled peak and can miss brief
spikes. `tracemalloc(1)` separately records peak traced Python allocation from
the start of the measured operation. The two measurements overlap and must not
be added; their difference is not a reliable measurement of native allocations.
Import and fixture memory appear in initial RSS but precede Python tracing.
Tracing and sampling overhead are explicit in every result.

Inspection and a failing regression exposed full-coordinate accumulation in
the original ensemble rebuild: it collected all parent SDF strings, concatenated
them, and encoded the complete ensemble. The corrected rebuild validates one
parent shard at a time and streams raw bytes in 64-KiB buffers to an owned
temporary file, flushing/fsyncing before replacement. Optional MOL2 output
streams each record. The always-on regression forbids SDF text slurping while
running a real batch, and a write-failure regression confirms the existing
ensemble remains intact and temporary output is removed.

One parent's conformer objects remain necessary for shard validation. Metadata
rows for all completed conformers remain resident for Parquet/XLSX export;
therefore total memory is not asserted to be constant. Additionally, derived
artifacts are still rebuilt after every parent. A full N-parent run rereads
approximately N*(N+1)/2 parent shards. The current baseline records this
quadratic work; it must not be described as linear scaling.

## Measurements and interpretation

All five requested workloads completed. Raw measurements, configurations,
versions and conformer progress samples are frozen in
[`windows-baseline.json`](../../tests/benchmarks/windows-baseline.json).
Local runs are informational Windows measurements; they do not establish Linux
performance or a controlled CI-runner baseline.

| Workload | Calculation/writing seconds | Throughput | Peak sampled RSS MiB | Peak traced Python MiB |
|---|---:|---:|---:|---:|
| 10 x 500 conformers; all 5,000 retained | 36.579 | 0.273 molecules/s | 186.80 | 19.63 |
| 100 x 500 conformers; all 50,000 retained | 838.279 | 0.119 molecules/s | 412.40 | Not traced |
| 1,000-row dataset audit | 0.114 | 8,765.248 molecules/s | 123.77 | 2.63 |
| 10,000 scores, ROC and PR | 62.634 | 159.658 parent scores/s | 926.18 | Not traced |
| 2,000 bootstrap replicates, 200 parents | 29.720 | 67.295 replicates/s | 55.18 | 7.81 |

The full 100-parent batch wrote 151,877,852 bytes across its shards, ensemble,
checkpoint and Parquet manifest. The same RSS-only run completed its first ten
parents in 12.955 seconds, versus 838.279 seconds for all 100. This is consistent
with the remaining repeated rebuild work and does not support a linear-scaling
claim. The separate traced ten-parent run is not a like-for-like timing ratio.
Both conformer runs used the local Windows temporary filesystem rather than
the OneDrive project folder.

The untraced 10,000-score run also needed 26.835 seconds to construct/import its
typed fixture before the measured calculation. Its roughly 926-MiB sampled RSS
and one-minute calculation warrant profiling before assuming interactive-scale
response. A supplemental run with Python tracing returned identical AUC/AP and
curve point counts but required 201.062 seconds, peaking at 1,308.83 MiB RSS and
710.82 MiB traced Python memory. Its raw record is kept separately; tracing
overhead must not be presented as an uninstrumented engine time.

An initial traced 100-parent trial was deliberately stopped after its checkpoint
listed 36 completed parents, to avoid a long instrumentation-heavy run. That
partial trial is excluded from completed baseline results, and its temporary
artifacts were preserved. The completed 100-parent measurement above started
fresh in a new directory; it did not resume that partial trial.

The baseline machine reports Windows 11 build 26200, CPython 3.12.12, an AMD64
Family 25 Model 33 processor, and 16 logical CPUs. Dependency versions are
included in each JSON record. Runs occur in a shared development session, with
possible other work and overlapping scientific measurement processes; elapsed
times are not suitable for claiming isolated hardware limits.

## Relative regression policy

No universal absolute timeout or RAM limit is used as a scientific pass/fail
criterion. For a controlled runner, retain at least five repetitions per
scenario and compare medians with a stored baseline from the same machine,
Python/dependency versions, workload, pruning/minimization settings, and tracing
mode. Flag median elapsed time above 1.25x baseline or median sampled peak RSS
above 1.20x baseline for investigation. These are proposed review thresholds,
not calibrated failure gates on the current shared-machine measurements.

Counts, metric validity, retained-output integrity, and the streaming regression
remain correctness gates regardless of hardware. Investigate any drop in
retained conformers before accepting an apparent speed improvement.
