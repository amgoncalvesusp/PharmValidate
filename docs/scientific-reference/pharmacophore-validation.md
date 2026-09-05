# Pharmacophore validation methods

## Methodological foundation and scope

Batista, V.S.; Gonçalves, A.M.; Nascimento-Júnior, N.M. *Molecules* 2022, 27, 8236,
[doi:10.3390/molecules27238236](https://doi.org/10.3390/molecules27238236), is the
methodological foundation. The article is also available in the
[primary full-text archive](https://pmc.ncbi.nlm.nih.gov/articles/PMC9735964/).
Its active/decoy, conformer, pharmacophore-search, and validation workflow
motivates this software. PharmValidate is not a historical reproduction engine:
it does not promise the paper's historical spreadsheet behavior, calculations,
commercial-software behavior, or numerical results.

The reference below describes package `0.1.0`. Numeric metric definitions and
references are frozen in the [schema-1 metric registry](metrics.md), with the
[bibliography](references.bib) supplying full citations. Every numeric metric
listed there has a `pharmvalidate.metric.*.v1` identifier. Non-metric method
implementations below are identified by package version and recorded dependency
versions; a new independent algorithm version is not invented for documentation.

## Molecular conversion and conformer generation

Conversion preserves stable identifiers, formal charge, and explicit
stereochemistry. Canonical/isomeric SMILES does not encode the input coordinates.
Undefined stereochemistry remains a warning; conversion is not automatic
protonation, tautomer selection, or evidence of a bioactive conformation.

Conformers use RDKit ETKDGv3: distance geometry informed by torsional preferences
and ring-specific constraints. See Riniker and Landrum (2015),
[doi:10.1021/acs.jcim.5b00654](https://doi.org/10.1021/acs.jcim.5b00654), and Wang
et al. (2020), [doi:10.1021/acs.jcim.0c00025](https://doi.org/10.1021/acs.jcim.0c00025).
There is no single scalar formula replacing the recorded embedding algorithm.
For RMS filtering, pairwise RMSD is `sqrt(sum_i ||x_i-y_i||² / N)` after the
implementation's applicable alignment/matching policy; an energy window retains
conformers relative to the minimum supported energy for that molecule.

Defaults: maximum 500, GUI master seed 20240517 (core callers must supply a seed),
one intra-molecule thread, enforced chirality, no optional RMS pruning or energy
window, and MMFF94s → MMFF94 → UFF automatic fallback. Multifragment input and
retention after all force fields fail are disabled by default. Record the actual
force field and convergence/failure outcome. Energies from different molecules
or different force fields are not interchangeable; deterministic seeds do not
guarantee identical outputs across changed RDKit versions/platforms.

## Observation state and analysis unit

Default aggregation is one sample per parent molecule. The best valid observation
is selected according to the declared score direction, with source lineage
retained. Microspecies aggregation is an explicit alternative. Counting each
conformer as an independent active/decoy would inflate sample size and is not the
default. Input-evidence schema version is `1`.

`valid_score`, completed `no_hit`, and missing/failed execution remain distinct.
Finite scores rank best-first according to `higher_is_better` or
`lower_is_better`; completed no-hits follow finite scores. Exact-score ties use
stable parent IDs. Missing/failed records are not reclassified as completed
no-hits. A cutoff splitting a tied group depends on the documented tie rule and
must be disclosed. Score direction is never silently reversed to improve AUC.

## Discrimination and early recognition

The [metric registry](metrics.md) provides the formulas, ranges, references,
edge cases, implementation identifiers, and independent tolerances for all of:
ROC curve, ROC-AUC, ROC-AUC 95% CI, PR curve, Average Precision, PR-AUC, TP/TN/FP/FN,
sensitivity, specificity, precision, NPV, accuracy, balanced accuracy, F1, MCC,
Youden J, EF1/2/5/10%, BEDROC, Yield of Actives (YA), and GH.

ROC uses `TPR=TP/(TP+FN)` and `FPR=FP/(FP+TN)`. DeLong's normal approximation
provides `AUC ± z * sqrt(variance)`, clipped to [0,1], with default confidence
0.95; insufficient covariance support produces unavailable intervals. Continuous
ranking requires both classes. Binary hit/no-hit data support confusion metrics
but do not establish a continuous ROC ranking.

Average Precision is the recall-increment weighted precision sum. PR-AUC is
trapezoidal area; they are separate outputs. EF uses `Ht=ceil(f*D)` and
`EF=(Ha/Ht)/(A/D)` for fractions 1%, 2%, 5%, and 10%. The production validation-run
policy uses BEDROC alpha 20; alpha must accompany every BEDROC result. Neither
large EF nor high AUC by itself proves prospective activity or causal biological
relevance. YA is `Ha/Ht`, not recall. AAC remains blocked: its exact definition,
label, domain, and independent oracle require approval before numerical use.

Threshold selection must record its mode and value. The GUI starts in User-defined
mode; Youden J, Maximum balanced accuracy, and Maximum F1 are available policies.
The default numerical input is 0, not a scientifically chosen cutoff;
selecting and evaluating a threshold on the same data can overstate performance.
Undefined classification denominators remain unavailable.

## Bootstrap and model comparison

Stratified bootstrap samples parent units with replacement separately within the
active and decoy strata. Each replicate recomputes the selected metric; percentile
interval bounds are empirical quantiles at `(1-confidence)/2` and
`1-(1-confidence)/2`. See Efron and Tibshirani, *An Introduction to the Bootstrap*
(1993), in the [bibliography](references.bib).

Defaults: 2000 replicates, confidence 0.95, BEDROC alpha 20. The standalone
`bootstrap_metrics` API defaults to seed 0; persisted `ValidationRunPolicy`
defaults to seed 1. Store the actual seed and settings. Stratification preserves
class counts but cannot repair biased sampling, correlated parents, inadequate
chemical diversity, or a small underlying dataset. Bootstrap intervals and
DeLong intervals have different constructions and are identified separately.

Model comparisons align identical parent molecules/classes and preserve each
model's explicit direction. Paired DeLong comparisons use correlated AUC
covariance, with confidence 0.95. Default correction is Benjamini–Hochberg;
Holm is available explicitly. For ordered p-values, BH uses reverse cumulative
minima of `m*p_(i)/i`; Holm uses cumulative maxima of `(m-i+1)*p_(i)`, capped at
1. Missing/misaligned evidence is rejected rather than compared as if paired.
See DeLong et al. (1988),
[doi:10.2307/2531595](https://doi.org/10.2307/2531595), and the
[implementation](../../src/pharmvalidate/validation/comparison.py). A significant
difference is not a measure of prospective utility. The comparison API/presenter
is available; automatic multi-model selection is a separate integration step.

Default correction is based on
[Benjamini and Hochberg (1995)](https://rss.onlinelibrary.wiley.com/doi/abs/10.1111/j.2517-6161.1995.tb02031.x);
the alternative follows
[Holm (1979)](https://www.ime.usp.br/~abe/lista/pdf4R8xPVzCnX.pdf).
BH targets false-discovery rate under its statistical assumptions, while Holm
controls family-wise error; the choice and dependence assumptions must be reported.

## Dataset and decoy quality

Audit measures include property distribution comparisons, active/decoy overlap,
and fingerprint similarity. Absolute standardized mean difference is
`abs(mean_active-mean_decoy)/s_pooled`, where
`s_pooled²=((n_active-1)*s_active²+(n_decoy-1)*s_decoy²)/(n_active+n_decoy-2)`
uses sample variances; the KS
statistic is `sup_x abs(F_active(x)-F_decoy(x))`; bit-vector Tanimoto similarity
is `intersection/(bits_active+bits_decoy-intersection)`. Zero pooled variance yields
ASMD 0 for equal means and unavailable for unequal means; either stratum with fewer
than two observations yields unavailable ASMD. Neither ASMD nor KS is a p-value.
See the [statistic implementation](../../src/pharmvalidate/datasets/decoy_statistics.py),
[recorded definitions](../../src/pharmvalidate/datasets/decoy_models.py), and
[RDKit fingerprint documentation](https://www.rdkit.org/docs/GettingStartedInPython.html#morgan-fingerprints-circular-fingerprints).

Default audit warning thresholds: ASMD 0.5, KS 0.3, high similarity 0.9. Morgan
fingerprints use radius 2, 2048 bits, and chirality. Decoy selection defaults:
HBA/HBD ±1, molecular weight ±25, rotatable bonds ±1, cLogP ±1, maximum similarity
0.75, one decoy per active, no candidate reuse. These are software settings,
not universal scientific acceptance criteria. A matched property profile does
not imply inactivity, absence of analogue bias, or external validation.

## Report evidence and interpretation

Project UUID and run ID bind the workspace, workbook, Methods Text, and PDF/HTML
evidence. Per-payload provenance envelopes prevent accidental reuse across
selections; they are not cryptographic proof of authorship. Persisted validation
artifacts also carry integrity and consistency checks. Methods Text describes
executed evidence rather than turning a recipe into a claim of execution.

Full provenance is enabled by default. A report without valid evidence remains
unavailable. A manifest-only workbook is useful for project metadata and records
unavailable scientific sections explicitly. All automated interpretation must
retain warnings and uncertainty; it is not experimental confirmation. See the
[user guide](../user-guide/index.md) for current GUI and batch boundaries.
