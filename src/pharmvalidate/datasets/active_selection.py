from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Literal

from pydantic import (
    Field,
    field_serializer,
    field_validator,
    model_validator,
)
from rdkit import Chem, rdBase

from pharmvalidate.chemistry.descriptors import (
    DESCRIPTOR_DEFINITIONS,
    DescriptorCalculationError,
    DescriptorName,
    MolecularDescriptorValues,
    calculate_descriptors,
)
from pharmvalidate.domain.datasets import (
    DatasetAuditResult,
    DatasetClass,
    DatasetMappingResult,
    DatasetRow,
)
from pharmvalidate.domain.ids import (
    FrozenDomainModel,
    freeze_json_mapping,
    freeze_string_mapping,
    thaw_json_value,
)

from .activity import (
    SERIALIZED_ACTIVITY_UNIT_TO_MOLAR,
    ActivityAssay,
    ActivityConversionError,
    ActivityScale,
    ConvertedActivity,
    convert_activity_to_negative_log,
)


class ActiveSelectionOutcome(str, Enum):
    INCLUDED = "INCLUDED"
    EXCLUDED_NOT_ACTIVE = "EXCLUDED_NOT_ACTIVE"
    EXCLUDED_MISSING_ID = "EXCLUDED_MISSING_ID"
    EXCLUDED_DUPLICATE_ID = "EXCLUDED_DUPLICATE_ID"
    EXCLUDED_INVALID_STRUCTURE = "EXCLUDED_INVALID_STRUCTURE"
    EXCLUDED_NON_SINGLE_STRUCTURE = "EXCLUDED_NON_SINGLE_STRUCTURE"
    EXCLUDED_INVALID_ACTIVITY = "EXCLUDED_INVALID_ACTIVITY"
    EXCLUDED_DESCRIPTOR_FAILURE = "EXCLUDED_DESCRIPTOR_FAILURE"
    EXCLUDED_ASSAY_TYPE = "EXCLUDED_ASSAY_TYPE"
    EXCLUDED_MIXED_ASSAY_REQUIRES_FILTER = "EXCLUDED_MIXED_ASSAY_REQUIRES_FILTER"
    EXCLUDED_DUPLICATE_ACTIVITY = "EXCLUDED_DUPLICATE_ACTIVITY"
    EXCLUDED_BELOW_POTENCY_CUTOFF = "EXCLUDED_BELOW_POTENCY_CUTOFF"
    EXCLUDED_OUTSIDE_TOP_FRACTION = "EXCLUDED_OUTSIDE_TOP_FRACTION"
    EXCLUDED_DIVERSITY = "EXCLUDED_DIVERSITY"


class ActiveSelectionWarningCode(str, Enum):
    MIXED_ASSAY_TYPES = "MIXED_ASSAY_TYPES"


_SELECTION_ALGORITHM = "pActivity eligibility plus deterministic farthest-first diversity"
_SELECTION_ALGORITHM_VERSION = "1"
_ACTIVITY_FORMULA = "pActivity = -log10(concentration in mol/L)"


