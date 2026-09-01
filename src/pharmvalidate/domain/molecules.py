from __future__ import annotations

from collections.abc import Iterable
from typing import Any, ClassVar
from uuid import UUID

from pydantic import Field

from .ids import EntityId, FrozenDomainModel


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
    generator: dict[str, Any | None] | None = None
    metadata: dict[str, Any | None] | None = None


DomainRecord = MoleculeRecord | MicrospeciesRecord | StereoisomerRecord | ConformerRecord


class LineageIndex(FrozenDomainModel):
    records: dict[UUID, DomainRecord] = Field(default_factory=dict)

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
