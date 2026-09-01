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

from pydantic import (
    ConfigDict,
    Field,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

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
    TRUE_POSITIVES = "pharmvalidate.metric.true_positives.v1"
    TRUE_NEGATIVES = "pharmvalidate.metric.true_negatives.v1"
    FALSE_POSITIVES = "pharmvalidate.metric.false_positives.v1"
    FALSE_NEGATIVES = "pharmvalidate.metric.false_negatives.v1"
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
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        hide_input_in_errors=True,
    )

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
        field_name = info.field_name or "oracle field"
        if field_name == "inputs":
            return _freeze_input_mapping(value)
        return _freeze_numeric_mapping(value, field_name=field_name)

    @field_validator("inputs", "auxiliary_expected", mode="after")
    @classmethod
    def _refreeze_numeric_mapping(
        cls,
        value: Mapping[str, object],
        info: ValidationInfo,
    ) -> Mapping[str, object]:
        field_name = info.field_name or "oracle field"
        if field_name == "inputs":
            return _freeze_input_mapping(value)
        return _freeze_numeric_mapping(value, field_name=field_name)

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
            normalized[_metric_id(key)] = _required_text(item, field_name="blocked reason")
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
        _validate_oracle_inputs(self)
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
            raise ValueError("Unsupported oracle schema version.")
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
        from .reference_contracts import (
            validate_catalog_contracts,
            validate_frozen_catalog_snapshot,
        )

        validate_catalog_contracts(self)
        validate_frozen_catalog_snapshot(self.model_dump(mode="json"))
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


_RANKING_ORACLE_METRICS = frozenset(
    {
        MetricId.ROC_CURVE,
        MetricId.ROC_AUC,
        MetricId.ROC_AUC_CI95,
        MetricId.PR_CURVE,
        MetricId.AVERAGE_PRECISION,
        MetricId.PR_AUC_TRAPEZOIDAL,
    }
)
_CLASSIFICATION_ORACLE_METRICS = frozenset(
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
_EF_ORACLE_METRICS = frozenset(
    {
        MetricId.EF_1_PERCENT,
        MetricId.EF_2_PERCENT,
        MetricId.EF_5_PERCENT,
        MetricId.EF_10_PERCENT,
    }
)


def _validate_oracle_inputs(dataset: OracleDataset) -> None:
    metrics = frozenset((*dataset.expected, *dataset.blocked_metrics))
    if metrics == _RANKING_ORACLE_METRICS:
        _validate_binary_scores(dataset.inputs, require_both_classes=True, threshold=False)
    elif metrics == _CLASSIFICATION_ORACLE_METRICS:
        _validate_binary_scores(dataset.inputs, require_both_classes=False, threshold=True)
    elif metrics == _EF_ORACLE_METRICS:
        _validate_rank_inputs(dataset.inputs, extra_keys=())
    elif metrics == {MetricId.BEDROC}:
        _validate_rank_inputs(dataset.inputs, extra_keys=("alpha",))
        if _real_input(dataset.inputs, "alpha") <= 0:
            raise ValueError("BEDROC oracle alpha must be greater than zero.")
    elif metrics == {MetricId.YIELD_OF_ACTIVES, MetricId.GH_SCORE}:
        database_size, active_count, ranks = _validate_rank_inputs(
            dataset.inputs,
            extra_keys=("Ht", "Ha"),
        )
        hit_total = _positive_int_input(dataset.inputs, "Ht")
        hit_actives = _nonnegative_int_input(dataset.inputs, "Ha")
        if hit_total > database_size or hit_actives > min(active_count, hit_total):
            raise ValueError("YA/GH oracle hit-list counts are inconsistent.")
        if hit_actives != sum(rank <= hit_total for rank in ranks):
            raise ValueError("YA/GH Ha must match active ranks within Ht.")
    elif metrics == {MetricId.AAC}:
        _require_input_keys(dataset.inputs, set())
    else:
        raise ValueError("Unsupported metric-family combination in oracle dataset.")


def _validate_binary_scores(
    inputs: Mapping[str, object],
    *,
    require_both_classes: bool,
    threshold: bool,
) -> None:
    keys = {"y_true", "scores", "score_direction"}
    if threshold:
        keys.add("threshold")
    _require_input_keys(inputs, keys)
    labels = _integer_sequence(inputs, "y_true")
    scores = _real_sequence(inputs, "scores")
    if not labels or len(labels) != len(scores) or any(label not in {0, 1} for label in labels):
        raise ValueError("Ranking oracle labels must be binary and align with scores.")
    if require_both_classes and set(labels) != {0, 1}:
        raise ValueError("ROC oracle data require both experimental classes.")
    if inputs["score_direction"] not in {"higher_is_better", "lower_is_better"}:
        raise ValueError("Oracle score_direction must use a canonical exact value.")
    if threshold:
        _real_input(inputs, "threshold")


def _validate_rank_inputs(
    inputs: Mapping[str, object],
    *,
    extra_keys: tuple[str, ...],
) -> tuple[int, int, tuple[int, ...]]:
    _require_input_keys(inputs, {"D", "A", "active_ranks", *extra_keys})
    database_size = _positive_int_input(inputs, "D")
    active_count = _positive_int_input(inputs, "A")
    ranks = _integer_sequence(inputs, "active_ranks")
    if active_count > database_size or len(ranks) != active_count:
        raise ValueError("Oracle active count must match ranks and not exceed D.")
    if tuple(sorted(set(ranks))) != ranks or any(
        rank < 1 or rank > database_size for rank in ranks
    ):
        raise ValueError("Oracle active ranks must be unique, increasing, and inside [1,D].")
    return database_size, active_count, ranks


def _require_input_keys(inputs: Mapping[str, object], expected: set[str]) -> None:
    if set(inputs) != expected:
        raise ValueError("Oracle input keys do not match the frozen metric-family schema.")


def _integer_sequence(inputs: Mapping[str, object], key: str) -> tuple[int, ...]:
    value = inputs.get(key)
    if not isinstance(value, tuple) or any(
        isinstance(item, bool) or not isinstance(item, int) for item in value
    ):
        raise ValueError(f"Oracle input {key} must be an integer array.")
    return value


def _real_sequence(inputs: Mapping[str, object], key: str) -> tuple[float | int, ...]:
    value = inputs.get(key)
    if not isinstance(value, tuple) or any(
        isinstance(item, bool) or not isinstance(item, int | float) for item in value
    ):
        raise ValueError(f"Oracle input {key} must be a finite numeric array.")
    return value


def _real_input(inputs: Mapping[str, object], key: str) -> float | int:
    value = inputs.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"Oracle input {key} must be a finite real number.")
    return value


