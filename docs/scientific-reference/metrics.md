# PharmValidate metric registry, schema 1

This document freezes the scientific names and formulas used by the version-1
validation core. The versioned identifiers below are part of the public data
contract. A future formula change requires a new identifier version and new
independent oracle; an existing analysis is never silently recalculated.

## Shared notation and ranking policy

- `D`: number of parent-molecule analysis units in the ranked database.
- `A`: total active parent molecules.
- `Ht`: number of molecules selected at a threshold or top-list cutoff.
- `Ha`: active molecules among those `Ht` selections.
- `TP`, `TN`, `FP`, `FN`: confusion-matrix counts at an explicit threshold.
- `P` and `R`: precision and recall; `TPR` and `FPR`: true- and false-positive
  rates.

Continuous scores are sorted best first using the explicitly imported score
direction, stored exactly as `higher_is_better` or `lower_is_better`. Scores
are never silently inverted. Exact-score ties use ascending
stable parent-molecule ID; completed no-hits sort after finite valid scores and
then by the same ID. These deterministic ordering rules are frozen here and
implemented by Task 15. They avoid hidden row-order dependence, although a
cutoff through a tied group remains a limitation that reports must disclose.
Conformers are collapsed to parent-molecule analysis units before any metric.

## Ranking curves and areas

### Receiver operating characteristic curve

- ID: `pharmvalidate.metric.roc_curve.v1`
- Formula: `ROC = {(FPR(t), TPR(t))}` with
  `TPR = TP/(TP+FN)` and `FPR = FP/(FP+TN)`.
- Symbols: `t` is the score threshold; the remaining symbols are the shared
  confusion counts.
- Input/direction/range: continuous ranking; direction not applicable to the
  curve object; both coordinates lie in `[0,1]`.
- Edge case: both experimental classes and continuous rankable scores are
  required. Binary-only hit/no-hit data do not create a ROC ranking.
- Oracle/tolerance: `ranking-core-v1`, absolute tolerance `1e-12`.

### Area under the ROC curve

- ID: `pharmvalidate.metric.roc_auc.v1`
- Formula: `ROC-AUC = integral_0^1 TPR(FPR) dFPR`, evaluated by trapezoidal
  integration.
- Symbols: `TPR` and `FPR` are the ROC coordinates.
- Input/direction/range: ROC curve; higher is better; `[0,1]`.
- Edge case: requires both classes. The declared score direction is retained
  even when the opposite direction looks better.
- Oracle/tolerance: `ranking-core-v1`, `1e-12`.

### ROC-AUC 95% confidence interval

- ID: `pharmvalidate.metric.roc_auc_ci95.v1`
- Formula:
  `CI95 = clip_[0,1](ROC-AUC +/- z_0.975*sqrt(Var_DeLong(ROC-AUC)))`.
- Symbols: `z_0.975` is the standard-normal 97.5th percentile and
  `Var_DeLong` is the DeLong variance estimate.
- Input/direction/range: continuous ranking; direction not applicable;
  two bounds in `[0,1]`.
- Parameter: confidence level `0.95`, method identifier `DeLong v1`.
- Edge case: insufficient class/covariance support yields an explicit undefined
  result, never a fabricated zero-width interval.
- Oracle/tolerance: `ranking-core-v1`, `1e-12`.

### Precision-recall curve

- ID: `pharmvalidate.metric.pr_curve.v1`
- Formula: `PR = {(R(t), P(t))}`, where `R = TP/(TP+FN)` and
  `P = TP/(TP+FP)`.
- Input/direction/range: continuous ranking; direction not applicable to the
  curve object; coordinates in `[0,1]`.
- Edge case: positive examples are required. The endpoint with no predicted
  positives follows the documented scikit-learn convention.
- Oracle/tolerance: `ranking-core-v1`, `1e-12`.

### Average Precision

- ID: `pharmvalidate.metric.average_precision.v1`
- Formula: `AP = sum_n ((R_n - R_{n-1}) * P_n)`.
- Input/direction/range: continuous ranking; higher is better; `[0,1]`.
- Oracle/tolerance: `ranking-core-v1`, `1e-12`.

AP is not PR-AUC. In PharmValidate, AP always means the non-interpolated
weighted recall-increment sum above. It is never used as a synonym for
trapezoidal area.

### PR-AUC

- ID: `pharmvalidate.metric.pr_auc_trapezoidal.v1`
- Canonical output label: exactly **PR-AUC**; “Trapezoidal PR-AUC” is a
  presentation alias.
- Formula:
  `PR-AUC = sum_n ((R_n-R_{n-1})*(P_n+P_{n-1})/2)` after normalizing curve
  orientation for integration.
- Input/direction/range: PR curve; higher is better; `[0,1]`.
- Output label: exactly **PR-AUC**, never Average Precision.
- Oracle/tolerance: `ranking-core-v1`, `1e-12`.

