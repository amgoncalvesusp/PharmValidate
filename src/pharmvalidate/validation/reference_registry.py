from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from pydantic import ValidationError

from .reference_schema import (
    ORACLE_SCHEMA_VERSION,
    MetricAvailability,
    MetricDefinition,
    MetricDirection,
    MetricId,
    MetricInputType,
    MetricOracleCatalog,
    MetricReference,
    NumericRange,
    OracleDataset,
    OracleSource,
    OracleSourceKind,
    ReferenceKind,
)

_MAX_ORACLE_BYTES = 1_048_576
_SAFE_VALIDATION_LOCATIONS = frozenset(
    {
        "schema_version",
        "sources",
        "datasets",
        "id",
        "kind",
        "name",
        "version",
        "citation",
        "url",
        "accessed_on",
        "description",
        "source_ids",
        "inputs",
        "expected",
        "tolerances",
        "auxiliary_expected",
        "blocked_metrics",
        "notes",
    }
)


class _StrictJSONError(ValueError):
    """Internal marker for strict-JSON failures with payload-free messages."""


def _reference(
    kind: ReferenceKind,
    citation: str,
    *,
    doi: str | None = None,
    url: str | None = None,
) -> MetricReference:
    return MetricReference(kind=kind, citation=citation, doi=doi, url=url)


SKLEARN_ROC_REFERENCE = _reference(
    ReferenceKind.OFFICIAL_IMPLEMENTATION,
    "scikit-learn official ROC curve and ROC-AUC documentation.",
    url="https://scikit-learn.org/stable/modules/model_evaluation.html#roc-metrics",
)
SKLEARN_PR_REFERENCE = _reference(
    ReferenceKind.OFFICIAL_IMPLEMENTATION,
    "scikit-learn official precision-recall, Average Precision, and AUC documentation.",
    url="https://scikit-learn.org/stable/modules/model_evaluation.html#precision-recall-f-measure-metrics",
)
SKLEARN_CLASSIFICATION_REFERENCE = _reference(
    ReferenceKind.OFFICIAL_IMPLEMENTATION,
    "scikit-learn official classification-metrics documentation.",
    url="https://scikit-learn.org/stable/modules/model_evaluation.html#classification-metrics",
)
DELONG_REFERENCE = _reference(
    ReferenceKind.DOI,
    "DeLong ER, DeLong DM, Clarke-Pearson DL. Biometrics. 1988;44:837-845.",
    doi="10.2307/2531595",
    url="https://doi.org/10.2307/2531595",
)
TRUCHON_REFERENCE = _reference(
    ReferenceKind.DOI,
    "Truchon JF, Bayly CI. J Chem Inf Model. 2007;47:488-508.",
    doi="10.1021/ci600426e",
    url="https://doi.org/10.1021/ci600426e",
)
RDKIT_BEDROC_REFERENCE = _reference(
    ReferenceKind.OFFICIAL_IMPLEMENTATION,
    "RDKit rdkit.ML.Scoring.Scoring.CalcBEDROC official implementation.",
    url="https://www.rdkit.org/docs/source/rdkit.ML.Scoring.Scoring.html",
)
SEIDEL_REFERENCE = _reference(
    ReferenceKind.DOI,
    "Seidel T et al. Drug Discovery Today: Technologies. 2010.",
    doi="10.1016/j.ddtec.2010.11.004",
    url="https://doi.org/10.1016/j.ddtec.2010.11.004",
)


def _range(lower: float | None, upper: float | None, description: str) -> NumericRange:
    return NumericRange(lower=lower, upper=upper, description=description)


def _metric(
    metric_id: MetricId,
    name: str,
    formula: str | None,
    symbols: Mapping[str, str],
    input_type: MetricInputType,
    direction: MetricDirection,
    valid_range: NumericRange,
    oracle_id: str,
    *,
    aliases: tuple[str, ...] = (),
    parameters: Mapping[str, object] | None = None,
    references: tuple[MetricReference, ...] = (SKLEARN_CLASSIFICATION_REFERENCE,),
    edge_cases: tuple[str, ...] = ("Undefined denominators produce an explicit undefined result.",),
    tolerance: float | None = 1e-12,
    availability: MetricAvailability = MetricAvailability.AVAILABLE,
    status_reason: str | None = None,
) -> MetricDefinition:
    return MetricDefinition(
        id=metric_id,
        canonical_name=name,
        aliases=aliases,
        formula=formula,
        symbols=symbols,
        input_type=input_type,
        direction=direction,
        valid_range=valid_range,
        parameters=parameters or {},
        references=references,
        edge_cases=edge_cases,
        oracle_id=oracle_id,
        tolerance=tolerance,
        availability=availability,
        status_reason=status_reason,
    )


