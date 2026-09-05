from importlib import import_module
from typing import TYPE_CHECKING, Any

from .datasets import (
    ColumnMapping,
    DatasetAuditResult,
    DatasetClass,
    DatasetColumn,
    DatasetIssue,
    DatasetIssueCode,
    DatasetIssueSeverity,
    DatasetMappingResult,
    DatasetRecord,
    DatasetRow,
    DatasetSourceFormat,
)
from .ids import EntityId
from .molecules import (
    ConformerRecord,
    LineageIndex,
    MicrospeciesRecord,
    MoleculeRecord,
    StereoisomerRecord,
)
from .pharmacophore import (
    HitStatus,
    PharmacophoreImportIssue,
    PharmacophoreImportProvenance,
    PharmacophoreImportResult,
    PharmacophoreIssueCode,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)
from .provenance import ProvenanceRecord
from .warnings import ScientificWarning, WarningCode

if TYPE_CHECKING:
    from .plots import (
        AxisSpecification,
        ExportFormat,
        FigureUnit,
        LegendSpecification,
        LineSpecification,
        LineStyle,
        PlotPresetId,
        PlotSpecification,
        PlotType,
        StatisticalAnnotation,
    )
    from .validation import (
        ConfusionMetrics,
        RocPoint,
        RocResult,
        ThresholdCandidate,
        ThresholdMode,
        ThresholdResult,
        ValidationInput,
        ValidationSample,
        ValidationWarning,
        ValidationWarningCode,
    )

__all__ = [
    "ColumnMapping",
    "AxisSpecification",
    "ConformerRecord",
    "ConfusionMetrics",
    "DatasetAuditResult",
    "DatasetClass",
    "DatasetColumn",
    "DatasetIssue",
    "DatasetIssueCode",
    "DatasetIssueSeverity",
    "DatasetMappingResult",
    "DatasetRecord",
    "DatasetRow",
    "DatasetSourceFormat",
    "EntityId",
    "ExportFormat",
    "FigureUnit",
    "HitStatus",
    "LineageIndex",
    "LegendSpecification",
    "LineSpecification",
    "LineStyle",
    "MicrospeciesRecord",
    "MoleculeRecord",
    "PharmacophoreImportIssue",
    "PharmacophoreImportProvenance",
    "PharmacophoreImportResult",
    "PharmacophoreIssueCode",
    "PharmacophoreObservation",
    "PharmacophoreSourceProvenance",
    "ProvenanceRecord",
    "PlotPresetId",
    "PlotSpecification",
    "PlotType",
    "ScientificWarning",
    "ResultState",
    "RocPoint",
    "RocResult",
    "ScoreDirection",
    "StereoisomerRecord",
    "StatisticalAnnotation",
    "ThresholdCandidate",
    "ThresholdMode",
    "ThresholdResult",
    "ValidationInput",
    "ValidationSample",
    "ValidationWarning",
    "ValidationWarningCode",
    "WarningCode",
]

_PLOT_EXPORTS = frozenset(
    {
        "AxisSpecification",
        "ExportFormat",
        "FigureUnit",
        "LegendSpecification",
        "LineSpecification",
        "LineStyle",
        "PlotPresetId",
        "PlotSpecification",
        "PlotType",
        "StatisticalAnnotation",
    }
)
_VALIDATION_EXPORTS = frozenset(
    {
        "ConfusionMetrics",
        "RocPoint",
        "RocResult",
        "ThresholdCandidate",
        "ThresholdMode",
        "ThresholdResult",
        "ValidationInput",
        "ValidationSample",
        "ValidationWarning",
        "ValidationWarningCode",
    }
)


def __getattr__(name: str) -> Any:
    # These models depend on validation.collapse, which imports the basic domain records.
    if name in _PLOT_EXPORTS:
        return getattr(import_module(".plots", __name__), name)
    if name in _VALIDATION_EXPORTS:
        return getattr(import_module(".validation", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