The distinguishing oracle uses `y=[0,0,1,1]` and
`scores=[0.1,0.4,0.35,0.8]`: AP is `5/6`, whereas trapezoidal PR-AUC is
`19/24`.

## Threshold classification

All threshold metrics use `classification-threshold-v1`. Counts have exact
tolerance `0`; derived floating values use absolute tolerance `1e-12`.
Undefined denominators produce an explicit undefined value rather than a
coerced zero.

| Canonical name | Stable ID | Formula | Range |
|---|---|---|---|
| True positives | `pharmvalidate.metric.true_positives.v1` | `TP=count(y=1 and p=1)` | non-negative integer |
| True negatives | `pharmvalidate.metric.true_negatives.v1` | `TN=count(y=0 and p=0)` | non-negative integer |
| False positives | `pharmvalidate.metric.false_positives.v1` | `FP=count(y=0 and p=1)` | non-negative integer |
| False negatives | `pharmvalidate.metric.false_negatives.v1` | `FN=count(y=1 and p=0)` | non-negative integer |
| Sensitivity / recall | `pharmvalidate.metric.sensitivity.v1` | `TP/(TP+FN)` | `[0,1]` |
| Specificity | `pharmvalidate.metric.specificity.v1` | `TN/(TN+FP)` | `[0,1]` |
| Precision / positive predictive value | `pharmvalidate.metric.precision.v1` | `TP/(TP+FP)` | `[0,1]` |
| Negative predictive value | `pharmvalidate.metric.npv.v1` | `TN/(TN+FN)` | `[0,1]` |
| Accuracy | `pharmvalidate.metric.accuracy.v1` | `(TP+TN)/(TP+TN+FP+FN)` | `[0,1]` |
| Balanced accuracy | `pharmvalidate.metric.balanced_accuracy.v1` | `(Sensitivity+Specificity)/2` | `[0,1]` |
| F1 score | `pharmvalidate.metric.f1.v1` | `2*TP/(2*TP+FP+FN)` | `[0,1]` |
| Matthews correlation coefficient | `pharmvalidate.metric.mcc.v1` | `(TP*TN-FP*FN)/sqrt((TP+FP)*(TP+FN)*(TN+FP)*(TN+FN))` | `[-1,1]` |
| Youden J statistic | `pharmvalidate.metric.youden_j.v1` | `Sensitivity+Specificity-1` | `[-1,1]` |

The aliases `TP`, `TN`, `FP`, and `FN` have four distinct versioned metric
identifiers. `y` is the experimental binary class and `p` the predicted binary
class at the explicit threshold. `Recall` points to Sensitivity; `PPV` points
to Precision; and `NPV`, `F1`, `MCC`, and `Youden J` retain their standard
expansions.

## Early recognition and pharmacophore hit-list metrics

### Enrichment factors

For every configured fraction `f`, the top-list size is frozen as:

`Ht = ceil(f * D)`

and

`EF_f = (Ha / Ht) / (A / D)`.

Thus a positive fraction always selects at least one molecule when `D>0`.
`D` and `A` must be positive. The valid range is non-negative; its attainable
maximum depends on prevalence and top-list size. Exact cutoff ties follow the
shared deterministic parent-ID policy.

| Canonical name | Stable ID | `f` | Oracle |
|---|---|---:|---|
| Enrichment factor at 1% | `pharmvalidate.metric.ef_1_percent.v1` | `0.01` | `ef-fractions-v1` |
| Enrichment factor at 2% | `pharmvalidate.metric.ef_2_percent.v1` | `0.02` | `ef-fractions-v1` |
| Enrichment factor at 5% | `pharmvalidate.metric.ef_5_percent.v1` | `0.05` | `ef-fractions-v1` |
| Enrichment factor at 10% | `pharmvalidate.metric.ef_10_percent.v1` | `0.10` | `ef-fractions-v1` |

The absolute tolerance for all four entries is `1e-12`.

### Boltzmann-enhanced discrimination of ROC

- ID: `pharmvalidate.metric.bedroc.v1`
- Required parameter: finite `alpha > 0`. Alpha is part of the execution and
  display identifier; a result shown merely as “BEDROC” without alpha is
  incomplete.
- Input/direction/range: best-first hit list; higher is better; `[0,1]`.
- Define one-based active ranks `r_i`, prevalence `A/D`, and:

```text
denom = (1/D) * (1-exp(-alpha)) / (exp(alpha/D)-1)
RIE = sum_i exp(-alpha*r_i/D) / (A*denom)
RIEmax = (1-exp(-alpha*A/D)) / ((A/D)*(1-exp(-alpha)))
RIEmin = (1-exp(alpha*A/D)) / ((A/D)*(1-exp(alpha)))
BEDROC = (RIE-RIEmin) / (RIEmax-RIEmin)
```