class ActiveSelectionConfig(FrozenDomainModel):
    potency_cutoff: float | None = None
    top_fraction: float | None = None
    assay_type_filter: ActivityAssay | None = None
    unique_experimental_activity: bool = False
    descriptor_subset: tuple[DescriptorName, ...] = ()
    diversity_count: int | None = Field(default=None, ge=1)
    standard_scale: bool = False
    potency_direction: Literal["higher_negative_log_is_more_potent"] = (
        "higher_negative_log_is_more_potent"
    )
    activity_value_field: str = "activity_value"
    activity_unit_field: str = "activity_unit"
    assay_type_field: str = "assay_type"
    activity_scale_field: str = "activity_scale"

    @field_validator("potency_cutoff", mode="before")
    @classmethod
    def _finite_cutoff(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("potency_cutoff must be a JSON number.")
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError("potency_cutoff must be finite.")
        return numeric

    @field_validator("top_fraction", mode="before")
    @classmethod
    def _valid_fraction(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("top_fraction must be a JSON number.")
        numeric = float(value)
        if not math.isfinite(numeric) or not 0.0 < numeric <= 1.0:
            raise ValueError("top_fraction must be in the interval (0, 1].")
        return numeric

    @field_validator("diversity_count", mode="before")
    @classmethod
    def _strict_diversity_count(cls, value: object) -> int | None:
        if value is None:
            return None
        if type(value) is not int:
            raise ValueError("diversity_count must be a true integer.")
        return value

    @field_validator("unique_experimental_activity", "standard_scale", mode="before")
    @classmethod
    def _strict_booleans(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("Selection flags must be true booleans.")
        return value

    @field_validator("descriptor_subset")
    @classmethod
    def _unique_descriptors(cls, value: tuple[DescriptorName, ...]) -> tuple[DescriptorName, ...]:
        if len(set(value)) != len(value):
            raise ValueError("descriptor_subset cannot contain duplicates.")
        return value

    @field_validator(
        "activity_value_field",
        "activity_unit_field",
        "assay_type_field",
        "activity_scale_field",
    )
    @classmethod
    def _nonblank_fields(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Activity source field names cannot be blank.")
        return normalized

    @model_validator(mode="after")
    def _validate_controls(self) -> ActiveSelectionConfig:
        if self.potency_cutoff is not None and self.top_fraction is not None:
            raise ValueError("Choose either potency_cutoff or top_fraction, not both.")
        if self.diversity_count is not None and not self.descriptor_subset:
            raise ValueError("diversity_count requires a nonempty descriptor_subset.")
        return self


class ActiveSelectionWarning(FrozenDomainModel):
    code: ActiveSelectionWarningCode
    message: str
    assay_types: tuple[ActivityAssay, ...]


class ActiveSelectionTrace(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    molecule_id: str | None
    assay_type: ActivityAssay | None = None
    negative_log_molar: float | None = None
    descriptors: MolecularDescriptorValues | None = None
    outcome: ActiveSelectionOutcome
    details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("source_row_number", mode="before")
    @classmethod
    def _strict_row_number(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("source_row_number must be a true integer.")
        return value

    @field_validator("negative_log_molar", mode="before")
    @classmethod
    def _finite_activity(cls, value: object) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("Trace activities must be JSON numbers.")
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError("Trace activities must be finite JSON numbers.")
        return numeric

    @field_validator("details", mode="before")
    @classmethod
    def _freeze_details(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_validator("details", mode="after")
    @classmethod
    def _refreeze_details(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_serializer("details")
    def _serialize_details(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class ActiveSelectionProvenance(FrozenDomainModel):
    algorithm: Literal["pActivity eligibility plus deterministic farthest-first diversity"] = (
        _SELECTION_ALGORITHM
    )
    algorithm_version: Literal["1"] = _SELECTION_ALGORITHM_VERSION
    activity_formula: Literal["pActivity = -log10(concentration in mol/L)"] = _ACTIVITY_FORMULA
    allowed_assays: tuple[ActivityAssay, ...] = tuple(ActivityAssay)
    unit_to_molar: Mapping[str, str]
    rdkit_version: str
    descriptor_definitions: Mapping[str, str]
    normalized_config: Mapping[str, object]

    @field_validator("rdkit_version", mode="before")
    @classmethod
    def _require_recorded_rdkit_version(cls, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("rdkit_version must record a nonblank producer version.")
        return value.strip()

    @field_validator("allowed_assays")
    @classmethod
    def _require_exact_assay_panel(
        cls, value: tuple[ActivityAssay, ...]
    ) -> tuple[ActivityAssay, ...]:
        if value != tuple(ActivityAssay):
            raise ValueError("allowed_assays must exactly match the frozen v1 assay panel.")
        return value

    @field_validator("unit_to_molar", "descriptor_definitions", mode="before")
    @classmethod
    def _freeze_strings(cls, value: object) -> Mapping[str, str]:
        frozen = freeze_string_mapping(value, field_name="provenance", value_name="strings")
        return frozen

    @field_validator("unit_to_molar", "descriptor_definitions", mode="after")
    @classmethod
    def _refreeze_strings(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        frozen = freeze_string_mapping(value, field_name="provenance", value_name="strings")
        return frozen

    @field_validator("normalized_config", mode="before")
    @classmethod
    def _freeze_config(cls, value: object) -> Mapping[str, object]:
        if not isinstance(value, Mapping):
            raise ValueError("normalized_config must be a JSON object.")
        if set(value) != set(ActiveSelectionConfig.model_fields):
            raise ValueError("normalized_config must contain the complete selection schema.")
        normalized = ActiveSelectionConfig.model_validate(value).model_dump(mode="json")
        return freeze_json_mapping(normalized, field_name="normalized_config")

    @field_validator("normalized_config", mode="after")
    @classmethod
    def _refreeze_config(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        if set(value) != set(ActiveSelectionConfig.model_fields):
            raise ValueError("normalized_config must contain the complete selection schema.")
        normalized = ActiveSelectionConfig.model_validate(value).model_dump(mode="json")
        return freeze_json_mapping(normalized, field_name="normalized_config")

    @model_validator(mode="after")
    def _validate_frozen_scientific_contract(self) -> ActiveSelectionProvenance:
        if dict(self.unit_to_molar) != dict(SERIALIZED_ACTIVITY_UNIT_TO_MOLAR):
            raise ValueError("unit_to_molar must exactly match the frozen unit alias table.")
        if dict(self.descriptor_definitions) != dict(DESCRIPTOR_DEFINITIONS):
            raise ValueError("descriptor_definitions must match the frozen descriptor panel.")
        return self

    @field_serializer("unit_to_molar", "descriptor_definitions")
    def _serialize_strings(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(value)

    @field_serializer("normalized_config")
    def _serialize_config(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class ActiveSelectionResult(FrozenDomainModel):
    input_count: int = Field(ge=0)
    included_molecule_ids: tuple[str, ...]
    diversity_selection_order: tuple[str, ...] = ()
    trace: tuple[ActiveSelectionTrace, ...]
    outcome_counts: Mapping[str, int]
    warnings: tuple[ActiveSelectionWarning, ...] = ()
    provenance: ActiveSelectionProvenance

    @field_validator("input_count", mode="before")
    @classmethod
    def _strict_input_count(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("input_count must be a true integer.")
        return value

    @field_validator("outcome_counts", mode="before")
    @classmethod
    def _freeze_counts(cls, value: object) -> Mapping[str, int]:
        if not isinstance(value, Mapping):
            raise ValueError("outcome_counts must be a mapping.")
        normalized: dict[str, int] = {}
        for key, count in value.items():
            if not isinstance(key, str) or not isinstance(count, int) or isinstance(count, bool):
                raise ValueError("outcome_counts must map strings to integers.")
            if count < 0:
                raise ValueError("outcome_counts cannot be negative.")
            normalized[key] = count
        return MappingProxyType(dict(sorted(normalized.items())))

    @field_validator("outcome_counts", mode="after")
    @classmethod
    def _refreeze_counts(cls, value: Mapping[str, int]) -> Mapping[str, int]:
        return MappingProxyType(dict(sorted(value.items())))

    @model_validator(mode="after")
    def _validate_summary(self) -> ActiveSelectionResult:
        if self.input_count != len(self.trace):
            raise ValueError("input_count must equal the number of trace records.")
        if len({item.source_row_number for item in self.trace}) != len(self.trace):
            raise ValueError("Every trace record must have a unique source row number.")
        actual_counts = Counter(item.outcome.value for item in self.trace)
        if dict(actual_counts) != dict(self.outcome_counts):
            raise ValueError("outcome_counts must match the trace.")
        actual_included = tuple(
            sorted(
                item.molecule_id
                for item in self.trace
                if item.outcome is ActiveSelectionOutcome.INCLUDED and item.molecule_id is not None
            )
        )
        if self.included_molecule_ids != actual_included:
            raise ValueError("included_molecule_ids must match INCLUDED trace records.")
        if len(set(self.included_molecule_ids)) != len(self.included_molecule_ids):
            raise ValueError("included_molecule_ids must be unique.")
        if set(self.diversity_selection_order) != set(self.included_molecule_ids):
            if self.diversity_selection_order:
                raise ValueError("diversity_selection_order must identify included molecules.")
        if len(set(self.diversity_selection_order)) != len(self.diversity_selection_order):
            raise ValueError("diversity_selection_order cannot contain duplicates.")
        return self

    @field_serializer("outcome_counts")
    def _serialize_counts(self, value: Mapping[str, int]) -> dict[str, int]:
        return dict(value)


@dataclass(frozen=True)
class _Candidate:
    row: DatasetRow
    molecule_id: str
    assay_type: ActivityAssay
    negative_log_molar: float
    descriptors: MolecularDescriptorValues


def select_actives(
    dataset: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
    config: ActiveSelectionConfig,
) -> ActiveSelectionResult:
    rows = _dataset_rows(dataset)
    trace_by_row: dict[int, ActiveSelectionTrace] = {}
    candidates: list[_Candidate] = []
    duplicate_id_counts = Counter(row.molecule_id for row in rows if row.molecule_id is not None)
    for row in rows:
        if row.molecule_id is not None and duplicate_id_counts[row.molecule_id] > 1:
            trace_by_row[row.source_row_number] = _basic_trace(
                row,
                ActiveSelectionOutcome.EXCLUDED_DUPLICATE_ID,
                details={"occurrence_count": duplicate_id_counts[row.molecule_id]},
            )
            continue
        outcome = _screen_row(row, config)
        if isinstance(outcome, ActiveSelectionTrace):
            trace_by_row[row.source_row_number] = outcome
        else:
            candidates.append(outcome)

    warnings: list[ActiveSelectionWarning] = []
    assay_types = tuple(
        sorted({item.assay_type for item in candidates}, key=lambda item: item.value)
    )
    if len(assay_types) > 1:
        warnings.append(
            ActiveSelectionWarning(
                code=ActiveSelectionWarningCode.MIXED_ASSAY_TYPES,
                message=(
                    "Multiple assay types are present. Ki, IC50, and EC50 are not pooled; "
                    "choose an assay_type_filter to select one assay explicitly."
                ),
                assay_types=assay_types,
            )
        )
        if config.assay_type_filter is None:
            for candidate in candidates:
                trace_by_row[candidate.row.source_row_number] = _candidate_trace(
                    candidate,
                    ActiveSelectionOutcome.EXCLUDED_MIXED_ASSAY_REQUIRES_FILTER,
                )
            candidates = []

    if config.assay_type_filter is not None:
        retained: list[_Candidate] = []
        for candidate in candidates:
            if candidate.assay_type is config.assay_type_filter:
                retained.append(candidate)
            else:
                trace_by_row[candidate.row.source_row_number] = _candidate_trace(
                    candidate,
                    ActiveSelectionOutcome.EXCLUDED_ASSAY_TYPE,
                    details={"required_assay_type": config.assay_type_filter.value},
                )
        candidates = retained

    if config.unique_experimental_activity:
        candidates = _filter_duplicate_activities(candidates, trace_by_row)
    candidates = _filter_potency(candidates, config, trace_by_row)

    diversity_order: tuple[str, ...] = ()
    if config.diversity_count is not None and len(candidates) > config.diversity_count:
        selected = _farthest_first(candidates, config)
        selected_keys = {_candidate_key(item) for item in selected}
        diversity_order = tuple(item.molecule_id for item in selected)
        for candidate in candidates:
            if _candidate_key(candidate) not in selected_keys:
                trace_by_row[candidate.row.source_row_number] = _candidate_trace(
                    candidate,
                    ActiveSelectionOutcome.EXCLUDED_DIVERSITY,
                )
        candidates = selected
    elif config.diversity_count is not None:
        candidates = sorted(candidates, key=_potency_key)
        diversity_order = tuple(item.molecule_id for item in candidates)

    for candidate in candidates:
        trace_by_row[candidate.row.source_row_number] = _candidate_trace(
            candidate,
            ActiveSelectionOutcome.INCLUDED,
        )

    trace = tuple(trace_by_row[row.source_row_number] for row in rows)
    counts = Counter(item.outcome.value for item in trace)
    included = tuple(sorted(candidate.molecule_id for candidate in candidates))
    return ActiveSelectionResult(
        input_count=len(rows),
        included_molecule_ids=included,
        diversity_selection_order=diversity_order,
        trace=trace,
        outcome_counts=dict(counts),
        warnings=tuple(warnings),
        provenance=_selection_provenance(config),
    )


def _dataset_rows(
    dataset: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
) -> tuple[DatasetRow, ...]:
    rows = (
        dataset.rows
        if isinstance(dataset, DatasetAuditResult | DatasetMappingResult)
        else tuple(dataset)
    )
    if len({row.source_row_number for row in rows}) != len(rows):
        raise ValueError("Dataset source row numbers must be unique.")
    return tuple(sorted(rows, key=lambda row: row.source_row_number))


def _screen_row(
    row: DatasetRow,
    config: ActiveSelectionConfig,
) -> ActiveSelectionTrace | _Candidate:
    if row.experimental_class is not DatasetClass.ACTIVE:
        return _basic_trace(row, ActiveSelectionOutcome.EXCLUDED_NOT_ACTIVE)
    if row.molecule_id is None:
        return _basic_trace(row, ActiveSelectionOutcome.EXCLUDED_MISSING_ID)
    if row.structure is None:
        return _basic_trace(
            row,
            ActiveSelectionOutcome.EXCLUDED_INVALID_STRUCTURE,
            details={"reason": "missing_structure"},
        )
    with rdBase.BlockLogs():
        molecule = Chem.MolFromSmiles(row.structure)
    if molecule is None or molecule.GetNumAtoms() == 0:
        return _basic_trace(
            row,
            ActiveSelectionOutcome.EXCLUDED_INVALID_STRUCTURE,
            details={"reason": "rdkit_parse_failed"},
        )
    if len(Chem.GetMolFrags(molecule)) != 1:
        return _basic_trace(row, ActiveSelectionOutcome.EXCLUDED_NON_SINGLE_STRUCTURE)
    try:
        activity = convert_activity_to_negative_log(
            value=row.source_values.get(config.activity_value_field),
            assay_type=row.source_values.get(config.assay_type_field),
            unit=row.source_values.get(config.activity_unit_field),
            scale=row.source_values.get(
                config.activity_scale_field,
                ActivityScale.CONCENTRATION.value,
            ),
        )
    except ActivityConversionError as exc:
        return _basic_trace(
            row,
            ActiveSelectionOutcome.EXCLUDED_INVALID_ACTIVITY,
            details={"reason": str(exc)},
        )
    try:
        descriptors = calculate_descriptors(molecule).values
    except DescriptorCalculationError as exc:
        return _basic_trace(
            row,
            ActiveSelectionOutcome.EXCLUDED_DESCRIPTOR_FAILURE,
            details={"reason": str(exc)},
        )
    return _Candidate(
        row=row,
        molecule_id=row.molecule_id,
        assay_type=activity.assay_type,
        negative_log_molar=activity.negative_log_molar,
        descriptors=descriptors,
    )


def _filter_duplicate_activities(
    candidates: list[_Candidate],
    trace_by_row: dict[int, ActiveSelectionTrace],
) -> list[_Candidate]:
    grouped: dict[tuple[ActivityAssay, float], list[_Candidate]] = defaultdict(list)
    for candidate in candidates:
        grouped[(candidate.assay_type, candidate.negative_log_molar)].append(candidate)
    retained: list[_Candidate] = []
    for group in grouped.values():
        ordered = sorted(group, key=_stable_id_key)
        retained.append(ordered[0])
        for duplicate in ordered[1:]:
            trace_by_row[duplicate.row.source_row_number] = _candidate_trace(
                duplicate,
                ActiveSelectionOutcome.EXCLUDED_DUPLICATE_ACTIVITY,
                details={"retained_molecule_id": ordered[0].molecule_id},
            )
    return retained


def _filter_potency(
    candidates: list[_Candidate],
    config: ActiveSelectionConfig,
    trace_by_row: dict[int, ActiveSelectionTrace],
) -> list[_Candidate]:
    if config.potency_cutoff is not None:
        retained = []
        for candidate in candidates:
            if candidate.negative_log_molar >= config.potency_cutoff:
                retained.append(candidate)
            else:
                trace_by_row[candidate.row.source_row_number] = _candidate_trace(
                    candidate,
                    ActiveSelectionOutcome.EXCLUDED_BELOW_POTENCY_CUTOFF,
                    details={"potency_cutoff": config.potency_cutoff},
                )
        return retained
    if config.top_fraction is not None:
        ordered = sorted(candidates, key=_potency_key)
        retain_count = math.ceil(len(ordered) * config.top_fraction)
        retained_keys = {_candidate_key(item) for item in ordered[:retain_count]}
        for candidate in ordered[retain_count:]:
            trace_by_row[candidate.row.source_row_number] = _candidate_trace(
                candidate,
                ActiveSelectionOutcome.EXCLUDED_OUTSIDE_TOP_FRACTION,
                details={"top_fraction": config.top_fraction},
            )
        return [item for item in candidates if _candidate_key(item) in retained_keys]
    return candidates


def _farthest_first(
    candidates: list[_Candidate],
    config: ActiveSelectionConfig,
) -> list[_Candidate]:
    descriptors = config.descriptor_subset
    vectors = [
        [candidate.descriptors.value_for(name) for name in descriptors] for candidate in candidates
    ]
    if config.standard_scale:
        vectors = _standardize(vectors)
    by_key = {_candidate_key(candidate): vector for candidate, vector in zip(candidates, vectors)}
    remaining = sorted(candidates, key=_stable_id_key)
    selected = [min(remaining, key=_potency_key)]
    remaining.remove(selected[0])
    assert config.diversity_count is not None
    while remaining and len(selected) < config.diversity_count:
        distances = {
            _candidate_key(candidate): min(
                _euclidean(by_key[_candidate_key(candidate)], by_key[_candidate_key(chosen)])
                for chosen in selected
            )
            for candidate in remaining
        }
        maximum = max(distances.values())
        next_candidate = min(
            (
                candidate
                for candidate in remaining
                if math.isclose(
                    distances[_candidate_key(candidate)],
                    maximum,
                    rel_tol=1e-12,
                    abs_tol=1e-12,
                )
            ),
            key=_stable_id_key,
        )
        selected.append(next_candidate)
        remaining.remove(next_candidate)
    return selected


def _standardize(vectors: list[list[float]]) -> list[list[float]]:
    if not vectors:
        return []
    means = [sum(column) / len(column) for column in zip(*vectors)]
    scales = []
    for index, mean in enumerate(means):
        variance = sum((vector[index] - mean) ** 2 for vector in vectors) / len(vectors)
        standard_deviation = math.sqrt(variance)
        scales.append(standard_deviation if standard_deviation > 0.0 else 1.0)
    return [
        [(value - means[index]) / scales[index] for index, value in enumerate(vector)]
        for vector in vectors
    ]


def _euclidean(left: list[float], right: list[float]) -> float:
    return math.sqrt(sum((first - second) ** 2 for first, second in zip(left, right)))


def _candidate_key(candidate: _Candidate) -> tuple[str, int]:
    return candidate.molecule_id, candidate.row.source_row_number


def _stable_id_key(candidate: _Candidate) -> tuple[str, int]:
    return _candidate_key(candidate)


def _potency_key(candidate: _Candidate) -> tuple[float, str, int]:
    return -candidate.negative_log_molar, candidate.molecule_id, candidate.row.source_row_number


def _candidate_trace(
    candidate: _Candidate,
    outcome: ActiveSelectionOutcome,
    *,
    details: Mapping[str, object] | None = None,
) -> ActiveSelectionTrace:
    return ActiveSelectionTrace(
        source_row_number=candidate.row.source_row_number,
        molecule_id=candidate.molecule_id,
        assay_type=candidate.assay_type,
        negative_log_molar=candidate.negative_log_molar,
        descriptors=candidate.descriptors,
        outcome=outcome,
        details=details or {},
    )


def _basic_trace(
    row: DatasetRow,
    outcome: ActiveSelectionOutcome,
    *,
    details: Mapping[str, object] | None = None,
) -> ActiveSelectionTrace:
    return ActiveSelectionTrace(
        source_row_number=row.source_row_number,
        molecule_id=row.molecule_id,
        outcome=outcome,
        details=details or {},
    )


def _selection_provenance(config: ActiveSelectionConfig) -> ActiveSelectionProvenance:
    return ActiveSelectionProvenance(
        unit_to_molar=SERIALIZED_ACTIVITY_UNIT_TO_MOLAR,
        rdkit_version=rdBase.rdkitVersion,
        descriptor_definitions=DESCRIPTOR_DEFINITIONS,
        normalized_config=config.model_dump(mode="json"),
    )


__all__ = [
    "ActivityAssay",
    "ActivityConversionError",
    "ActivityScale",
    "ActiveSelectionConfig",
    "ActiveSelectionOutcome",
    "ActiveSelectionProvenance",
    "ActiveSelectionResult",
    "ActiveSelectionTrace",
    "ActiveSelectionWarning",
    "ActiveSelectionWarningCode",
    "ConvertedActivity",
    "convert_activity_to_negative_log",
    "select_actives",
]
