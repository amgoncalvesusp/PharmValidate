# Independent golden validation oracles

Task 37 adds a scenario corpus in `tests/scientific/golden/validation_oracles.json`
and the release gate `tests/scientific/test_golden_validation_suite.py`.
It complements the existing formula registry and dedicated DeLong, bootstrap,
ROC, PR, enrichment, classification, and model-comparison tests.

## No-self-oracle policy

An implementation cannot be validated solely against values calculated by
PharmValidate itself. Golden expected values come from an independent audit
generator, `tests/scientific/golden/generate_oracles.py`, which does not import
PharmValidate. Ordinary regression tests read committed expected values; they
never replace expected values with current application results. An AST check
rejects application imports in the generator.

The generator prints JSON to standard output and cannot overwrite the corpus.
Changes to expected values require an explicit review of the independent source,
equation, input, tool version, and numerical difference. A dependency upgrade
does not itself authorize replacing an expected value.

## Sources and conventions

| Output | Independent source or calculation |
|---|---|
| ROC-AUC | scikit-learn `roc_auc_score` |
| AP | scikit-learn `average_precision_score` |
| Trapezoidal PR-AUC | scikit-learn `precision_recall_curve`, then `auc(recall, precision)` |
| BEDROC, alpha 20 | RDKit `CalcBEDROC` on the declared best-first ordering |
| DeLong 95% CI | NumPy pairwise active/decoy indicator matrix; unbiased component variances; clipped normal interval |
| Paired AUC comparison | Variance of differences of the paired indicator components; normal two-sided p-values; Holm adjustment |
| Confusion matrix and derived rates | Direct count audit and exact `Fraction` arithmetic; square root only for MCC |
| EF1%, EF2%, EF5%, EF10% | `Ht=ceil(f*D)`, count actives in the first Ht entries, then `Ha*D/(Ht*A)` |
| YA and GH | Exact rational arithmetic applied to the documented frozen count equations |
| AAC | Blocked with null value and the unresolved-definition reason |

Primary references are the official [scikit-learn metrics documentation](https://scikit-learn.org/stable/api/sklearn.metrics.html),
[RDKit scoring documentation](https://www.rdkit.org/docs/source/rdkit.ML.Scoring.Scoring.html),
and [DeLong et al., Biometrics 1988](https://doi.org/10.2307/2531595).
The count-audit equations are the declared project protocol in [metrics.md](metrics.md):
`YA=Ha/Ht` and `GH=Ha*(3*A+Ht)*(D-A-Ht+Ha)/(4*Ht*A*(D-A))`.
This is an independent arithmetic audit of that explicit protocol, not an
assertion that a separate external package defines GH or the ambiguous AAC.

Continuous scores are higher-is-better in this corpus. EF/BEDROC use decreasing
score then ascending parent ID for ties. Completed no-hits remain unscored and
form the final rank group; missing/failed observations are excluded explicitly.
The mixed no-hit AP/PR oracle integrates exact rational precision/recall steps
over distinct score groups and the final no-hit group. It uses no sentinel score.
ROC/DeLong are unavailable when that mixed input contains no-hits.

Classification of continuous scenarios uses the recorded threshold and `>=`.
Mixed-state classification uses completed hit status. The binary-only scenario
uses actual hit/no-hit predictions through the explicit-prediction classification
API, with no invented continuous score. Positive binary hits without a score are
not represented as `VALID_SCORE` observations. Rank-based outputs remain null.
Undefined rates remain null, including MCC when its denominator is zero.

YA/GH select the first `ceil(D/4)` ranked observations in continuous and mixed
scenarios; the binary-only scenario uses its declared hit set. These are distinct
recorded hit-list definitions, not automatically optimized cutoffs.

## Frozen scenarios

| Scenario | Evidence and purpose |
|---|---|
| Perfect | Six parents; AUC 1, CI [1,1], AP 1 |
| Reverse | Six parents; AUC 0, CI [0,0], explicit opposite ranking |
| Deterministic random | Twenty parents; Python `Random(137).sample`; frozen AUC 0.34 rather than an assumed 0.5 |
| Tied scores/no-hits | Eight parents: four tied scored observations, two completed no-hits, two missing/failed; excluded IDs frozen |
| Strong imbalance | Two actives and 198 decoys; active ranks 1 and 100; EF [50,25,10,5] |
| Multiple models | Three models on the same eight parents, paired covariance and three Holm-adjusted comparisons |
| Binary-only | Six true labels and explicit hit predictions; TP=2, TN=2, FP=1, FN=1; no ranking numbers |

Every applicable scenario freezes AUC, CI and variance, AP, trapezoidal PR-AUC,
four enrichment fractions, BEDROC, classification, YA/GH, and blocked AAC.
Absolute numerical tolerance is `1e-12`; counts and identities are exact.
Raw external BEDROC outputs are preserved, including floating-point excursions
of approximately `2e-16` at 1 and `3e-20` below 0. The tolerance accommodates
these rounding effects without concealing meaningful deviations.

## Reproduction and platform gate

The initial snapshot records actual generator versions: CPython 3.12.12,
NumPy 2.5.2, scikit-learn 1.9.0, and RDKit 2025.09.6. Reproduce the independent
JSON on standard output:

```console
uv run python tests/scientific/golden/generate_oracles.py
uv run pytest tests/scientific/golden tests/scientific/test_golden_validation_suite.py -v
```

The existing `.github/workflows/ci.yml` runs `pytest -q` on Windows and Ubuntu;
normal test discovery includes this gate on both operating systems. Local
Windows execution is verified separately from pending remote CI execution.