def _positive_int_input(inputs: Mapping[str, object], key: str) -> int:
    value = _nonnegative_int_input(inputs, key)
    if value == 0:
        raise ValueError(f"Oracle input {key} must be positive.")
    return value


def _nonnegative_int_input(inputs: Mapping[str, object], key: str) -> int:
    value = inputs.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"Oracle input {key} must be a non-negative integer.")
    return value


def _freeze_input(value: object) -> object:
    if isinstance(value, str):
        return _required_text(value, field_name="oracle input string")
    if isinstance(value, bool) or value is None:
        raise ValueError("inputs may contain only strings or finite numeric JSON trees.")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("inputs may contain only finite numbers.")
        return value
    if isinstance(value, Mapping):
        return _freeze_input_mapping(value)
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return tuple(_freeze_input(item) for item in value)
    raise ValueError("inputs may contain only strings or finite numeric JSON trees.")


def _freeze_input_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("inputs must be a mapping.")
    normalized: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise ValueError("inputs keys must be nonblank strings.")
        normalized[key] = _freeze_input(item)
    return MappingProxyType(dict(sorted(normalized.items())))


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
        _metric_id(key): _freeze_numeric(item, field_name="expected") for key, item in value.items()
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
        normalized[_metric_id(key)] = number
    return _metric_mapping_proxy(normalized)


def _metric_id(value: object) -> MetricId:
    if isinstance(value, MetricId):
        return value
    if not isinstance(value, str):
        raise ValueError("Oracle metric identifier is not recognized.")
    try:
        return MetricId(value)
    except ValueError:
        raise ValueError("Oracle metric identifier is not recognized.") from None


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
