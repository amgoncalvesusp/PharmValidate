from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType
from typing import Literal

from pydantic import Field, field_serializer, field_validator, model_validator

from pharmvalidate.chemistry.descriptors import DESCRIPTOR_DEFINITIONS, DescriptorName
from pharmvalidate.domain.ids import (
    FrozenDomainModel,
    freeze_json_mapping,
    freeze_string_mapping,
    thaw_json_value,
)

AUDIT_PROPERTIES: tuple[DescriptorName, ...] = (
    DescriptorName.MOLECULAR_WEIGHT,
    DescriptorName.CLOGP,
    DescriptorName.TPSA,
    DescriptorName.HBA,
    DescriptorName.HBD,
    DescriptorName.ROTATABLE_BONDS,
    DescriptorName.FORMAL_CHARGE,
    DescriptorName.HEAVY_ATOMS,
)
MATCH_PROPERTIES: tuple[str, ...] = (
    "hba",
    "hbd",
    "molecular_weight",
    "rotatable_bonds",
    "clogp",
)
FINGERPRINT_DEFINITION = (
    "RDKit Morgan bit fingerprint with connectivity invariants; radius={radius}; "
    "fpSize={size}; includeChirality={chirality}; useBondTypes=true; "
    "includeRingMembership=true; Tanimoto similarity"
)


