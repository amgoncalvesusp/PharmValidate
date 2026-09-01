from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import ClassVar
from uuid import UUID

from pydantic import Field, ValidationInfo, field_serializer, field_validator

from .ids import EntityId, FrozenDomainModel, freeze_json_mapping, thaw_json_value


class MoleculeRecord(EntityId):
    canonical_smiles: str
    original_smiles: str | None = None
    isomeric_smiles: str | None = None


class ChildRecord(EntityId):
    parent_uuid: UUID
    parent_record_type: ClassVar[type[EntityId]]


class MicrospeciesRecord(ChildRecord):
    parent_record_type = MoleculeRecord
    formal_charge: int


class StereoisomerRecord(ChildRecord):
    parent_record_type = MicrospeciesRecord


class ConformerRecord(ChildRecord):
    parent_record_type = StereoisomerRecord
    coordinates_locator: str
    energy_kcal_mol: float | None = None
    delta_energy_kcal_mol: float | None = None
    generator: Mapping[str, object] | None = None
    metadata: Mapping[str, object] | None = None

    @field_validator("generator", "metadata", mode="before")
    @classmethod
    def _freeze_optional_json_mapping(
        cls,
        value: object | None,
        info: ValidationInfo,
    ) -> Mapping[str, object] | None:
        if value is None:
            return None
        field_name = info.field_name or "payload"
        return freeze_json_mapping(value, field_name=field_name)

    @field_validator("generator", "metadata", mode="after")
    @classmethod
    def _refreeze_optional_json_mapping(
        cls,
        value: Mapping[str, object] | None,
        info: ValidationInfo,
    ) -> Mapping[str, object] | None:
        if value is None:
            return None
        field_name = info.field_name or "payload"
        return freeze_json_mapping(value, field_name=field_name)

    @field_serializer("generator", "metadata")
    def _serialize_optional_json_mapping(self, value: Mapping[str, object] | None) -> object:
        if value is None:
            return None
        return thaw_json_value(value)


DomainRecord = MoleculeRecord | MicrospeciesRecord | StereoisomerRecord | ConformerRecord


class LineageIndex(FrozenDomainModel):
    records: Mapping[UUID, DomainRecord] = Field(default_factory=dict)

    @field_validator("records", mode="before")
    @classmethod
    def _freeze_records(cls, value: object) -> Mapping[UUID, DomainRecord]:
        if not isinstance(value, Mapping):
            raise ValueError("records must be a mapping.")
        return MappingProxyType(dict(value))

    @field_validator("records", mode="after")
    @classmethod
    def _refreeze_records(cls, value: Mapping[UUID, DomainRecord]) -> Mapping[UUID, DomainRecord]:
        return MappingProxyType(dict(value))

    @classmethod
    def from_records(cls, records: Iterable[DomainRecord]) -> LineageIndex:
        record_list = list(records)
        record_map = {record.uuid: record for record in record_list}
        if len(record_map) != len(record_list):
            raise ValueError("Duplicate record UUID in lineage index.")

        index = cls(records=record_map)

        for record in record_map.values():
            if isinstance(record, ChildRecord):
                index._detect_cycle(record, record_map)
                parent = record_map.get(record.parent_uuid)
                if parent is None:
                    raise ValueError(f"Missing parent for record {record.user_id}.")
                if not isinstance(parent, record.parent_record_type):
                    expected_name = record.parent_record_type.__name__
                    raise ValueError(f"Expected parent type {expected_name} for {record.user_id}.")

        return index

    def require_parent(self, record: ChildRecord) -> EntityId:
        parent = self.records.get(record.parent_uuid)
        if parent is None:
            raise ValueError(f"Missing parent for record {record.user_id}.")
        if not isinstance(parent, record.parent_record_type):
            raise ValueError(
                f"Expected parent type {record.parent_record_type.__name__} for {record.user_id}."
            )
        return parent

    @staticmethod
    def _detect_cycle(record: ChildRecord, record_map: dict[UUID, DomainRecord]) -> None:
        seen: set[UUID] = {record.uuid}
        current: ChildRecord | DomainRecord = record

        while isinstance(current, ChildRecord):
            parent = record_map.get(current.parent_uuid)
            if parent is None:
                return
            if parent.uuid in seen:
                raise ValueError(f"Cycle detected in lineage for record {record.user_id}.")
            seen.add(parent.uuid)
            current = parent
