from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from .reference_schema import MetricId, MetricOracleCatalog, OracleSourceKind

FROZEN_ORACLE_CATALOG_SHA256 = "19353f767ba1b82f058269e65ea63ca7fb81ceafd294648fad419691bc0e7561"


@dataclass(frozen=True, slots=True)
class FrozenSourceContract:
    kind: OracleSourceKind
    name: str
    version: str
    citation: str
    url: str
    accessed_on: str


@dataclass(frozen=True, slots=True)
class FrozenDatasetContract:
    source_ids: tuple[str, ...]
    metric_ids: frozenset[MetricId]
    inputs: Mapping[str, object]


FROZEN_SOURCE_ORDER = (
    "manual-rational-2026-09-01",
    "manual-delong-2026-09-01",
    "rdkit-2026.03.5",
    "scikit-learn-1.8.0",
)

FROZEN_SOURCE_CONTRACTS: Mapping[str, FrozenSourceContract] = MappingProxyType(
    {
        "manual-rational-2026-09-01": FrozenSourceContract(
            kind=OracleSourceKind.MANUAL,
            name="Independent rational-arithmetic calculations",
            version="1",
            citation=(
                "Hand calculations from the frozen formulas, independently recorded before "
                "metric implementation."
            ),
            url="https://docs.python.org/3/library/fractions.html",
            accessed_on="2026-09-01",
        ),
        "manual-delong-2026-09-01": FrozenSourceContract(
            kind=OracleSourceKind.PUBLICATION,
            name="DeLong covariance calculation",
            version="1988 formula",
            citation=(
                "DeLong ER, DeLong DM, Clarke-Pearson DL. Comparing the areas under two or "
                "more correlated ROC curves. Biometrics. 1988;44:837-845."
            ),
            url="https://doi.org/10.2307/2531595",
            accessed_on="2026-09-01",
        ),
        "rdkit-2026.03.5": FrozenSourceContract(
            kind=OracleSourceKind.OFFICIAL_IMPLEMENTATION,
            name="RDKit CalcBEDROC",
            version="2026.03.5",
            citation="RDKit rdkit.ML.Scoring.Scoring.CalcBEDROC official implementation.",
            url="https://www.rdkit.org/docs/source/rdkit.ML.Scoring.Scoring.html",
            accessed_on="2026-09-01",
        ),
        "scikit-learn-1.8.0": FrozenSourceContract(
            kind=OracleSourceKind.OFFICIAL_IMPLEMENTATION,
            name="scikit-learn metrics",
            version="1.8.0",
            citation=(
                "scikit-learn official roc_curve, roc_auc_score, precision_recall_curve, "
                "average_precision_score, and auc implementations."
            ),
            url="https://scikit-learn.org/stable/api/sklearn.metrics.html",
            accessed_on="2026-09-01",
        ),
    }
)

_RANKING_METRICS = frozenset(
    {
        MetricId.ROC_CURVE,
        MetricId.ROC_AUC,
        MetricId.ROC_AUC_CI95,
        MetricId.PR_CURVE,
        MetricId.AVERAGE_PRECISION,
        MetricId.PR_AUC_TRAPEZOIDAL,
    }
)
_CLASSIFICATION_METRICS = frozenset(
    {
        MetricId.TRUE_POSITIVES,
        MetricId.TRUE_NEGATIVES,
        MetricId.FALSE_POSITIVES,
        MetricId.FALSE_NEGATIVES,
        MetricId.SENSITIVITY,
        MetricId.SPECIFICITY,
        MetricId.PRECISION,
        MetricId.NPV,
        MetricId.ACCURACY,
        MetricId.BALANCED_ACCURACY,
        MetricId.F1,
        MetricId.MCC,
        MetricId.YOUDEN_J,
    }
)
_EF_METRICS = frozenset(
    {
        MetricId.EF_1_PERCENT,
        MetricId.EF_2_PERCENT,
        MetricId.EF_5_PERCENT,
        MetricId.EF_10_PERCENT,
    }
)

FROZEN_DATASET_ORDER = (
    "ranking-core-v1",
    "classification-threshold-v1",
    "ya-gh-cutoff-v1",
    "ef-fractions-v1",
    "bedroc-alpha20-v1",
    "aac-blocked-v1",
)


def _inputs(**values: object) -> Mapping[str, object]:
    return MappingProxyType(dict(sorted(values.items())))