def strict_finite(value: object, *, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a JSON number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite.")
    return numeric


class DecoyAuditIssueSeverity(str, Enum):
    WARNING = "warning"
    ERROR = "error"


class DecoyAuditIssueCode(str, Enum):
    DECOY_PROPERTY_IMBALANCE = "DECOY_PROPERTY_IMBALANCE"
    ACTIVE_STRUCTURE_LEAKAGE = "ACTIVE_STRUCTURE_LEAKAGE"
    HIGH_ACTIVE_DECOY_SIMILARITY = "HIGH_ACTIVE_DECOY_SIMILARITY"
    MISSING_ID = "MISSING_ID"
    DUPLICATE_ID = "DUPLICATE_ID"
    INVALID_STRUCTURE = "INVALID_STRUCTURE"
    NON_SINGLE_STRUCTURE = "NON_SINGLE_STRUCTURE"
    DESCRIPTOR_FAILURE = "DESCRIPTOR_FAILURE"


class DecoySelectionOutcome(str, Enum):
    SELECTED = "SELECTED"
    EXCLUDED_MISSING_ID = "EXCLUDED_MISSING_ID"
    EXCLUDED_DUPLICATE_ID = "EXCLUDED_DUPLICATE_ID"
    EXCLUDED_INVALID_STRUCTURE = "EXCLUDED_INVALID_STRUCTURE"
    EXCLUDED_NON_SINGLE_STRUCTURE = "EXCLUDED_NON_SINGLE_STRUCTURE"
    EXCLUDED_DESCRIPTOR_FAILURE = "EXCLUDED_DESCRIPTOR_FAILURE"
    EXCLUDED_DUPLICATE_STRUCTURE = "EXCLUDED_DUPLICATE_STRUCTURE"
    EXCLUDED_EXACT_ACTIVE = "EXCLUDED_EXACT_ACTIVE"
    EXCLUDED_MAX_SIMILARITY = "EXCLUDED_MAX_SIMILARITY"
    EXCLUDED_PROPERTY_TOLERANCE = "EXCLUDED_PROPERTY_TOLERANCE"
    EXCLUDED_NOT_SELECTED = "EXCLUDED_NOT_SELECTED"


class DecoyAuditConfig(FrozenDomainModel):
    asmd_warning_threshold: float = 0.5
    ks_warning_threshold: float = 0.3
    high_similarity_warning_threshold: float = 0.9
    fingerprint_radius: int = Field(default=2, ge=0)
    fingerprint_size: int = Field(default=2048, ge=1)
    include_chirality: bool = True

    @field_validator(
        "asmd_warning_threshold",
        "ks_warning_threshold",
        "high_similarity_warning_threshold",
        mode="before",
    )
    @classmethod
    def _strict_thresholds(cls, value: object) -> float:
        return strict_finite(value, name="Audit thresholds")

    @field_validator("asmd_warning_threshold")
    @classmethod
    def _nonnegative_asmd(cls, value: float) -> float:
        if value < 0:
            raise ValueError("asmd_warning_threshold cannot be negative.")
        return value

    @field_validator("ks_warning_threshold", "high_similarity_warning_threshold")
    @classmethod
    def _unit_interval(cls, value: float) -> float:
        if not 0 <= value <= 1:
            raise ValueError("Similarity and KS thresholds must be in [0, 1].")
        return value

    @field_validator("fingerprint_radius", "fingerprint_size", mode="before")
    @classmethod
    def _strict_integers(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Fingerprint dimensions must be true integers.")
        return value

    @field_validator("include_chirality", mode="before")
    @classmethod
    def _strict_boolean(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("include_chirality must be a true boolean.")
        return value


class DecoySelectionConfig(FrozenDomainModel):
    hba_tolerance: int = Field(default=1, ge=0)
    hbd_tolerance: int = Field(default=1, ge=0)
    molecular_weight_tolerance: float = Field(default=25.0, ge=0)
    rotatable_bonds_tolerance: int = Field(default=1, ge=0)
    clogp_tolerance: float = Field(default=1.0, ge=0)
    max_similarity: float = 0.75
    decoys_per_active: int = Field(default=1, ge=1)
    fingerprint_radius: int = Field(default=2, ge=0)
    fingerprint_size: int = Field(default=2048, ge=1)
    include_chirality: bool = True
    allow_candidate_reuse: bool = False

    @field_validator(
        "hba_tolerance",
        "hbd_tolerance",
        "rotatable_bonds_tolerance",
        "decoys_per_active",
        "fingerprint_radius",
        "fingerprint_size",
        mode="before",
    )
    @classmethod
    def _strict_integers(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Integer selection controls must be true integers.")
        return value

    @field_validator(
        "molecular_weight_tolerance", "clogp_tolerance", "max_similarity", mode="before"
    )
    @classmethod
    def _finite_numbers(cls, value: object) -> float:
        return strict_finite(value, name="Selection controls")

    @field_validator("max_similarity")
    @classmethod
    def _similarity_interval(cls, value: float) -> float:
        if not 0 <= value <= 1:
            raise ValueError("max_similarity must be in [0, 1].")
        return value

    @field_validator("include_chirality", "allow_candidate_reuse", mode="before")
    @classmethod
    def _strict_booleans(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("Selection flags must be true booleans.")
        return value


class DistributionSummary(FrozenDomainModel):
    n: int = Field(ge=0)
    mean: float | None
    median: float | None
    sample_sd: float | None
    minimum: float | None
    maximum: float | None
    q1: float | None
    q3: float | None

    @field_validator("n", mode="before")
    @classmethod
    def _strict_n(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("n must be a true integer.")
        return value

    @field_validator("mean", "median", "sample_sd", "minimum", "maximum", "q1", "q3", mode="before")
    @classmethod
    def _finite_optional(cls, value: object) -> float | None:
        return None if value is None else strict_finite(value, name="Summary values")

    @model_validator(mode="after")
    def _consistent_empty_and_sample_sd(self) -> DistributionSummary:
        values = (self.mean, self.median, self.minimum, self.maximum, self.q1, self.q3)
        if self.n == 0 and any(value is not None for value in (*values, self.sample_sd)):
            raise ValueError("An empty distribution cannot have summary values.")
        if self.n > 0 and any(value is None for value in values):
            raise ValueError("A nonempty distribution requires complete summaries.")
        if self.n < 2 and self.sample_sd is not None:
            raise ValueError("Sample SD is undefined below two observations.")
        if self.sample_sd is not None and self.sample_sd < 0:
            raise ValueError("Sample SD cannot be negative.")
        return self


class PropertyDistributionComparison(FrozenDomainModel):
    property_name: str
    active: DistributionSummary
    decoy: DistributionSummary
    absolute_standardized_mean_difference: float | None
    ks_statistic: float
    interpretation: str

    @field_validator("absolute_standardized_mean_difference", mode="before")
    @classmethod
    def _finite_optional_effect(cls, value: object) -> float | None:
        return None if value is None else strict_finite(value, name="ASMD")

    @field_validator("ks_statistic", mode="before")
    @classmethod
    def _finite_ks(cls, value: object) -> float:
        return strict_finite(value, name="KS statistic")

    @model_validator(mode="after")
    def _valid_effects(self) -> PropertyDistributionComparison:
        if self.absolute_standardized_mean_difference is not None and (
            self.absolute_standardized_mean_difference < 0
        ):
            raise ValueError("ASMD cannot be negative.")
        if not 0 <= self.ks_statistic <= 1:
            raise ValueError("KS statistic must be in [0, 1].")
        if not self.interpretation.strip():
            raise ValueError("An effect-size interpretation is required.")
        return self


class DecoyAuditIssue(FrozenDomainModel):
    code: DecoyAuditIssueCode
    severity: DecoyAuditIssueSeverity
    message: str
    molecule_ids: tuple[str, ...] = ()
    source_row_numbers: tuple[int, ...] = ()
    properties: tuple[str, ...] = ()
    details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("message")
    @classmethod
    def _nonblank_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Decoy issue messages must not be blank.")
        return value.strip()

    @field_validator("source_row_numbers")
    @classmethod
    def _valid_row_numbers(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(type(item) is not int or item <= 0 for item in value):
            raise ValueError("Issue row numbers must be positive true integers.")
        if tuple(sorted(set(value))) != value:
            raise ValueError("Issue row numbers must be sorted and unique.")
        return value

    @field_validator("properties")
    @classmethod
    def _valid_properties(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(set(value))) != value:
            raise ValueError("Issue properties must be sorted and unique.")
        if not set(value) <= {name.value for name in AUDIT_PROPERTIES}:
            raise ValueError("Issue properties must belong to the frozen audit panel.")
        return value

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


class DecoyMethodProvenance(FrozenDomainModel):
    algorithm: Literal["PharmValidate decoy property audit and constrained selection"] = (
        "PharmValidate decoy property audit and constrained selection"
    )
    algorithm_version: Literal["1"] = "1"
    config_kind: Literal["audit", "selection"]
    rdkit_version: str
    descriptor_definitions: Mapping[str, str]
    fingerprint_definition: str
    asmd_definition: Literal[
        "absolute difference in means divided by sqrt(((n_active-1)*s_active^2+"
        "(n_decoy-1)*s_decoy^2)/(n_active+n_decoy-2)); undefined when either n<2; "
        "zero for equal zero-variance means; undefined for unequal zero-variance means"
    ] = (
        "absolute difference in means divided by sqrt(((n_active-1)*s_active^2+"
        "(n_decoy-1)*s_decoy^2)/(n_active+n_decoy-2)); undefined when either n<2; "
        "zero for equal zero-variance means; undefined for unequal zero-variance means"
    )
    ks_definition: Literal["maximum absolute difference between empirical CDFs"] = (
        "maximum absolute difference between empirical CDFs"
    )
    descriptive_statistics_definition: Literal[
        "n, arithmetic mean, median, sample SD (n-1), min, max, and inclusive empirical quartiles"
    ] = (
        "n, arithmetic mean, median, sample SD (n-1), min, max, "
        "and inclusive empirical quartiles"
    )
    normalized_config: Mapping[str, object]

    @field_validator("rdkit_version", "fingerprint_definition")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Provenance strings must not be blank.")
        return value.strip()

    @field_validator("descriptor_definitions", mode="before")
    @classmethod
    def _freeze_definitions(cls, value: object) -> Mapping[str, str]:
        frozen = freeze_string_mapping(
            value,
            field_name="descriptor_definitions",
            value_name="strings",
        )
        expected = {name.value: DESCRIPTOR_DEFINITIONS[name.value] for name in AUDIT_PROPERTIES}
        if dict(frozen) != expected:
            raise ValueError("descriptor_definitions must match the frozen audit panel.")
        return frozen

    @field_validator("descriptor_definitions", mode="after")
    @classmethod
    def _refreeze_definitions(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return cls._freeze_definitions(value)

    @field_validator("normalized_config", mode="before")
    @classmethod
    def _freeze_config(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="normalized_config")

    @field_validator("normalized_config", mode="after")
    @classmethod
    def _refreeze_config(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="normalized_config")

    @model_validator(mode="after")
    def _validate_config_and_fingerprint(self) -> DecoyMethodProvenance:
        config_model = DecoyAuditConfig if self.config_kind == "audit" else DecoySelectionConfig
        if set(self.normalized_config) != set(config_model.model_fields):
            raise ValueError("normalized_config must contain the complete declared config schema.")
        normalized = config_model.model_validate(self.normalized_config).model_dump(mode="json")
        if dict(self.normalized_config) != normalized:
            raise ValueError("normalized_config must contain canonical persisted values.")
        expected_fingerprint = FINGERPRINT_DEFINITION.format(
            radius=normalized["fingerprint_radius"],
            size=normalized["fingerprint_size"],
            chirality=str(normalized["include_chirality"]).lower(),
        )
        if self.fingerprint_definition != expected_fingerprint:
            raise ValueError("fingerprint_definition must match normalized_config.")
        return self

    @field_serializer("descriptor_definitions")
    def _serialize_definitions(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(value)

    @field_serializer("normalized_config")
    def _serialize_config(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class DecoyAuditResult(FrozenDomainModel):
    active_count: int = Field(ge=0)
    decoy_count: int = Field(ge=0)
    properties: Mapping[str, PropertyDistributionComparison]
    issues: tuple[DecoyAuditIssue, ...]
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    is_valid: bool
    provenance: DecoyMethodProvenance

    @field_validator("active_count", "decoy_count", "error_count", "warning_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Counts must be true integers.")
        return value

    @field_validator("is_valid", mode="before")
    @classmethod
    def _strict_boolean(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("is_valid must be a true boolean.")
        return value

    @field_validator("properties", mode="before")
    @classmethod
    def _freeze_properties(cls, value: object) -> Mapping[str, object]:
        if not isinstance(value, Mapping):
            raise ValueError("properties must be a mapping.")
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("properties", mode="after")
    @classmethod
    def _refreeze_properties(
        cls, value: Mapping[str, PropertyDistributionComparison]
    ) -> Mapping[str, PropertyDistributionComparison]:
        return MappingProxyType(dict(sorted(value.items())))

    @model_validator(mode="after")
    def _validate_summary(self) -> DecoyAuditResult:
        errors = sum(issue.severity is DecoyAuditIssueSeverity.ERROR for issue in self.issues)
        warnings = sum(issue.severity is DecoyAuditIssueSeverity.WARNING for issue in self.issues)
        if (errors, warnings) != (self.error_count, self.warning_count):
            raise ValueError("Issue counts must match issue severities.")
        if self.is_valid != (errors == 0):
            raise ValueError("is_valid must reflect the absence of errors.")
        if set(self.properties) != {name.value for name in AUDIT_PROPERTIES}:
            raise ValueError("properties must contain the complete frozen audit panel.")
        for property_name, comparison in self.properties.items():
            if comparison.property_name != property_name:
                raise ValueError("Property keys and comparison names must agree.")
            if comparison.active.n != self.active_count or comparison.decoy.n != self.decoy_count:
                raise ValueError("Property sample counts must match the audited record counts.")
        if self.provenance.config_kind != "audit":
            raise ValueError("Audit results require audit provenance.")
        return self

    @field_serializer("properties")
    def _serialize_properties(
        self, value: Mapping[str, PropertyDistributionComparison]
    ) -> dict[str, object]:
        return {key: item.model_dump(mode="json") for key, item in value.items()}


class SelectedDecoy(FrozenDomainModel):
    source_active_id: str
    candidate_id: str
    canonical_structure: str
    descriptor_deltas: Mapping[str, float]
    source_similarity: float
    maximum_similarity: float

    @field_validator("source_active_id", "candidate_id", "canonical_structure")
    @classmethod
    def _nonblank_strings(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Selected decoy identifiers and structures must not be blank.")
        return value.strip()

    @field_validator("descriptor_deltas", mode="before")
    @classmethod
    def _freeze_deltas(cls, value: object) -> Mapping[str, float]:
        if not isinstance(value, Mapping) or set(value) != set(MATCH_PROPERTIES):
            raise ValueError("descriptor_deltas must contain the complete matching panel.")
        normalized = {
            str(key): strict_finite(item, name="Descriptor deltas") for key, item in value.items()
        }
        if any(item < 0 for item in normalized.values()):
            raise ValueError("Descriptor deltas cannot be negative.")
        return MappingProxyType(dict(sorted(normalized.items())))

    @field_validator("descriptor_deltas", mode="after")
    @classmethod
    def _refreeze_deltas(cls, value: Mapping[str, float]) -> Mapping[str, float]:
        return MappingProxyType(dict(sorted(value.items())))

    @field_validator("source_similarity", "maximum_similarity", mode="before")
    @classmethod
    def _strict_similarity(cls, value: object) -> float:
        return strict_finite(value, name="Similarity")

    @model_validator(mode="after")
    def _valid_similarity(self) -> SelectedDecoy:
        if not 0 <= self.source_similarity <= self.maximum_similarity <= 1:
            raise ValueError("Similarities must satisfy 0 <= source <= maximum <= 1.")
        return self

    @field_serializer("descriptor_deltas")
    def _serialize_deltas(self, value: Mapping[str, float]) -> dict[str, float]:
        return dict(value)


class DecoySelectionTrace(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    candidate_id: str | None
    canonical_structure: str | None = None
    outcome: DecoySelectionOutcome
    selected_for_active_ids: tuple[str, ...] = ()
    failed_tolerances: tuple[str, ...] = ()
    maximum_similarity: float | None = None
    most_similar_active_id: str | None = None
    details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("source_row_number", mode="before")
    @classmethod
    def _strict_row(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("source_row_number must be a true integer.")
        return value

    @field_validator("maximum_similarity", mode="before")
    @classmethod
    def _finite_similarity(cls, value: object) -> float | None:
        return None if value is None else strict_finite(value, name="Maximum similarity")

    @field_validator("selected_for_active_ids", "failed_tolerances")
    @classmethod
    def _unique_sorted_tuples(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(set(value))) != value:
            raise ValueError("Trace identifier tuples must be sorted and unique.")
        return value

    @field_validator("failed_tolerances")
    @classmethod
    def _known_tolerances(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not set(value) <= set(MATCH_PROPERTIES):
            raise ValueError("failed_tolerances must use the matching descriptor panel.")
        return value

    @field_validator("details", mode="before")
    @classmethod
    def _freeze_details(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_validator("details", mode="after")
    @classmethod
    def _refreeze_details(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @model_validator(mode="after")
    def _selected_consistency(self) -> DecoySelectionTrace:
        if (self.outcome is DecoySelectionOutcome.SELECTED) != bool(self.selected_for_active_ids):
            raise ValueError("Only SELECTED traces identify source actives.")
        if self.outcome is DecoySelectionOutcome.SELECTED and (
            self.candidate_id is None or self.canonical_structure is None
        ):
            raise ValueError("SELECTED traces require candidate identity and structure.")
        if self.maximum_similarity is not None and not 0 <= self.maximum_similarity <= 1:
            raise ValueError("maximum_similarity must be in [0, 1].")
        return self

    @field_serializer("details")
    def _serialize_details(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class DecoyShortage(FrozenDomainModel):
    active_id: str
    requested_count: int = Field(ge=1)
    selected_count: int = Field(ge=0)
    missing_count: int = Field(ge=1)

    @field_validator("active_id")
    @classmethod
    def _nonblank_active_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Shortage active_id must not be blank.")
        return value.strip()

    @field_validator("requested_count", "selected_count", "missing_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Shortage counts must be true integers.")
        return value

    @model_validator(mode="after")
    def _consistent_counts(self) -> DecoyShortage:
        if self.missing_count != self.requested_count - self.selected_count:
            raise ValueError("Shortage counts are inconsistent.")
        return self


class DecoySelectionResult(FrozenDomainModel):
    active_input_count: int = Field(ge=0)
    candidate_input_count: int = Field(ge=0)
    selected: tuple[SelectedDecoy, ...]
    trace: tuple[DecoySelectionTrace, ...]
    shortages: tuple[DecoyShortage, ...]
    issues: tuple[DecoyAuditIssue, ...]
    provenance: DecoyMethodProvenance

    @field_validator("active_input_count", "candidate_input_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Input counts must be true integers.")
        return value

    @model_validator(mode="after")
    def _validate_trace(self) -> DecoySelectionResult:
        if self.candidate_input_count != len(self.trace):
            raise ValueError("Every candidate-pool row requires exactly one trace.")
        selected_from_trace = Counter(
            active_id for trace in self.trace for active_id in trace.selected_for_active_ids
        )
        selected_from_rows = Counter(item.source_active_id for item in self.selected)
        if selected_from_trace != selected_from_rows:
            raise ValueError("Selected records and trace assignments must agree.")
        trace_assignments = Counter(
            (trace.candidate_id, active_id)
            for trace in self.trace
            for active_id in trace.selected_for_active_ids
        )
        selected_assignments = Counter(
            (item.candidate_id, item.source_active_id) for item in self.selected
        )
        if trace_assignments != selected_assignments:
            raise ValueError("Selected candidate-to-active assignments must match the trace.")
        if self.provenance.config_kind != "selection":
            raise ValueError("Selection results require selection provenance.")
        config = DecoySelectionConfig.model_validate(self.provenance.normalized_config)
        shortage_ids = [item.active_id for item in self.shortages]
        if len(shortage_ids) != len(set(shortage_ids)):
            raise ValueError("Each active can have at most one shortage record.")
        for shortage in self.shortages:
            if shortage.requested_count != config.decoys_per_active:
                raise ValueError("Shortage requests must match the executed config.")
            if shortage.selected_count != selected_from_rows[shortage.active_id]:
                raise ValueError("Shortage selected counts must match selected rows.")
        if not config.allow_candidate_reuse:
            candidate_ids = [item.candidate_id for item in self.selected]
            if len(candidate_ids) != len(set(candidate_ids)):
                raise ValueError("Candidate reuse is forbidden by the executed config.")
        return self


__all__ = [
    "AUDIT_PROPERTIES",
    "FINGERPRINT_DEFINITION",
    "MATCH_PROPERTIES",
    "DecoyAuditConfig",
    "DecoyAuditIssue",
    "DecoyAuditIssueCode",
    "DecoyAuditIssueSeverity",
    "DecoyAuditResult",
    "DecoyMethodProvenance",
    "DecoySelectionConfig",
    "DecoySelectionOutcome",
    "DecoySelectionResult",
    "DecoySelectionTrace",
    "DecoyShortage",
    "DistributionSummary",
    "PropertyDistributionComparison",
    "SelectedDecoy",
]