def _ef_metric(metric_id: MetricId, percent: int, fraction: float) -> MetricDefinition:
    return _metric(
        metric_id,
        f"Enrichment factor at {percent}%",
        "Ht = ceil(f * D); EF_f = (Ha / Ht) / (A / D)",
        {
            "f": "screening fraction",
            "D": "database size",
            "A": "total actives",
            "Ht": "top-list size",
            "Ha": "actives in top list",
        },
        MetricInputType.HIT_LIST,
        MetricDirection.HIGHER_IS_BETTER,
        _range(0, None, "Non-negative; maximum depends on prevalence and top-list size."),
        "ef-fractions-v1",
        aliases=(f"EF{percent}%",),
        parameters={
            "fraction": fraction,
            "top_k": "ceil(f * D)",
            "ranking": "explicit score direction; best first",
            "tie_policy": (
                "exact-score ties use ascending stable parent molecule ID; no-hits rank last"
            ),
        },
        references=(SEIDEL_REFERENCE, TRUCHON_REFERENCE),
        edge_cases=(
            "D and A must be positive, and Ht is at least one for any positive fraction.",
            "Exact cutoff ties use deterministic parent-ID order; Task 15 implements this policy.",
        ),
    )


def _ranking_metrics(
    unit: NumericRange,
    count_symbols: Mapping[str, str],
) -> tuple[MetricDefinition, ...]:
    return (
        _metric(
            MetricId.ROC_CURVE,
            "Receiver operating characteristic curve",
            "ROC = {(FPR(t), TPR(t))}; TPR = TP / (TP + FN); FPR = FP / (FP + TN)",
            {**count_symbols, "t": "score threshold"},
            MetricInputType.CONTINUOUS_RANKING,
            MetricDirection.NOT_APPLICABLE,
            unit,
            "ranking-core-v1",
            aliases=("ROC curve",),
            references=(SKLEARN_ROC_REFERENCE,),
            edge_cases=(
                "Requires both classes and rankable scores; binary-only hit data are rejected.",
            ),
        ),
        _metric(
            MetricId.ROC_AUC,
            "Area under the ROC curve",
            "ROC-AUC = integral_0^1 TPR(FPR) dFPR, evaluated by trapezoidal integration",
            {"TPR": "true-positive rate", "FPR": "false-positive rate"},
            MetricInputType.CURVE,
            MetricDirection.HIGHER_IS_BETTER,
            unit,
            "ranking-core-v1",
            aliases=("ROC-AUC", "AUC-ROC"),
            references=(SKLEARN_ROC_REFERENCE,),
            edge_cases=("Requires both classes; direction is never silently inverted.",),
        ),
        _metric(
            MetricId.ROC_AUC_CI95,
            "ROC-AUC 95% confidence interval",
            "CI95 = clip_[0,1](ROC-AUC +/- z_0.975 * sqrt(Var_DeLong(ROC-AUC)))",
            {
                "z_0.975": "standard-normal 97.5th percentile",
                "Var_DeLong": "DeLong variance estimate",
            },
            MetricInputType.CONTINUOUS_RANKING,
            MetricDirection.NOT_APPLICABLE,
            unit,
            "ranking-core-v1",
            aliases=("AUC 95% CI",),
            parameters={"confidence_level": 0.95, "method": "DeLong v1"},
            references=(DELONG_REFERENCE,),
            edge_cases=("Unsupported covariance yields undefined; bounds are clipped to [0,1].",),
        ),
        _metric(
            MetricId.PR_CURVE,
            "Precision-recall curve",
            "PR = {(R(t), P(t))}; R = TP / (TP + FN); P = TP / (TP + FP)",
            {**count_symbols, "t": "score threshold", "R": "recall", "P": "precision"},
            MetricInputType.CONTINUOUS_RANKING,
            MetricDirection.NOT_APPLICABLE,
            unit,
            "ranking-core-v1",
            aliases=("PR curve",),
            references=(SKLEARN_PR_REFERENCE,),
            edge_cases=("Requires positives; an empty predicted-positive endpoint is explicit.",),
        ),
        _metric(
            MetricId.AVERAGE_PRECISION,
            "Average Precision",
            "AP = sum_n ((R_n - R_{n-1}) * P_n)",
            {"R_n": "recall at operating point n", "P_n": "precision at point n"},
            MetricInputType.CONTINUOUS_RANKING,
            MetricDirection.HIGHER_IS_BETTER,
            unit,
            "ranking-core-v1",
            aliases=("AP",),
            references=(SKLEARN_PR_REFERENCE,),
            edge_cases=("non-interpolated", "AP is not a synonym for trapezoidal PR-AUC."),
        ),
        _metric(
            MetricId.PR_AUC_TRAPEZOIDAL,
            "PR-AUC",
            (
                "PR-AUC = sum_n ((R_n - R_{n-1}) * (P_n + P_{n-1}) / 2), "
                "with curve orientation normalized before trapezoidal integration"
            ),
            {"R_n": "recall at curve point n", "P_n": "precision at curve point n"},
            MetricInputType.CURVE,
            MetricDirection.HIGHER_IS_BETTER,
            unit,
            "ranking-core-v1",
            aliases=("Trapezoidal PR-AUC", "Area under precision-recall curve"),
            references=(SKLEARN_PR_REFERENCE,),
            edge_cases=("Reported exactly as PR-AUC and never as Average Precision.",),
        ),
    )