FROZEN_DATASET_CONTRACTS: Mapping[str, FrozenDatasetContract] = MappingProxyType(
    {
        "ranking-core-v1": FrozenDatasetContract(
            source_ids=("scikit-learn-1.8.0", "manual-delong-2026-09-01"),
            metric_ids=_RANKING_METRICS,
            inputs=_inputs(
                y_true=(0, 0, 1, 1),
                scores=(0.1, 0.4, 0.35, 0.8),
                score_direction="higher_is_better",
            ),
        ),
        "classification-threshold-v1": FrozenDatasetContract(
            source_ids=("manual-rational-2026-09-01",),
            metric_ids=_CLASSIFICATION_METRICS,
            inputs=_inputs(
                y_true=(0, 0, 1, 1),
                scores=(0.1, 0.4, 0.35, 0.8),
                threshold=0.5,
                score_direction="higher_is_better",
            ),
        ),
        "ya-gh-cutoff-v1": FrozenDatasetContract(
            source_ids=("manual-rational-2026-09-01",),
            metric_ids=frozenset({MetricId.YIELD_OF_ACTIVES, MetricId.GH_SCORE}),
            inputs=_inputs(D=10, A=3, active_ranks=(1, 2, 6), Ht=2, Ha=2),
        ),
        "ef-fractions-v1": FrozenDatasetContract(
            source_ids=("manual-rational-2026-09-01",),
            metric_ids=_EF_METRICS,
            inputs=_inputs(D=100, A=5, active_ranks=(1, 2, 5, 10, 50)),
        ),
        "bedroc-alpha20-v1": FrozenDatasetContract(
            source_ids=("rdkit-2026.03.5",),
            metric_ids=frozenset({MetricId.BEDROC}),
            inputs=_inputs(D=10, A=2, active_ranks=(1, 4), alpha=20.0),
        ),
        "aac-blocked-v1": FrozenDatasetContract(
            source_ids=("manual-rational-2026-09-01",),
            metric_ids=frozenset({MetricId.AAC}),
            inputs=_inputs(),
        ),
    }
)


def validate_catalog_contracts(catalog: MetricOracleCatalog) -> None:
    """Enforce the exact v1 scientific identity and provenance snapshot."""

    if tuple(source.id for source in catalog.sources) != FROZEN_SOURCE_ORDER:
        raise ValueError("Oracle sources do not match the frozen scientific snapshot.")
    if tuple(dataset.id for dataset in catalog.datasets) != FROZEN_DATASET_ORDER:
        raise ValueError("Oracle dataset IDs do not match the frozen scientific snapshot.")
    for source in catalog.sources:
        if not _source_matches(source, FROZEN_SOURCE_CONTRACTS[source.id]):
            raise ValueError(f"Oracle source {source.id!r} drifted from the frozen snapshot.")
    for dataset in catalog.datasets:
        contract = FROZEN_DATASET_CONTRACTS[dataset.id]
        metrics = frozenset((*dataset.expected, *dataset.blocked_metrics))
        if dataset.source_ids != contract.source_ids or metrics != contract.metric_ids:
            raise ValueError(f"Oracle dataset {dataset.id!r} identity drifted from its contract.")
        if not _typed_equal(dataset.inputs, contract.inputs):
            raise ValueError(
                f"Oracle dataset {dataset.id!r} inputs drifted from the "
                "frozen scientific snapshot."
            )


def _source_matches(source: object, contract: FrozenSourceContract) -> bool:
    fields = ("kind", "name", "version", "citation", "url", "accessed_on")
    return all(getattr(source, field) == getattr(contract, field) for field in fields)


def _typed_equal(actual: object, expected: object) -> bool:
    if isinstance(actual, Mapping) and isinstance(expected, Mapping):
        return set(actual) == set(expected) and all(
            _typed_equal(actual[key], expected[key]) for key in actual
        )
    if isinstance(actual, Sequence) and not isinstance(actual, str | bytes | bytearray):
        if not isinstance(expected, Sequence) or isinstance(expected, str | bytes | bytearray):
            return False
        return len(actual) == len(expected) and all(
            _typed_equal(left, right) for left, right in zip(actual, expected)
        )
    return type(actual) is type(expected) and actual == expected


def canonical_catalog_sha256(payload: object) -> str:
    """Hash canonical JSON; whitespace and filesystem location never affect identity."""

    try:
        encoded = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("Oracle catalog digest requires strict finite JSON.") from exc
    return hashlib.sha256(encoded).hexdigest()


def validate_frozen_catalog_snapshot(payload: object) -> None:
    """Reject any scientific content that differs from the committed v1 snapshot."""

    if canonical_catalog_sha256(payload) != FROZEN_ORACLE_CATALOG_SHA256:
        raise ValueError(
            "Metric oracle catalog does not match the frozen scientific snapshot; "
            "scientific changes require a schema/version and contract update."
        )


__all__ = [
    "FROZEN_DATASET_CONTRACTS",
    "FROZEN_DATASET_ORDER",
    "FROZEN_ORACLE_CATALOG_SHA256",
    "FROZEN_SOURCE_CONTRACTS",
    "FROZEN_SOURCE_ORDER",
    "FrozenDatasetContract",
    "FrozenSourceContract",
    "canonical_catalog_sha256",
    "validate_catalog_contracts",
    "validate_frozen_catalog_snapshot",
]
