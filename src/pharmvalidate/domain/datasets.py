from __future__ import annotations

import math
from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType
from typing import Literal

from pydantic import (
    Field,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

from .ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value


class DatasetClass(str, Enum):
    ACTIVE = "active"
    DECOY = "decoy"


class DatasetSourceFormat(str, Enum):
    CSV = "csv"
    XLSX = "xlsx"
    SDF = "sdf"
    MOL2 = "mol2"


class DatasetIssueSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"


class DatasetIssueCode(str, Enum):
    MISSING_COLUMN = "MISSING_COLUMN"
    AMBIGUOUS_CLASS_MAPPING = "AMBIGUOUS_CLASS_MAPPING"
    UNKNOWN_CLASS = "UNKNOWN_CLASS"
    DUPLICATE_ID = "DUPLICATE_ID"
    DUPLICATE_STRUCTURE = "DUPLICATE_STRUCTURE"
    CLASS_CONFLICT = "CLASS_CONFLICT"
    MISSING_ID = "MISSING_ID"
    MISSING_CLASS = "MISSING_CLASS"
    MISSING_SCORE = "MISSING_SCORE"
    NONFINITE_SCORE = "NONFINITE_SCORE"
    INVALID_SCORE = "INVALID_SCORE"
    INVALID_STRUCTURE = "INVALID_STRUCTURE"
    UNEXPECTED_CLASS_RATIO = "UNEXPECTED_CLASS_RATIO"


class DatasetColumn(FrozenDomainModel):
    name: str
    inferred_type: Literal["empty", "boolean", "integer", "number", "string", "mixed"]

    @field_validator("name")
    @classmethod
    def _require_nonempty_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Dataset column name must not be blank.")
        return normalized


class DatasetIssue(FrozenDomainModel):
    code: DatasetIssueCode
    severity: DatasetIssueSeverity
    message: str
    source_row_numbers: tuple[int, ...] = ()
    molecule_ids: tuple[str, ...] = ()
    details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("message")
    @classmethod
    def _require_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Dataset issue message must not be blank.")
        return value.strip()

    @field_validator("source_row_numbers")
    @classmethod
    def _validate_row_numbers(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(row_number <= 0 for row_number in value):
            raise ValueError("Dataset issue row numbers must be positive.")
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


class DatasetRecord(FrozenDomainModel):
    source_path: str
    source_sha256: str
    source_format: DatasetSourceFormat
    sheet_name: str | None = None
    header_row: int = Field(ge=1)
    row_count: int = Field(ge=0)
    columns: tuple[DatasetColumn, ...]
    source_rows: tuple[Mapping[str, object], ...]
    source_row_numbers: tuple[int, ...]
    sample_rows: tuple[Mapping[str, object], ...]
    missing_counts: Mapping[str, int]
    duplicate_candidate_ids: tuple[str, ...] = ()
    unique_class_values: tuple[str, ...] = ()

    @field_validator("source_sha256")
    @classmethod
    def _validate_source_hash(cls, value: str) -> str:
        normalized = value.lower()
        if len(normalized) != 64 or any(
            character not in "0123456789abcdef" for character in normalized
        ):
            raise ValueError("source_sha256 must be a SHA-256 hexadecimal digest.")
        return normalized

    @field_validator("source_rows", "sample_rows", mode="before")
    @classmethod
    def _freeze_rows(
        cls,
        value: object,
        info: ValidationInfo,
    ) -> tuple[Mapping[str, object], ...]:
        if not isinstance(value, list | tuple):
            raise ValueError(f"{info.field_name} must be a sequence of JSON objects.")
        return tuple(
            freeze_json_mapping(row, field_name=info.field_name or "rows") for row in value
        )

    @field_validator("source_rows", "sample_rows", mode="after")
    @classmethod
    def _refreeze_rows(
        cls,
        value: tuple[Mapping[str, object], ...],
        info: ValidationInfo,
    ) -> tuple[Mapping[str, object], ...]:
        return tuple(
            freeze_json_mapping(row, field_name=info.field_name or "rows") for row in value
        )

    @field_validator("missing_counts", mode="before")
    @classmethod
    def _freeze_missing_counts(cls, value: object) -> Mapping[str, int]:
        if not isinstance(value, Mapping):
            raise ValueError("missing_counts must be a mapping.")
        normalized: dict[str, int] = {}
        for key, count in value.items():
            if not isinstance(key, str) or not isinstance(count, int) or isinstance(count, bool):
                raise ValueError("missing_counts must map column names to integer counts.")
            if count < 0:
                raise ValueError("missing_counts cannot contain negative counts.")
            normalized[key] = count
        return MappingProxyType(dict(sorted(normalized.items())))

    @field_validator("missing_counts", mode="after")
    @classmethod
    def _refreeze_missing_counts(cls, value: Mapping[str, int]) -> Mapping[str, int]:
        return MappingProxyType(dict(sorted(value.items())))

    @model_validator(mode="after")
    def _validate_preview_consistency(self) -> DatasetRecord:
        if self.row_count != len(self.source_rows):
            raise ValueError("row_count must match the number of source rows.")
        if len(self.source_row_numbers) != self.row_count:
            raise ValueError("source_row_numbers must identify every source row exactly once.")
        molecular_source = self.source_format in {DatasetSourceFormat.SDF, DatasetSourceFormat.MOL2}
        first_excluded_row = 0 if molecular_source else self.header_row
        if any(row_number <= first_excluded_row for row_number in self.source_row_numbers):
            raise ValueError("Source row numbers must occur after the header row.")
        if tuple(sorted(set(self.source_row_numbers))) != self.source_row_numbers:
            raise ValueError("Source row numbers must be unique and strictly increasing.")
        if len(self.sample_rows) > self.row_count:
            raise ValueError("sample_rows cannot contain more rows than the source dataset.")
        column_names = tuple(column.name for column in self.columns)
        if len(set(column_names)) != len(column_names):
            raise ValueError("Dataset columns must have unique names.")
        if set(self.missing_counts) != set(column_names):
            raise ValueError("missing_counts must contain every dataset column exactly once.")
        for row in (*self.source_rows, *self.sample_rows):
            if set(row) != set(column_names):
                raise ValueError("Every source and sample row must contain every dataset column.")
        if self.sample_rows != self.source_rows[: len(self.sample_rows)]:
            raise ValueError("sample_rows must be the leading rows of source_rows.")
        if self.source_format is DatasetSourceFormat.CSV and self.sheet_name is not None:
            raise ValueError("CSV dataset records cannot specify a worksheet.")
        if molecular_source and (self.sheet_name is not None or self.header_row != 1):
            raise ValueError("Molecular datasets have no worksheet or configurable header row.")
        return self

    @field_serializer("source_rows", "sample_rows")
    def _serialize_rows(self, value: tuple[Mapping[str, object], ...]) -> object:
        return [thaw_json_value(row) for row in value]

    @field_serializer("missing_counts")
    def _serialize_missing_counts(self, value: Mapping[str, int]) -> dict[str, int]:
        return dict(value)


class ColumnMapping(FrozenDomainModel):
    molecule_id: str
    microspecies_id: str | None = None
    stereoisomer_id: str | None = None
    conformer_id: str | None = None
    experimental_class: str | None = None
    score: str | None = None
    structure: str | None = None
    hit_status: str | None = None
    result_state: str | None = None
    score_direction: str | None = None
    class_aliases: Mapping[str, DatasetClass] = Field(default_factory=dict)
    class_mapping_confirmed: bool = False

    @field_validator(
        "molecule_id",
        "microspecies_id",
        "stereoisomer_id",
        "conformer_id",
        "experimental_class",
        "score",
        "structure",
        "hit_status",
        "result_state",
        "score_direction",
    )
    @classmethod
    def _normalize_column_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Mapped column names must not be blank.")
        return normalized

    @field_validator("class_aliases", mode="before")
    @classmethod
    def _normalize_aliases(cls, value: object) -> Mapping[str, DatasetClass | str]:
        if not isinstance(value, Mapping):
            raise ValueError("class_aliases must be a mapping.")
        normalized: dict[str, DatasetClass | str] = {}
        for raw_alias, target in value.items():
            if not isinstance(raw_alias, str) or not raw_alias.strip():
                raise ValueError("Class aliases must be nonblank strings.")
            alias = raw_alias.strip().casefold()
            target_class = DatasetClass(target)
            if alias in {DatasetClass.ACTIVE.value, DatasetClass.DECOY.value} and (
                DatasetClass(alias) is not target_class
            ):
                raise ValueError(f"conflicting class aliases for {raw_alias!r}.")
            previous = normalized.get(alias)
            if previous is not None and DatasetClass(previous) is not target_class:
                raise ValueError(f"conflicting class aliases for {raw_alias!r}.")
            normalized[alias] = target_class
        return MappingProxyType(dict(sorted(normalized.items())))

    @field_validator("class_aliases", mode="after")
    @classmethod
    def _refreeze_aliases(
        cls,
        value: Mapping[str, DatasetClass],
    ) -> Mapping[str, DatasetClass]:
        return MappingProxyType(dict(sorted(value.items())))

    @model_validator(mode="after")
    def _reject_reused_columns(self) -> ColumnMapping:
        roles = [
            self.molecule_id,
            *([self.microspecies_id] if self.microspecies_id is not None else []),
            *([self.stereoisomer_id] if self.stereoisomer_id is not None else []),
            *([self.conformer_id] if self.conformer_id is not None else []),
            *([self.experimental_class] if self.experimental_class is not None else []),
            *([self.score] if self.score is not None else []),
            *([self.structure] if self.structure is not None else []),
            *([self.hit_status] if self.hit_status is not None else []),
            *([self.result_state] if self.result_state is not None else []),
            *([self.score_direction] if self.score_direction is not None else []),
        ]
        normalized = [column.casefold() for column in roles]
        if len(set(normalized)) != len(normalized):
            raise ValueError("A source column cannot be assigned to multiple roles.")
        if self.experimental_class is None and (self.class_aliases or self.class_mapping_confirmed):
            raise ValueError("Class aliases and confirmation require an experimental_class column.")
        return self

    @field_serializer("class_aliases")
    def _serialize_aliases(self, value: Mapping[str, DatasetClass]) -> dict[str, str]:
        return {alias: target.value for alias, target in value.items()}


class DatasetRow(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    molecule_id: str | None
    experimental_class: DatasetClass | None
    score: float | None = None
    structure: str | None = None
    canonical_structure: str | None = None
    raw_score: str | None = None
    source_values: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("molecule_id", "structure", "canonical_structure", "raw_score")
    @classmethod
    def _normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("score")
    @classmethod
    def _require_finite_score(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Dataset scores must be finite JSON numbers.")
        return value

    @field_validator("source_values", mode="before")
    @classmethod
    def _freeze_source_values(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="source_values")

    @field_validator("source_values", mode="after")
    @classmethod
    def _refreeze_source_values(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="source_values")

    @field_serializer("source_values")
    def _serialize_source_values(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class DatasetMappingResult(FrozenDomainModel):
    source_sha256: str
    mapping: ColumnMapping
    rows: tuple[DatasetRow, ...]
    issues: tuple[DatasetIssue, ...] = ()


class DatasetAuditResult(FrozenDomainModel):
    rows: tuple[DatasetRow, ...]
    issues: tuple[DatasetIssue, ...]
    canonical_structure_by_id: Mapping[str, str] = Field(default_factory=dict)
    active_count: int = Field(ge=0)
    decoy_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    is_valid: bool

    @field_validator("canonical_structure_by_id", mode="before")
    @classmethod
    def _freeze_canonical_structures(cls, value: object) -> Mapping[str, str]:
        if not isinstance(value, Mapping):
            raise ValueError("canonical_structure_by_id must be a mapping.")
        normalized: dict[str, str] = {}
        for molecule_id, structure in value.items():
            if not isinstance(molecule_id, str) or not isinstance(structure, str):
                raise ValueError("Canonical structure mapping values must be strings.")
            normalized[molecule_id] = structure
        return MappingProxyType(dict(sorted(normalized.items())))

    @field_validator("canonical_structure_by_id", mode="after")
    @classmethod
    def _refreeze_canonical_structures(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return MappingProxyType(dict(sorted(value.items())))

    @model_validator(mode="after")
    def _validate_summary(self) -> DatasetAuditResult:
        actual_errors = sum(issue.severity is DatasetIssueSeverity.ERROR for issue in self.issues)
        actual_warnings = sum(
            issue.severity is DatasetIssueSeverity.WARNING for issue in self.issues
        )
        if self.error_count != actual_errors or self.warning_count != actual_warnings:
            raise ValueError("Audit issue counts must match issue severities.")
        if self.is_valid != (self.error_count == 0):
            raise ValueError("is_valid must be true exactly when there are no audit errors.")
        return self

    @field_serializer("canonical_structure_by_id")
    def _serialize_canonical_structures(self, value: Mapping[str, str]) -> dict[str, str]:
        return dict(value)


__all__ = [
    "ColumnMapping",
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
]