def _classification_metrics(
    unit: NumericRange,
    count_symbols: Mapping[str, str],
) -> tuple[MetricDefinition, ...]:
    classification = MetricInputType.BINARY_CLASSIFICATION
    higher = MetricDirection.HIGHER_IS_BETTER
    oracle = "classification-threshold-v1"
    return (
        _count_metric(MetricId.TRUE_POSITIVES, "True positives", "TP", "y=1 and p=1"),
        _count_metric(MetricId.TRUE_NEGATIVES, "True negatives", "TN", "y=0 and p=0"),
        _count_metric(MetricId.FALSE_POSITIVES, "False positives", "FP", "y=0 and p=1"),
        _count_metric(MetricId.FALSE_NEGATIVES, "False negatives", "FN", "y=1 and p=0"),
        _metric(
            MetricId.SENSITIVITY,
            "Sensitivity / recall",
            "Sensitivity = Recall = TP / (TP + FN)",
            count_symbols,
            classification,
            higher,
            unit,
            oracle,
            aliases=("Sensitivity", "Recall", "TPR"),
        ),
        _metric(
            MetricId.SPECIFICITY,
            "Specificity",
            "Specificity = TN / (TN + FP)",
            count_symbols,
            classification,
            higher,
            unit,
            oracle,
            aliases=("TNR",),
        ),
        _metric(
            MetricId.PRECISION,
            "Precision / positive predictive value",
            "Precision = PPV = TP / (TP + FP)",
            count_symbols,
            classification,
            higher,
            unit,
            oracle,
            aliases=("Precision", "PPV"),
        ),
        _metric(
            MetricId.NPV,
            "Negative predictive value",
            "NPV = TN / (TN + FN)",
            count_symbols,
            classification,
            higher,
            unit,
            oracle,
            aliases=("NPV",),
        ),
        _metric(
            MetricId.ACCURACY,
            "Accuracy",
            "Accuracy = (TP + TN) / (TP + TN + FP + FN)",
            count_symbols,
            classification,
            higher,
            unit,
            oracle,
        ),
        _metric(
            MetricId.BALANCED_ACCURACY,
            "Balanced accuracy",
            "Balanced accuracy = (Sensitivity + Specificity) / 2",
            {
                **count_symbols,
                "Sensitivity": "true-positive rate",
                "Specificity": "true-negative rate",
            },
            classification,
            higher,
            unit,
            oracle,
        ),
        _metric(
            MetricId.F1,
            "F1 score",
            "F1 = 2 * TP / (2 * TP + FP + FN)",
            count_symbols,
            classification,
            higher,
            unit,
            oracle,
            aliases=("F1",),
        ),
        _metric(
            MetricId.MCC,
            "Matthews correlation coefficient",
            ("MCC = (TP * TN - FP * FN) / sqrt((TP + FP) * (TP + FN) * " "(TN + FP) * (TN + FN))"),
            count_symbols,
            classification,
            higher,
            _range(-1, 1, "Closed interval from complete disagreement to agreement."),
            oracle,
            aliases=("MCC",),
        ),
        _metric(
            MetricId.YOUDEN_J,
            "Youden J statistic",
            "Youden J = Sensitivity + Specificity - 1",
            {"Sensitivity": "true-positive rate", "Specificity": "true-negative rate"},
            classification,
            higher,
            _range(-1, 1, "Closed interval; zero denotes a chance-level operating point."),
            oracle,
            aliases=("Youden J",),
        ),
    )


