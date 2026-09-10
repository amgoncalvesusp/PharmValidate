from __future__ import annotations

import math
from collections.abc import Mapping
from enum import Enum
from typing import Literal

from pydantic import Field, field_serializer, field_validator, model_validator

from .datasets import ColumnMapping, DatasetClass, DatasetSourceFormat
from .ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value


class ScoreDirection(str, Enum):
    HIGHER_IS_BETTER = "higher_is_better"
    LOWER_IS_BETTER = "lower_is_better"


class ResultState(str, Enum):
    VALID_SCORE = "valid_score"
    NO_HIT = "no_hit"
    MISSING_FAILED = "missing_failed"


class HitStatus(str, Enum):
    HIT = "hit"
    NO_HIT = "no_hit"
    UNKNOWN = "unknown"


class PharmacophoreIssueCode(str, Enum):
    MISSING_PARENT_ID = "MISSING_PARENT_ID"
    INVALID_SCORE = "INVALID_SCORE"
    NONFINITE_SCORE = "NONFINITE_SCORE"
    UNKNOWN_HIT_STATUS = "UNKNOWN_HIT_STATUS"
    UNKNOWN_RESULT_STATE = "UNKNOWN_RESULT_STATE"
    UNKNOWN_SCORE_DIRECTION = "UNKNOWN_SCORE_DIRECTION"
    MIXED_SCORE_DIRECTION = "MIXED_SCORE_DIRECTION"
    MISSING_SCORE_FOR_HIT = "MISSING_SCORE_FOR_HIT"
    MISSING_HIT_EVIDENCE = "MISSING_HIT_EVIDENCE"
    CONFLICTING_RESULT_EVIDENCE = "CONFLICTING_RESULT_EVIDENCE"
    UNKNOWN_CLASS = "UNKNOWN_CLASS"
    UNCONFIRMED_CLASS_ALIAS = "UNCONFIRMED_CLASS_ALIAS"


