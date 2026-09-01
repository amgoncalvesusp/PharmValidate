from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import date
from enum import Enum
from types import MappingProxyType
from typing import Any, Self
from urllib.parse import urlparse

from pydantic import Field, ValidationInfo, field_serializer, field_validator, model_validator

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value

ORACLE_SCHEMA_VERSION = "1.0.0"
DOI_PATTERN = re.compile(r"^10\.\d{4,9}/\S+$")


class MetricId(str, Enum):
    ROC_CURVE = "pharmvalidate.metric.roc_curve.v1"
    ROC_AUC = "pharmvalidate.metric.roc_auc.v1"
    ROC_AUC_CI95 = "pharmvalidate.metric.roc_auc_ci95.v1"
    PR_CURVE = "pharmvalidate.metric.pr_curve.v1"
    AVERAGE_PRECISION = "pharmvalidate.metric.average_precision.v1"
    PR_AUC_TRAPEZOIDAL = "pharmvalidate.metric.pr_auc_trapezoidal.v1"
    CONFUSION_COUNTS = "pharmvalidate.metric.confusion_counts.v1"
    SENSITIVITY = "pharmvalidate.metric.sensitivity.v1"
    SPECIFICITY = "pharmvalidate.metric.specificity.v1"
    PRECISION = "pharmvalidate.metric.precision.v1"
    NPV = "pharmvalidate.metric.npv.v1"
    ACCURACY = "pharmvalidate.metric.accuracy.v1"
    BALANCED_ACCURACY = "pharmvalidate.metric.balanced_accuracy.v1"
    F1 = "pharmvalidate.metric.f1.v1"
    MCC = "pharmvalidate.metric.mcc.v1"
    YOUDEN_J = "pharmvalidate.metric.youden_j.v1"
    EF_1_PERCENT = "pharmvalidate.metric.ef_1_percent.v1"
    EF_2_PERCENT = "pharmvalidate.metric.ef_2_percent.v1"
    EF_5_PERCENT = "pharmvalidate.metric.ef_5_percent.v1"
    EF_10_PERCENT = "pharmvalidate.metric.ef_10_percent.v1"
    BEDROC = "pharmvalidate.metric.bedroc.v1"
    YIELD_OF_ACTIVES = "pharmvalidate.metric.yield_of_actives.v1"
    GH_SCORE = "pharmvalidate.metric.gh.v1"
    AAC = "pharmvalidate.metric.aac.v1"


class MetricInputType(str, Enum):
    CONTINUOUS_RANKING = "continuous_ranking"
    CURVE = "curve"
    BINARY_CLASSIFICATION = "binary_classification"
    HIT_LIST = "hit_list"
    COUNTS = "counts"


class MetricDirection(str, Enum):
    HIGHER_IS_BETTER = "higher_is_better"
    NOT_APPLICABLE = "not_applicable"


class MetricAvailability(str, Enum):
    AVAILABLE = "available"
    BLOCKED = "blocked"


class ReferenceKind(str, Enum):
    DOI = "doi"
    OFFICIAL_IMPLEMENTATION = "official_implementation"
    PUBLICATION = "publication"


class OracleSourceKind(str, Enum):
    MANUAL = "manual"
    OFFICIAL_IMPLEMENTATION = "official_implementation"
    PUBLICATION = "publication"


class FrozenRegistryModel(FrozenDomainModel):
    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        """Return a fully validated copy; unchecked updates are forbidden."""

        payload = self.model_dump(mode="json", round_trip=True)
        if update:
            payload.update({key: _json_ready(value, deep=deep) for key, value in update.items()})
        return type(self).model_validate(payload)