def _count_metric(
    metric_id: MetricId,
    name: str,
    symbol: str,
    condition: str,
) -> MetricDefinition:
    return _metric(
        metric_id,
        name,
        f"{symbol} = count({condition})",
        {
            symbol: name.casefold(),
            "y": "experimental binary class",
            "p": "predicted binary class at the explicit threshold",
        },
        MetricInputType.BINARY_CLASSIFICATION,
        MetricDirection.NOT_APPLICABLE,
        _range(0, None, "Non-negative integer count."),
        "classification-threshold-v1",
        aliases=(symbol,),
        tolerance=0.0,
        edge_cases=("Predictions from scores require a threshold and explicit direction.",),
    )


def _early_recognition_metrics(unit: NumericRange) -> tuple[MetricDefinition, ...]:
    higher = MetricDirection.HIGHER_IS_BETTER
    return (
        _ef_metric(MetricId.EF_1_PERCENT, 1, 0.01),
        _ef_metric(MetricId.EF_2_PERCENT, 2, 0.02),
        _ef_metric(MetricId.EF_5_PERCENT, 5, 0.05),
        _ef_metric(MetricId.EF_10_PERCENT, 10, 0.10),
        _metric(
            MetricId.BEDROC,
            "Boltzmann-enhanced discrimination of ROC",
            (
                "denom = (1 / D) * (1 - exp(-alpha)) / (exp(alpha / D) - 1); "
                "RIE = sum_i exp(-alpha * r_i / D) / (A * denom); "
                "RIEmax = (1 - exp(-alpha * A / D)) / ((A / D) * (1 - exp(-alpha))); "
                "RIEmin = (1 - exp(alpha * A / D)) / ((A / D) * (1 - exp(alpha))); "
                "BEDROC = (RIE - RIEmin) / (RIEmax - RIEmin)"
            ),
            {
                "D": "ranked database size",
                "A": "number of actives",
                "r_i": "one-based rank of active i",
                "alpha": "required positive early-recognition parameter",
                "RIE": "robust initial enhancement",
            },
            MetricInputType.HIT_LIST,
            higher,
            unit,
            "bedroc-alpha20-v1",
            aliases=("BEDROC",),
            parameters={
                "alpha_required": True,
                "alpha_part_of_execution_display_id": True,
                "ranking": "explicit score direction; best first",
                "tie_policy": (
                    "exact-score ties use ascending stable parent molecule ID; no-hits rank last"
                ),
            },
            references=(TRUCHON_REFERENCE, RDKIT_BEDROC_REFERENCE),
            edge_cases=(
                "alpha must be finite and greater than zero.",
                "A=0 returns 0 for RDKit compatibility; A=D returns 1 but is non-discriminative.",
                "Exact-score ties use deterministic parent-ID order; Task 15 implements it.",
            ),
        ),
        _metric(
            MetricId.YIELD_OF_ACTIVES,
            "Yield of Actives",
            "Yield of Actives = Ha / Ht",
            {"Ha": "actives in the selected top list", "Ht": "top-list size"},
            MetricInputType.COUNTS,
            higher,
            unit,
            "ya-gh-cutoff-v1",
            aliases=("YA",),
            parameters={"requires_cutoff": True},
            references=(SEIDEL_REFERENCE,),
            edge_cases=("Ht must be positive; YA is precision and is not recall Ha / A.",),
        ),
        _metric(
            MetricId.GH_SCORE,
            "Güner-Henry score",
            "GH = (Ha / (4 * Ht * A)) * (3 * A + Ht) * (1 - (Ht - Ha) / (D - A))",
            {
                "D": "database size",
                "A": "total actives",
                "Ht": "selected hit-list size",
                "Ha": "actives in the selected hit list",
            },
            MetricInputType.COUNTS,
            higher,
            unit,
            "ya-gh-cutoff-v1",
            aliases=("GH",),
            parameters={"requires_cutoff": True},
            references=(SEIDEL_REFERENCE,),
            edge_cases=("Requires D > A > 0, Ht > 0, and 0 <= Ha <= min(Ht, A).",),
        ),
        _metric(
            MetricId.AAC,
            "AAC (definition unresolved)",
            None,
            {},
            MetricInputType.HIT_LIST,
            MetricDirection.NOT_APPLICABLE,
            _range(None, None, "Unavailable until an exact definition is approved."),
            "aac-blocked-v1",
            aliases=("AAC",),
            parameters={"owner_decision_required": True},
            references=(SEIDEL_REFERENCE,),
            edge_cases=("No numerical result may be emitted while this definition is blocked.",),
            tolerance=None,
            availability=MetricAvailability.BLOCKED,
            status_reason=(
                "AAC is ambiguous versus AUAC; the project owner must approve an exact "
                "definition and independent oracle before implementation."
            ),
        ),
    )


