from typing import TYPE_CHECKING

from .collapse import (
    INPUT_EVIDENCE_SCHEMA_VERSION,
    AggregationPolicy,
    AggregationUnit,
    ParentPharmacophoreResult,
    calculate_input_evidence_sha256,
    collapse_to_parent,
    verify_input_evidence,
)

if TYPE_CHECKING:
    from .classification import (
        ClassificationInputError,
        classification_from_predictions,
        classify_at_threshold,
        classify_by_hit_status,
    )
    from .roc import InsufficientRankingDataError, run_roc_analysis
    from .thresholds import ThresholdSelectionError, select_threshold
from .reference_registry import (
    METRIC_REGISTRY,
    ORACLE_SCHEMA_VERSION,
    REQUIRED_METRIC_COVERAGE,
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
    list_metrics,
    load_oracle_catalog,
    lookup_metric,
)


def __getattr__(name: str) -> object:
    """Lazily expose Task 14 functions without a domain/collapse import cycle."""

    if name in {
        "ClassificationInputError",
        "classification_from_predictions",
        "classify_at_threshold",
        "classify_by_hit_status",
    }:
        from . import classification

        return getattr(classification, name)
    if name in {"InsufficientRankingDataError", "run_roc_analysis"}:
        from . import roc

        return getattr(roc, name)
    if name in {"ThresholdSelectionError", "select_threshold"}:
        from . import thresholds

        return getattr(thresholds, name)
    raise AttributeError(name)


__all__ = [
    "AggregationPolicy",
    "AggregationUnit",
    "ClassificationInputError",
    "INPUT_EVIDENCE_SCHEMA_VERSION",
    "METRIC_REGISTRY",
    "ORACLE_SCHEMA_VERSION",
    "ParentPharmacophoreResult",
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
    "InsufficientRankingDataError",
    "calculate_input_evidence_sha256",
    "collapse_to_parent",
    "classification_from_predictions",
    "classify_at_threshold",
    "classify_by_hit_status",
    "list_metrics",
    "load_oracle_catalog",
    "lookup_metric",
    "run_roc_analysis",
    "select_threshold",
    "ThresholdSelectionError",
    "verify_input_evidence",
]