class PharmacophoreImportProvenance(FrozenDomainModel):
    source_path: str
    source_sha256: str
    source_format: DatasetSourceFormat
    sheet_name: str | None = None
    header_row: int = Field(ge=1)
    adapter_name: str
    adapter_version: str
    adapter_schema_version: str
    score_direction: ScoreDirection | None = None
    score_transform: Literal["none"] = "none"
    column_mapping: ColumnMapping
    metadata: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("source_path", "adapter_name", "adapter_version", "adapter_schema_version")
    @classmethod
    def _require_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Provenance text fields must not be blank.")
        return normalized

    @field_validator("source_sha256")
    @classmethod
    def _validate_source_hash(cls, value: str) -> str:
        normalized = value.lower()
        if len(normalized) != 64 or any(
            character not in "0123456789abcdef" for character in normalized
        ):
            raise ValueError("source_sha256 must be a SHA-256 hexadecimal digest.")
        return normalized

    @field_validator("sheet_name")
    @classmethod
    def _normalize_sheet_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("sheet_name must not be blank when supplied.")
        return normalized

    @field_validator("metadata", mode="before")
    @classmethod
    def _freeze_metadata(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @field_validator("metadata", mode="after")
    @classmethod
    def _refreeze_metadata(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @model_validator(mode="after")
    def _validate_source_format(self) -> PharmacophoreImportProvenance:
        if self.source_format is DatasetSourceFormat.CSV and self.sheet_name is not None:
            raise ValueError("CSV provenance cannot specify a worksheet.")
        if self.source_format is DatasetSourceFormat.XLSX and self.sheet_name is None:
            raise ValueError("XLSX provenance must identify its worksheet.")
        return self

    @field_serializer("metadata")
    def _serialize_metadata(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class PharmacophoreSourceProvenance(PharmacophoreImportProvenance):
    source_row_number: int = Field(ge=1)

    @model_validator(mode="after")
    def _validate_physical_row(self) -> PharmacophoreSourceProvenance:
        if self.source_format.value not in {"sdf", "mol2"} and (
            self.source_row_number <= self.header_row
        ):
            raise ValueError("source_row_number must occur after the header row.")
        return self


class PharmacophoreObservation(FrozenDomainModel):
    parent_molecule_id: str
    microspecies_id: str | None = None
    stereoisomer_id: str | None = None
    conformer_id: str | None = None
    experimental_class: DatasetClass | None = None
    score: float | None = None
    hit_status: HitStatus
    result_state: ResultState
    score_direction: ScoreDirection
    source_provenance: PharmacophoreSourceProvenance

    @field_validator(
        "parent_molecule_id",
        "microspecies_id",
        "stereoisomer_id",
        "conformer_id",
    )
    @classmethod
    def _normalize_identifiers(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Identifiers must not be blank.")
        return normalized

    @field_validator("score", mode="before")
    @classmethod
    def _reject_boolean_score(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Pharmacophore scores must be numeric, not boolean.")
        return value

    @field_validator("score")
    @classmethod
    def _require_finite_score(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Pharmacophore scores must be finite JSON numbers.")
        return value

    @model_validator(mode="after")
    def _validate_result_evidence(self) -> PharmacophoreObservation:
        if self.score_direction is not self.source_provenance.score_direction:
            raise ValueError("Observation direction must match source provenance.")
        if self.result_state is ResultState.VALID_SCORE:
            if self.score is None or self.hit_status is not HitStatus.HIT:
                raise ValueError("valid_score requires a finite score and hit evidence.")
        elif self.result_state is ResultState.NO_HIT:
            if self.score is not None or self.hit_status is not HitStatus.NO_HIT:
                raise ValueError("no_hit requires no score and explicit completed no-hit evidence.")
        elif self.score is not None or self.hit_status is not HitStatus.UNKNOWN:
            raise ValueError("missing_failed cannot contain a score or hit/no-hit evidence.")
        return self

    @property
    def source_row_number(self) -> int:
        return self.source_provenance.source_row_number


class PharmacophoreImportIssue(FrozenDomainModel):
    code: PharmacophoreIssueCode
    message: str
    source_provenance: PharmacophoreSourceProvenance
    raw_values: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("message")
    @classmethod
    def _require_message(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Issue message must not be blank.")
        return normalized

    @field_validator("raw_values", mode="before")
    @classmethod
    def _freeze_raw_values(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="raw_values")

    @field_validator("raw_values", mode="after")
    @classmethod
    def _refreeze_raw_values(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="raw_values")

    @field_serializer("raw_values")
    def _serialize_raw_values(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    @property
    def source_row_number(self) -> int:
        return self.source_provenance.source_row_number


class PharmacophoreImportResult(FrozenDomainModel):
    provenance: PharmacophoreImportProvenance
    source_row_numbers: tuple[int, ...]
    observations: tuple[PharmacophoreObservation, ...] = ()
    issues: tuple[PharmacophoreImportIssue, ...] = ()
    source_row_count: int = Field(ge=0)
    observation_count: int = Field(ge=0)
    issue_count: int = Field(ge=0)

    @model_validator(mode="after")
    def _validate_batch_consistency(self) -> PharmacophoreImportResult:
        if self.source_row_count != len(self.source_row_numbers):
            raise ValueError("source_row_count must match source_row_numbers.")
        if self.observation_count != len(self.observations):
            raise ValueError("observation_count must match observations.")
        if self.issue_count != len(self.issues):
            raise ValueError("issue_count must match issues.")
        if self.source_row_count != self.observation_count + self.issue_count:
            raise ValueError("Every source row must produce exactly one observation or issue.")
        if tuple(sorted(set(self.source_row_numbers))) != self.source_row_numbers:
            raise ValueError("source_row_numbers must be unique and strictly increasing.")

        represented = tuple(
            sorted(
                [item.source_row_number for item in self.observations]
                + [item.source_row_number for item in self.issues]
            )
        )
        if represented != self.source_row_numbers:
            raise ValueError("Observation and issue rows must exactly cover source_row_numbers.")
        if tuple(item.source_row_number for item in self.observations) != tuple(
            sorted(item.source_row_number for item in self.observations)
        ):
            raise ValueError("Observations must preserve source order.")
        if tuple(item.source_row_number for item in self.issues) != tuple(
            sorted(item.source_row_number for item in self.issues)
        ):
            raise ValueError("Issues must preserve source order.")

        for item in (*self.observations, *self.issues):
            source = item.source_provenance
            if (
                source.source_path != self.provenance.source_path
                or source.source_sha256 != self.provenance.source_sha256
                or source.source_format is not self.provenance.source_format
                or source.sheet_name != self.provenance.sheet_name
                or source.header_row != self.provenance.header_row
                or source.adapter_name != self.provenance.adapter_name
                or source.adapter_version != self.provenance.adapter_version
                or source.adapter_schema_version != self.provenance.adapter_schema_version
                or source.score_transform != self.provenance.score_transform
                or source.column_mapping != self.provenance.column_mapping
                or source.metadata != self.provenance.metadata
            ):
                raise ValueError("Row source provenance must match batch source provenance.")
        if self.observations and self.provenance.score_direction is None:
            raise ValueError("A batch containing observations requires a score direction.")
        if any(
            item.score_direction is not self.provenance.score_direction
            for item in self.observations
        ):
            raise ValueError("Observation score direction must match batch provenance.")
        return self


__all__ = [
    "HitStatus",
    "PharmacophoreImportIssue",
    "PharmacophoreImportProvenance",
    "PharmacophoreImportResult",
    "PharmacophoreIssueCode",
    "PharmacophoreObservation",
    "PharmacophoreSourceProvenance",
    "ResultState",
    "ScoreDirection",
]