def _registry_entries() -> tuple[MetricDefinition, ...]:
    unit = _range(0, 1, "Closed unit interval.")
    counts = {
        "TP": "true positives",
        "TN": "true negatives",
        "FP": "false positives",
        "FN": "false negatives",
    }
    return (
        *_ranking_metrics(unit, counts),
        *_classification_metrics(unit, counts),
        *_early_recognition_metrics(unit),
    )


def _build_registry() -> Mapping[MetricId, MetricDefinition]:
    entries = _registry_entries()
    registry = {entry.id: entry for entry in entries}
    if len(registry) != len(entries) or set(registry) != set(MetricId):
        raise RuntimeError("Metric registry IDs must be unique and complete.")
    seen: set[str] = set()
    for entry in entries:
        names = {name.casefold() for name in (entry.canonical_name, *entry.aliases)}
        if seen.intersection(names):
            raise RuntimeError(f"Duplicate metric name or alias near {entry.id.value}.")
        seen.update(names)
    return MappingProxyType(registry)


METRIC_REGISTRY = _build_registry()

REQUIRED_METRIC_COVERAGE: Mapping[str, MetricId] = MappingProxyType(
    {
        "ROC curve": MetricId.ROC_CURVE,
        "ROC-AUC": MetricId.ROC_AUC,
        "ROC-AUC 95% CI": MetricId.ROC_AUC_CI95,
        "PR curve": MetricId.PR_CURVE,
        "Average Precision": MetricId.AVERAGE_PRECISION,
        "PR-AUC": MetricId.PR_AUC_TRAPEZOIDAL,
        "TP": MetricId.TRUE_POSITIVES,
        "TN": MetricId.TRUE_NEGATIVES,
        "FP": MetricId.FALSE_POSITIVES,
        "FN": MetricId.FALSE_NEGATIVES,
        "Sensitivity": MetricId.SENSITIVITY,
        "Recall": MetricId.SENSITIVITY,
        "Specificity": MetricId.SPECIFICITY,
        "Precision": MetricId.PRECISION,
        "PPV": MetricId.PRECISION,
        "NPV": MetricId.NPV,
        "Accuracy": MetricId.ACCURACY,
        "Balanced accuracy": MetricId.BALANCED_ACCURACY,
        "F1": MetricId.F1,
        "MCC": MetricId.MCC,
        "Youden J": MetricId.YOUDEN_J,
        "EF1%": MetricId.EF_1_PERCENT,
        "EF2%": MetricId.EF_2_PERCENT,
        "EF5%": MetricId.EF_5_PERCENT,
        "EF10%": MetricId.EF_10_PERCENT,
        "BEDROC": MetricId.BEDROC,
        "Yield of Actives": MetricId.YIELD_OF_ACTIVES,
        "YA": MetricId.YIELD_OF_ACTIVES,
        "GH": MetricId.GH_SCORE,
        "AAC": MetricId.AAC,
    }
)