class NumericRange(FrozenRegistryModel):
    lower: float | None = None
    upper: float | None = None
    lower_inclusive: bool = True
    upper_inclusive: bool = True
    description: str

    @field_validator("lower", "upper", mode="before")
    @classmethod
    def _numeric_bound(cls, value: object) -> object:
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
            raise ValueError("Range bounds must be real JSON numbers.")
        return value

    @field_validator("lower", "upper")
    @classmethod
    def _finite_bound(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Range bounds must be finite.")
        return value

    @field_validator("description")
    @classmethod
    def _range_description(cls, value: str) -> str:
        return _required_text(value, field_name="range description")

    @model_validator(mode="after")
    def _ordered(self) -> NumericRange:
        if self.lower is not None and self.upper is not None and self.lower > self.upper:
            raise ValueError("Range lower bound cannot exceed its upper bound.")
        return self


class MetricReference(FrozenRegistryModel):
    kind: ReferenceKind
    citation: str
    doi: str | None = None
    url: str | None = None

    @field_validator("citation")
    @classmethod
    def _citation(cls, value: str) -> str:
        return _required_text(value, field_name="citation")

    @field_validator("doi")
    @classmethod
    def _doi(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not DOI_PATTERN.fullmatch(normalized):
            raise ValueError("DOI must use the canonical 10.xxxx/suffix form.")
        return normalized

    @field_validator("url")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return None if value is None else _https_url(value, field_name="reference URL")

    @model_validator(mode="after")
    def _located(self) -> MetricReference:
        if self.doi is None and self.url is None:
            raise ValueError("A reference must include a DOI or authoritative URL.")
        if self.kind is ReferenceKind.DOI and self.doi is None:
            raise ValueError("A DOI reference must include its canonical DOI.")
        if self.kind is ReferenceKind.OFFICIAL_IMPLEMENTATION and self.url is None:
            raise ValueError("An official implementation reference requires its HTTPS URL.")
        return self


class MetricDefinition(FrozenRegistryModel):
    id: MetricId
    canonical_name: str
    aliases: tuple[str, ...] = ()
    formula: str | None
    symbols: Mapping[str, str]
    input_type: MetricInputType
    direction: MetricDirection
    valid_range: NumericRange
    parameters: Mapping[str, object] = Field(default_factory=dict)
    references: tuple[MetricReference, ...]
    edge_cases: tuple[str, ...]
    oracle_id: str
    tolerance: float | None
    availability: MetricAvailability = MetricAvailability.AVAILABLE
    status_reason: str | None = None

    @field_validator("canonical_name", "oracle_id")
    @classmethod
    def _text(cls, value: str, info: ValidationInfo) -> str:
        return _required_text(value, field_name=info.field_name or "registry field")

    @field_validator("formula", "status_reason")
    @classmethod
    def _optional_text(cls, value: str | None, info: ValidationInfo) -> str | None:
        return (
            None
            if value is None
            else _required_text(value, field_name=info.field_name or "registry field")
        )

    @field_validator("aliases", "edge_cases")
    @classmethod
    def _text_sequence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(_required_text(item, field_name="sequence item") for item in value)
        if len({item.casefold() for item in normalized}) != len(normalized):
            raise ValueError("Registry text sequences cannot contain duplicates.")
        return normalized

    @field_validator("symbols", mode="before")
    @classmethod
    def _symbols(cls, value: object) -> Mapping[str, str]:
        if not isinstance(value, Mapping):
            raise ValueError("symbols must be a mapping.")
        normalized: dict[str, str] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not isinstance(item, str):
                raise ValueError("Symbol names and definitions must be strings.")
            symbol = _required_text(key, field_name="symbol")
            if symbol in normalized:
                raise ValueError("Normalized symbol names must be unique.")
            normalized[symbol] = _required_text(
                item,
                field_name="symbol definition",
            )
        return MappingProxyType(dict(sorted(normalized.items())))

    @field_validator("symbols", mode="after")
    @classmethod
    def _refreeze_symbols(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("parameters", mode="before")
    @classmethod
    def _parameters(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="parameters")

    @field_validator("parameters", mode="after")
    @classmethod
    def _refreeze_parameters(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="parameters")

    @field_validator("tolerance", mode="before")
    @classmethod
    def _numeric_tolerance(cls, value: object) -> object:
        if value is not None and (isinstance(value, bool) or not isinstance(value, int | float)):
            raise ValueError("Tolerance must be a real JSON number.")
        return value

    @field_validator("tolerance")
    @classmethod
    def _finite_tolerance(cls, value: float | None) -> float | None:
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError("Tolerance must be finite and non-negative.")
        return value

    @model_validator(mode="after")
    def _status(self) -> MetricDefinition:
        names = (self.canonical_name, *self.aliases)
        if len({name.casefold() for name in names}) != len(names):
            raise ValueError("Canonical name and aliases must be distinct.")
        if not self.references or not self.edge_cases:
            raise ValueError("Every metric requires references and edge-case behavior.")
        if self.availability is MetricAvailability.AVAILABLE:
            if self.formula is None or not self.symbols or self.tolerance is None:
                raise ValueError("Available metrics require formula, symbols, and tolerance.")
            if self.status_reason is not None:
                raise ValueError("Available metrics cannot carry a blocked reason.")
        elif self.formula is not None or self.tolerance is not None or not self.status_reason:
            raise ValueError("Blocked metrics require a reason and no formula or tolerance.")
        return self

    @field_serializer("symbols")
    def _serialize_symbols(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(value)

    @field_serializer("parameters")
    def _serialize_parameters(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class OracleSource(FrozenRegistryModel):
    id: str
    kind: OracleSourceKind
    name: str
    version: str
    citation: str
    url: str
    accessed_on: str

    @field_validator("id", "name", "version", "citation")
    @classmethod
    def _text(cls, value: str, info: ValidationInfo) -> str:
        return _required_text(value, field_name=info.field_name or "oracle source field")

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _https_url(value, field_name="oracle source URL")

    @field_validator("accessed_on")
    @classmethod
    def _date(cls, value: str) -> str:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("accessed_on must use YYYY-MM-DD.")
        try:
            date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("accessed_on must be a real calendar date.") from exc
        return value


class OracleDataset(FrozenRegistryModel):
    id: str
    source_ids: tuple[str, ...]
    inputs: Mapping[str, object]
    expected: Mapping[MetricId, object]
    tolerances: Mapping[MetricId, float]
    auxiliary_expected: Mapping[str, object] = Field(default_factory=dict)
    blocked_metrics: Mapping[MetricId, str] = Field(default_factory=dict)
    notes: tuple[str, ...]

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        return _required_text(value, field_name="oracle dataset ID")

    @field_validator("source_ids", "notes")
    @classmethod
    def _text_sequence(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(_required_text(item, field_name="oracle text") for item in value)
        if not normalized or len(set(normalized)) != len(normalized):
            raise ValueError("Oracle text sequences must be nonempty and unique.")
        return normalized

    @field_validator("inputs", "auxiliary_expected", mode="before")
    @classmethod
    def _numeric_mapping(cls, value: object, info: ValidationInfo) -> Mapping[str, object]:
        return _freeze_numeric_mapping(value, field_name=info.field_name or "numeric field")

    @field_validator("inputs", "auxiliary_expected", mode="after")
    @classmethod
    def _refreeze_numeric_mapping(
        cls,
        value: Mapping[str, object],
        info: ValidationInfo,
    ) -> Mapping[str, object]:
        return _freeze_numeric_mapping(value, field_name=info.field_name or "numeric field")

    @field_validator("expected", mode="before")
    @classmethod
    def _expected(cls, value: object) -> Mapping[MetricId, object]:
        return _freeze_expected(value)

    @field_validator("expected", mode="after")
    @classmethod
    def _refreeze_expected(cls, value: Mapping[MetricId, object]) -> Mapping[MetricId, object]:
        return _freeze_expected(value)

    @field_validator("tolerances", mode="before")
    @classmethod
    def _tolerances(cls, value: object) -> Mapping[MetricId, float]:
        return _freeze_tolerances(value)

    @field_validator("tolerances", mode="after")
    @classmethod
    def _refreeze_tolerances(cls, value: Mapping[MetricId, float]) -> Mapping[MetricId, float]:
        return _freeze_tolerances(value)

    @field_validator("blocked_metrics", mode="before")
    @classmethod
    def _blocked(cls, value: object) -> Mapping[MetricId, str]:
        if not isinstance(value, Mapping):
            raise ValueError("blocked_metrics must be a mapping.")
        normalized: dict[MetricId, str] = {}
        for key, item in value.items():
            if not isinstance(item, str):
                raise ValueError("Blocked oracle reasons must be strings.")
            normalized[MetricId(key)] = _required_text(item, field_name="blocked reason")
        return _metric_mapping_proxy(normalized)

    @field_validator("blocked_metrics", mode="after")
    @classmethod
    def _refreeze_blocked(cls, value: Mapping[MetricId, str]) -> Mapping[MetricId, str]:
        return _metric_mapping_proxy(value)

    @model_validator(mode="after")
    def _consistent(self) -> OracleDataset:
        if set(self.expected) != set(self.tolerances):
            raise ValueError("Every expected metric requires exactly one tolerance.")
        if set(self.expected).intersection(self.blocked_metrics):
            raise ValueError("A metric cannot be both expected and blocked.")
        if not self.expected and not self.blocked_metrics:
            raise ValueError("An oracle dataset must cover at least one metric.")
        return self

    @field_serializer("inputs", "auxiliary_expected")
    def _serialize_numeric(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    @field_serializer("expected")
    def _serialize_expected(self, value: Mapping[MetricId, object]) -> dict[str, object]:
        return {key.value: thaw_json_value(item) for key, item in value.items()}

    @field_serializer("tolerances")
    def _serialize_tolerances(self, value: Mapping[MetricId, float]) -> dict[str, float]:
        return {key.value: item for key, item in value.items()}

    @field_serializer("blocked_metrics")
    def _serialize_blocked(self, value: Mapping[MetricId, str]) -> dict[str, str]:
        return {key.value: item for key, item in value.items()}


class MetricOracleCatalog(FrozenRegistryModel):
    schema_version: str
    sources: tuple[OracleSource, ...]
    datasets: tuple[OracleDataset, ...]

    @field_validator("schema_version")
    @classmethod
    def _schema(cls, value: str) -> str:
        if value != ORACLE_SCHEMA_VERSION:
            raise ValueError(f"Unsupported oracle schema version: {value!r}.")
        return value

    @model_validator(mode="after")
    def _structural_consistency(self) -> MetricOracleCatalog:
        source_ids = [source.id for source in self.sources]
        dataset_ids = [dataset.id for dataset in self.datasets]
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("Oracle source IDs must be unique.")
        if len(dataset_ids) != len(set(dataset_ids)):
            raise ValueError("Oracle dataset IDs must be unique.")
        if any(not set(dataset.source_ids) <= set(source_ids) for dataset in self.datasets):
            raise ValueError("Oracle datasets must reference known sources.")
        covered = [
            metric_id
            for dataset in self.datasets
            for metric_id in (*dataset.expected, *dataset.blocked_metrics)
        ]
        if len(covered) != len(set(covered)) or set(covered) != set(MetricId):
            raise ValueError("Oracle coverage must match every metric exactly once.")
        return self


def _required_text(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be blank.")
    return normalized


def _https_url(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    parsed = urlparse(normalized)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError(f"{field_name} must be an absolute HTTPS URL.")
    return normalized


def _json_ready(value: object, *, deep: bool) -> object:
    if isinstance(value, FrozenDomainModel):
        return value.model_dump(mode="json", round_trip=True)
    if isinstance(value, Mapping):
        return {str(key): _json_ready(item, deep=deep) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return [_json_ready(item, deep=deep) for item in value]
    return deepcopy(value) if deep else value


def _freeze_numeric(value: object, *, field_name: str) -> object:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        raise ValueError(f"{field_name} may contain only finite numeric JSON trees.")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field_name} may contain only finite numbers.")
        return value
    if isinstance(value, Mapping):
        return _freeze_numeric_mapping(value, field_name=field_name)
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return tuple(_freeze_numeric(item, field_name=field_name) for item in value)
    raise ValueError(f"{field_name} may contain only finite numeric JSON trees.")


def _freeze_numeric_mapping(value: object, *, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a mapping.")
    normalized: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError(f"{field_name} keys must be nonblank strings.")
        normalized[key] = _freeze_numeric(item, field_name=field_name)
    return MappingProxyType(dict(sorted(normalized.items())))


def _freeze_expected(value: object) -> Mapping[MetricId, object]:
    if not isinstance(value, Mapping):
        raise ValueError("expected must be a mapping.")
    normalized = {
        MetricId(key): _freeze_numeric(item, field_name="expected") for key, item in value.items()
    }
    return _metric_mapping_proxy(normalized)


def _freeze_tolerances(value: object) -> Mapping[MetricId, float]:
    if not isinstance(value, Mapping):
        raise ValueError("tolerances must be a mapping.")
    normalized: dict[MetricId, float] = {}
    for key, item in value.items():
        if isinstance(item, bool) or not isinstance(item, int | float):
            raise ValueError("Oracle tolerances must be real JSON numbers.")
        number = float(item)
        if not math.isfinite(number) or number < 0:
            raise ValueError("Oracle tolerances must be finite and non-negative.")
        normalized[MetricId(key)] = number
    return _metric_mapping_proxy(normalized)


def _metric_mapping_proxy(value: Mapping[MetricId, Any]) -> Mapping[MetricId, Any]:
    return MappingProxyType(dict(sorted(value.items(), key=lambda pair: pair[0].value)))


__all__ = [
    "ORACLE_SCHEMA_VERSION",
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
]
