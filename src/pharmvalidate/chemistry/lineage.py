from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import cast
from uuid import UUID

from pydantic import Field, ValidationInfo, field_serializer, field_validator

from pharmvalidate.chemistry.conversion import ConversionResult
from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.molecules import MicrospeciesRecord, MoleculeRecord


class Smiles2DockingExportRow(FrozenDomainModel):
    molecule_id: str
    smiles: str
    canonical_smiles: str
    isomeric_smiles: str
    formal_charge: int
    parent_uuid: UUID

    @classmethod
    def from_record(
        cls,
        record: ConversionResult | MoleculeRecord,
    ) -> Smiles2DockingExportRow:
        if isinstance(record, ConversionResult):
            return cls(
                molecule_id=record.record.user_id,
                smiles=record.isomeric_smiles,
                canonical_smiles=record.canonical_smiles,
                isomeric_smiles=record.isomeric_smiles,
                formal_charge=record.formal_charge,
                parent_uuid=record.record.uuid,
            )

        smiles = record.isomeric_smiles or record.canonical_smiles
        if not smiles.strip():
            raise ValueError(
                f"Record {record.user_id} does not contain an exportable SMILES string."
            )

        return cls(
            molecule_id=record.user_id,
            smiles=smiles,
            canonical_smiles=record.canonical_smiles,
            isomeric_smiles=smiles,
            formal_charge=0,
            parent_uuid=record.uuid,
        )


class ResolvedSmiles2DockingImportMapping(FrozenDomainModel):
    user_id_column: str
    parent_uuid_column: str
    formal_charge_column: str


class Smiles2DockingImportMapping(FrozenDomainModel):
    user_id_column: tuple[str, ...] = ("Microspecies_ID", "Molecule_ID")
    parent_uuid_column: tuple[str, ...] = ("Parent_UUID",)
    formal_charge_column: tuple[str, ...] = ("Formal_Charge",)

    @field_validator("user_id_column", "parent_uuid_column", "formal_charge_column", mode="before")
    @classmethod
    def _coerce_column_candidates(
        cls,
        value: object,
        info: ValidationInfo,
    ) -> tuple[str, ...]:
        field_name = info.field_name or "column"
        if isinstance(value, str):
            normalized = (value,)
        elif isinstance(value, tuple | list):
            normalized = tuple(item for item in value if isinstance(item, str) and item.strip())
        else:
            raise ValueError(f"{field_name} must be a column name or non-empty sequence of names.")
        if not normalized:
            raise ValueError(f"{field_name} must contain at least one column name.")
        return normalized

    def resolve(self, headers: list[str]) -> ResolvedSmiles2DockingImportMapping:
        return ResolvedSmiles2DockingImportMapping(
            user_id_column=_resolve_column(headers, self.user_id_column, field_label="user_id"),
            parent_uuid_column=_resolve_column(
                headers,
                self.parent_uuid_column,
                field_label="parent_uuid",
            ),
            formal_charge_column=_resolve_column(
                headers,
                self.formal_charge_column,
                field_label="formal_charge",
            ),
        )


class Smiles2DockingImportError(FrozenDomainModel):
    row_number: int
    message: str
    row_data: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("row_data", mode="before")
    @classmethod
    def _freeze_row_data(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="row_data")

    @field_validator("row_data", mode="after")
    @classmethod
    def _refreeze_row_data(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="row_data")

    @field_serializer("row_data")
    def _serialize_row_data(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class Smiles2DockingImportResult(FrozenDomainModel):
    records: tuple[MicrospeciesRecord, ...] = ()
    errors: tuple[Smiles2DockingImportError, ...] = ()

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, index: int) -> MicrospeciesRecord:
        return self.records[index]


def normalize_row_data(row: Mapping[str, object]) -> Mapping[str, object]:
    return cast(Mapping[str, object], MappingProxyType(dict(sorted(row.items()))))


def _resolve_column(
    headers: list[str],
    candidates: tuple[str, ...],
    *,
    field_label: str,
) -> str:
    matches = [header for header in headers if header in candidates]
    if not matches:
        expected = ", ".join(candidates)
        raise ValueError(f"Missing required column for {field_label}. Expected one of: {expected}.")
    if len(matches) > 1:
        matched = ", ".join(matches)
        raise ValueError(f"Ambiguous column mapping for {field_label}. Matched columns: {matched}.")
    return matches[0]


__all__ = [
    "ResolvedSmiles2DockingImportMapping",
    "Smiles2DockingExportRow",
    "Smiles2DockingImportError",
    "Smiles2DockingImportMapping",
    "Smiles2DockingImportResult",
    "normalize_row_data",
]