For compatibility with the cited RDKit definition, `A=0` returns `0`, while
`A=D` returns `1`; both are non-discriminative edge cases. The oracle
`bedroc-alpha20-v1` has `D=10`, active ranks `1,4`, and `alpha=20`, yielding
`0.882980342483294` with tolerance `1e-12`.

### Yield of Actives

- ID: `pharmvalidate.metric.yield_of_actives.v1`
- Alias: `YA`.
- Formula: `Yield of Actives = Ha / Ht`.
- Input/direction/range: cutoff counts; higher is better; `[0,1]`.
- Edge case: `Ht` must be positive.
- Oracle/tolerance: `ya-gh-cutoff-v1`, `1e-12`.

Yield of Actives is hit-list precision. It is not recall (`Ha/A`). In the
frozen `D=10, A=3, Ht=2, Ha=2` fixture, YA is `1`, while recall is `2/3`.

### Güner-Henry score

- ID: `pharmvalidate.metric.gh.v1`
- Alias: `GH`.
- Formula:
  `GH = (Ha / (4 * Ht * A)) * (3 * A + Ht) * (1 - (Ht - Ha) / (D - A))`.
- Input/direction/range: cutoff counts; higher is better; `[0,1]`.
- Domain: `D>A>0`, `Ht>0`, and `0<=Ha<=min(Ht,A)`.
- Oracle/tolerance: `ya-gh-cutoff-v1`, `1e-12`; the frozen expected value is
  `11/12`.

No DOI is attributed as an invented “original GH formula DOI.” The registry
uses Seidel et al. as the documented pharmacophore-validation context for this
frozen nomenclature and equation.

### AAC (definition unresolved)

- ID: `pharmvalidate.metric.aac.v1`
- Alias: `AAC`.
- Availability: **blocked**.
- Oracle: `aac-blocked-v1`, containing a reason and no numerical value or
  tolerance.

AAC is blocked because the requested term is ambiguous versus AUAC and other
area-under-accumulation usages. PharmValidate will not guess a formula. The
project owner must approve an exact mathematical definition, output label,
edge cases, and independent oracle before this metric can be implemented.

## Independent oracle provenance

The schema-versioned fixture is
`tests/scientific/reference_values/metrics_reference.json` (`1.0.0`). It was
recorded before the production metric implementations and is not generated by
PharmValidate.

The version-1 dataset IDs, metric families, input snapshots, source assignments,
and complete source provenance records are frozen in the immutable reference
contract. The whole catalog is also bound to the hardcoded SHA-256
`19353f767ba1b82f058269e65ea63ca7fb81ceafd294648fad419691bc0e7561`.
The digest uses sorted, compact UTF-8 JSON, so whitespace and filesystem paths
do not affect it. Any scientific value, input, dataset identity, or provenance
change requires an explicit schema/version decision plus coordinated contract
and digest update; editing the fixture alone is rejected.

### Safe validation boundary

All frozen registry models use Pydantic `hide_input_in_errors=True`, so the
rendered `str()` and `repr()` of validation failures omit raw input values.
Pydantic still retains structured input internally in
`ValidationError.errors()`; callers must never forward that structure to a UI
or log. File-import and UI boundaries should use `load_oracle_catalog`, which
converts validation failures to a payload-free `ValueError` containing only a
safe failure category, error type, schema location, and error count. The loader
also replaces malformed or non-strict JSON exceptions with payload-free
messages.

- ROC/PR/AP values were independently checked with the official
  **scikit-learn 1.8.0** APIs and rational arithmetic where applicable.
- BEDROC was checked with `rdkit.ML.Scoring.Scoring.CalcBEDROC` from
  **RDKit 2026.03.5**.
- Confusion, EF, YA, and GH values are exact/manual calculations from the
  formulas above.
- The DeLong variance fixture is a manual application of the published method.
- Source access date recorded by the research dossier: 2026-09-01.

## References

- Truchon J-F, Bayly CI. *J Chem Inf Model.* 2007;47:488-508.
  [doi:10.1021/ci600426e](https://doi.org/10.1021/ci600426e).
- Seidel T et al. *Drug Discovery Today: Technologies.* 2010.
  [doi:10.1016/j.ddtec.2010.11.004](https://doi.org/10.1016/j.ddtec.2010.11.004).
- DeLong ER, DeLong DM, Clarke-Pearson DL. *Biometrics.* 1988;44:837-845.
  [doi:10.2307/2531595](https://doi.org/10.2307/2531595).
- [RDKit scoring documentation](https://www.rdkit.org/docs/source/rdkit.ML.Scoring.Scoring.html).
- [scikit-learn Average Precision documentation](https://scikit-learn.org/stable/modules/generated/sklearn.metrics.average_precision_score.html).
- [scikit-learn numerical AUC documentation](https://scikit-learn.org/stable/modules/generated/sklearn.metrics.auc.html).
