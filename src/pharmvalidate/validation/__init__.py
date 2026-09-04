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
    from .bedroc import BedrocResult, calculate_bedroc
    from .bootstrap import (
        BootstrapInputError,
        BootstrapMetric,
        BootstrapMetricsResult,
        BootstrapMetricSummary,
        bootstrap_metrics,
    )
    from .classification import (
        ClassificationInputError,
        classification_from_predictions,
        classify_at_threshold,
        classify_by_hit_status,
    )
    from .comparison import (
        ModelComparisonAlignmentError,
        ModelComparisonResult,
        ModelPerformanceRow,
        PairwiseModelComparison,
        compare_models,
    )
    from .delong import (
        DeLongAlignmentError,
        DeLongDegenerateError,
        DeLongInputError,
        DeLongPairwiseResult,
        DeLongRocAucCiResult,
        auc_confidence_interval,
        paired_delong_test,
    )
    from .enrichment import (
        DEFAULT_ENRICHMENT_FRACTIONS,
        EnrichmentEntry,
        EnrichmentInputError,
        EnrichmentResult,
        calculate_enrichment,
    )
    from .pharmacophore_metrics import (
        MetricUnavailableError,
        PharmacophoreMetricResult,
        UnavailableMetricResult,
        calculate_aac,
        calculate_pharmacophore_metrics,
        get_aac_status,
    )
    from .pr import PrPoint, PrResult, PrThresholdKind, run_pr_analysis
    from .robustness import RobustnessResult, run_robustness_analysis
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
    """Lazily expose validation engines without a domain/collapse import cycle."""

    if name in {"BedrocResult", "calculate_bedroc"}:
        from . import bedroc

        return getattr(bedroc, name)

    if name in {
        "BootstrapInputError",
        "BootstrapMetric",
        "BootstrapMetricSummary",
        "BootstrapMetricsResult",
        "bootstrap_metrics",
    }:
        from . import bootstrap

        return getattr(bootstrap, name)

    if name in {
        "ClassificationInputError",
        "classification_from_predictions",
        "classify_at_threshold",
        "classify_by_hit_status",
    }:
        from . import classification

        return getattr(classification, name)
    if name in {
        "ModelComparisonAlignmentError",
        "ModelComparisonResult",
        "ModelPerformanceRow",
        "PairwiseModelComparison",
        "compare_models",
    }:
        from . import comparison

        return getattr(comparison, name)
    if name in {
        "DeLongAlignmentError",
        "DeLongDegenerateError",
        "DeLongInputError",
        "DeLongPairwiseResult",
        "DeLongRocAucCiResult",
        "auc_confidence_interval",
        "paired_delong_test",
    }:
        from . import delong

        return getattr(delong, name)
    if name in {
        "DEFAULT_ENRICHMENT_FRACTIONS",
        "EnrichmentEntry",
        "EnrichmentInputError",
        "EnrichmentResult",
        "calculate_enrichment",
    }:
        from . import enrichment

        return getattr(enrichment, name)
    if name in {
        "MetricUnavailableError",
        "PharmacophoreMetricResult",
        "UnavailableMetricResult",
        "calculate_aac",
        "calculate_pharmacophore_metrics",
        "get_aac_status",
    }:
        from . import pharmacophore_metrics

        return getattr(pharmacophore_metrics, name)
    if name in {"PrPoint", "PrResult", "PrThresholdKind", "run_pr_analysis"}:
        from . import pr

        return getattr(pr, name)
    if name in {"RobustnessResult", "run_robustness_analysis"}:
        from . import robustness

        return getattr(robustness, name)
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
    "BedrocResult",
    "BootstrapInputError",
    "BootstrapMetric",
    "BootstrapMetricSummary",
    "BootstrapMetricsResult",
    "ClassificationInputError",
    "DEFAULT_ENRICHMENT_FRACTIONS",
    "DeLongAlignmentError",
    "DeLongDegenerateError",
    "DeLongInputError",
    "DeLongPairwiseResult",
    "DeLongRocAucCiResult",
    "EnrichmentEntry",
    "EnrichmentInputError",
    "EnrichmentResult",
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
    "MetricUnavailableError",
    "MetricOracleCatalog",
    "MetricReference",
    "ModelComparisonAlignmentError",
    "ModelComparisonResult",
    "ModelPerformanceRow",
    "NumericRange",
    "OracleDataset",
    "OracleSource",
    "OracleSourceKind",
    "PairwiseModelComparison",
    "PharmacophoreMetricResult",
    "PrPoint",
    "PrResult",
    "PrThresholdKind",
    "ReferenceKind",
    "RobustnessResult",
    "InsufficientRankingDataError",
    "auc_confidence_interval",
    "bootstrap_metrics",
    "calculate_input_evidence_sha256",
    "collapse_to_parent",
    "classification_from_predictions",
    "classify_at_threshold",
    "classify_by_hit_status",
    "compare_models",
    "list_metrics",
    "load_oracle_catalog",
    "lookup_metric",
    "paired_delong_test",
    "run_roc_analysis",
    "select_threshold",
    "ThresholdSelectionError",
    "UnavailableMetricResult",
    "verify_input_evidence",
    "calculate_aac",
    "calculate_bedroc",
    "calculate_enrichment",
    "calculate_pharmacophore_metrics",
    "get_aac_status",
    "run_pr_analysis",
    "run_robustness_analysis",
]