def lookup_metric(metric_id: MetricId | str) -> MetricDefinition:
    """Return one immutable definition by its versioned identifier."""

    normalized = metric_id if isinstance(metric_id, MetricId) else MetricId(metric_id)
    return METRIC_REGISTRY[normalized]


def list_metrics() -> tuple[MetricDefinition, ...]:
    """Return registry definitions in stable identifier declaration order."""

    return tuple(METRIC_REGISTRY[metric_id] for metric_id in MetricId)


def load_oracle_catalog(path: Path) -> MetricOracleCatalog:
    """Load bounded UTF-8 JSON and validate schema plus registry consistency."""

    payload = path.read_bytes()
    if len(payload) > _MAX_ORACLE_BYTES:
        raise ValueError("Metric oracle catalog exceeds the 1 MiB safety limit.")
    try:
        decoded = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Metric oracle catalog must be UTF-8 JSON.") from None
    try:
        parsed = json.loads(
            decoded,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_reject_duplicate_json_keys,
        )
    except json.JSONDecodeError as exc:
        raise ValueError(
            "Metric oracle catalog is not valid strict JSON "
            f"(line={exc.lineno}, column={exc.colno})."
        ) from None
    except _StrictJSONError as exc:
        raise ValueError(f"Metric oracle catalog is not valid strict JSON ({exc}).") from None
    try:
        catalog = MetricOracleCatalog.model_validate(parsed)
    except ValidationError as exc:
        raise _sanitized_catalog_validation_error(exc) from None
    _validate_catalog_against_registry(catalog)
    return catalog


def _sanitized_catalog_validation_error(error: ValidationError) -> ValueError:
    details = error.errors(include_url=False, include_context=True, include_input=False)
    first = details[0] if details else {}
    location = _safe_validation_location(first.get("loc", ()))
    error_type = first.get("type", "validation_error")
    if not isinstance(error_type, str) or not error_type.replace("_", "").isalnum():
        error_type = "validation_error"
    category = _safe_validation_category(first)
    return ValueError(
        f"Metric oracle catalog validation failed: {category} "
        f"(type={error_type}, location={location}, errors={error.error_count()})."
    )


def _safe_validation_location(value: object) -> str:
    if not isinstance(value, tuple):
        return "catalog"
    parts: list[str] = []
    for item in value:
        if isinstance(item, int) and not isinstance(item, bool):
            parts.append(f"[{item}]")
        elif isinstance(item, str) and item in _SAFE_VALIDATION_LOCATIONS:
            parts.append(item)
        else:
            parts.append("<field>")
    return ".".join(parts).replace(".[", "[") or "catalog"


def _safe_validation_category(detail: Mapping[str, object]) -> str:
    context = detail.get("ctx")
    if isinstance(context, Mapping):
        reason = str(context.get("error", "")).casefold()
        if "snapshot" in reason or "contract" in reason:
            return "frozen scientific snapshot drift"
    return "structural error"


def _validate_catalog_against_registry(catalog: MetricOracleCatalog) -> None:
    datasets = {dataset.id: dataset for dataset in catalog.datasets}
    for metric_id, definition in METRIC_REGISTRY.items():
        dataset = datasets.get(definition.oracle_id)
        if dataset is None:
            raise ValueError(f"Unknown oracle ID for {metric_id.value}.")
        if definition.availability is MetricAvailability.BLOCKED:
            if metric_id not in dataset.blocked_metrics:
                raise ValueError("Blocked metric must have blocked oracle metadata.")
        elif dataset.tolerances.get(metric_id) != definition.tolerance:
            raise ValueError("Registry and oracle tolerances must match exactly.")


def _reject_json_constant(value: str) -> None:
    del value
    raise _StrictJSONError("non-standard JSON constant")


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _StrictJSONError("duplicate object key")
        result[key] = value
    return result


__all__ = [
    "METRIC_REGISTRY",
    "ORACLE_SCHEMA_VERSION",
    "REQUIRED_METRIC_COVERAGE",
    "MetricAvailability",
    "MetricDefinition",
    "MetricDirection",
    "MetricId",
    "MetricInputType",
    "MetricOracleCatalog",
    "MetricReference",
    "NumericRange",
    "OracleDataset",
    "OracleSource",
    "OracleSourceKind",
    "ReferenceKind",
    "list_metrics",
    "load_oracle_catalog",
    "lookup_metric",
]
