from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from enum import Enum
from pathlib import PurePath
from typing import cast
from uuid import UUID

from pydantic import field_validator, model_validator
from rdkit import Chem
from rdkit.Chem.rdchem import Mol

from pharmvalidate.chemistry.conformers import ConformerGenerationConfig
from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.domain.molecules import MicrospeciesRecord, MoleculeRecord, StereoisomerRecord

CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION = 1
CONFORMER_BATCH_SEED_RULE_VERSION = "parent-seed-v1"
RISKY_FORMULA_PREFIXES = ("=", "+", "-", "@")


class ConformerBatchErrorCode(str, Enum):
    CHECKPOINT_MISMATCH = "CHECKPOINT_MISMATCH"
    IO_ERROR = "IO_ERROR"
    SHARD_VALIDATION_ERROR = "SHARD_VALIDATION_ERROR"
    UNSAFE_IDENTIFIER = "UNSAFE_IDENTIFIER"


class ConformerBatchError(RuntimeError):
    def __init__(
        self,
        code: ConformerBatchErrorCode,
        message: str,
        *,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ConformerBatchCheckpointMismatchError(ConformerBatchError):
    def __init__(self, message: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(ConformerBatchErrorCode.CHECKPOINT_MISMATCH, message, details=details)


class ConformerBatchIOError(ConformerBatchError):
    def __init__(self, message: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(ConformerBatchErrorCode.IO_ERROR, message, details=details)


class ConformerBatchShardValidationError(ConformerBatchError):
    def __init__(self, message: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(ConformerBatchErrorCode.SHARD_VALIDATION_ERROR, message, details=details)


def require_safe_identifier(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must be non-empty.")

    candidate = PurePath(normalized)
    if (
        candidate.is_absolute()
        or ".." in candidate.parts
        or any(separator in normalized for separator in ("/", "\\"))
    ):
        raise ValueError(f"{field_name} contains an unsafe path-like identifier.")

    return normalized


def require_safe_relative_locator(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must be non-empty.")

    path_part = normalized.split("#", maxsplit=1)[0]
    candidate = PurePath(path_part)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(f"{field_name} contains an unsafe relative locator.")
    return normalized


class ConformerVariantInput(FrozenDomainModel):
    microspecies_record: MicrospeciesRecord
    stereoisomer_record: StereoisomerRecord
    structure_block: str

    @field_validator("structure_block")
    @classmethod
    def _validate_structure_block(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("structure_block must be non-empty.")
        return value

    @model_validator(mode="after")
    def _validate_lineage(self) -> ConformerVariantInput:
        require_safe_identifier(
            self.microspecies_record.user_id,
            field_name="microspecies_record.user_id",
        )
        require_safe_identifier(
            self.stereoisomer_record.user_id,
            field_name="stereoisomer_record.user_id",
        )
        if self.stereoisomer_record.parent_uuid != self.microspecies_record.uuid:
            raise ValueError(
                "stereoisomer_record.parent_uuid must reference microspecies_record.uuid."
            )
        return self

    @classmethod
    def from_structure(
        cls,
        *,
        parent_uuid: UUID,
        microspecies_uuid: UUID,
        microspecies_id: str,
        formal_charge: int,
        stereoisomer_uuid: UUID,
        stereoisomer_id: str,
        molecule: Mol,
    ) -> ConformerVariantInput:
        return cls(
            microspecies_record=MicrospeciesRecord(
                uuid=microspecies_uuid,
                parent_uuid=parent_uuid,
                user_id=microspecies_id,
                formal_charge=formal_charge,
            ),
            stereoisomer_record=StereoisomerRecord(
                uuid=stereoisomer_uuid,
                parent_uuid=microspecies_uuid,
                user_id=stereoisomer_id,
            ),
            structure_block=Chem.MolToMolBlock(Chem.Mol(molecule)),
        )


class ConformerBatchParent(FrozenDomainModel):
    parent_record: MoleculeRecord
    variants: tuple[ConformerVariantInput, ...]

    @field_validator("variants", mode="before")
    @classmethod
    def _freeze_variants(cls, value: object) -> tuple[ConformerVariantInput, ...]:
        if not isinstance(value, Iterable) or isinstance(value, str | bytes | bytearray):
            raise ValueError("variants must be a sequence of ConformerVariantInput entries.")
        return tuple(cast(Iterable[ConformerVariantInput], value))

    @model_validator(mode="after")
    def _validate_parent(self) -> ConformerBatchParent:
        require_safe_identifier(self.parent_record.user_id, field_name="parent_record.user_id")
        if not self.variants:
            raise ValueError("variants must contain at least one entry.")

        seen_microspecies: set[UUID] = set()
        seen_stereoisomers: set[UUID] = set()
        for variant in self.variants:
            if variant.microspecies_record.parent_uuid != self.parent_record.uuid:
                raise ValueError("Microspecies parent_uuid must reference parent_record.uuid.")
            if variant.microspecies_record.uuid in seen_microspecies:
                raise ValueError("Duplicate microspecies UUID in parent batch.")
            if variant.stereoisomer_record.uuid in seen_stereoisomers:
                raise ValueError("Duplicate stereoisomer UUID in parent batch.")
            seen_microspecies.add(variant.microspecies_record.uuid)
            seen_stereoisomers.add(variant.stereoisomer_record.uuid)
        return self

    @classmethod
    def from_structure(
        cls,
        *,
        parent_record: MoleculeRecord,
        microspecies_uuid: UUID,
        microspecies_id: str,
        formal_charge: int,
        stereoisomer_uuid: UUID,
        stereoisomer_id: str,
        molecule: Mol,
    ) -> ConformerBatchParent:
        return cls(
            parent_record=parent_record,
            variants=(
                ConformerVariantInput.from_structure(
                    parent_uuid=parent_record.uuid,
                    microspecies_uuid=microspecies_uuid,
                    microspecies_id=microspecies_id,
                    formal_charge=formal_charge,
                    stereoisomer_uuid=stereoisomer_uuid,
                    stereoisomer_id=stereoisomer_id,
                    molecule=molecule,
                ),
            ),
        )


class ConformerManifestRow(FrozenDomainModel):
    ensemble_record_index: int
    parent_uuid: UUID
    parent_id: str
    microspecies_uuid: UUID
    microspecies_id: str
    stereoisomer_uuid: UUID
    stereoisomer_id: str
    conformer_uuid: UUID
    conformer_id: str
    coordinates_locator: str
    energy_kcal_mol: float | None = None
    delta_energy_kcal_mol: float | None = None
    minimizer: str | None = None
    seed: int

    @model_validator(mode="after")
    def _validate_identifiers(self) -> ConformerManifestRow:
        for field_name in (
            "parent_id",
            "microspecies_id",
            "stereoisomer_id",
            "conformer_id",
        ):
            require_safe_identifier(getattr(self, field_name), field_name=field_name)
        require_safe_relative_locator(self.coordinates_locator, field_name="coordinates_locator")
        if self.ensemble_record_index <= 0:
            raise ValueError("ensemble_record_index must be positive.")
        if self.seed <= 0:
            raise ValueError("seed must be positive.")
        return self


class ConformerBatchCheckpoint(FrozenDomainModel):
    schema_version: int = CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION
    seed_rule_version: str = CONFORMER_BATCH_SEED_RULE_VERSION
    input_sha256: str
    config_sha256: str
    completed_parent_uuids: tuple[UUID, ...] = ()

    @field_validator("completed_parent_uuids", mode="before")
    @classmethod
    def _freeze_completed(cls, value: object) -> tuple[UUID, ...]:
        if value is None:
            return ()
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            raise ValueError("completed_parent_uuids must be a sequence of UUIDs.")
        return tuple(cast(Sequence[UUID], value))

    @model_validator(mode="after")
    def _validate_completed(self) -> ConformerBatchCheckpoint:
        if self.schema_version != CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION:
            raise ValueError("Unsupported checkpoint schema version.")
        if len(set(self.completed_parent_uuids)) != len(self.completed_parent_uuids):
            raise ValueError("completed_parent_uuids must be unique.")
        return self


class ConformerBatchConfig(FrozenDomainModel):
    conformer_config: ConformerGenerationConfig
    write_manifest_xlsx: bool = False
    write_mol2: bool = False


class ConformerBatchResult(FrozenDomainModel):
    output_dir: str
    checkpoint_path: str
    ensemble_sdf_path: str
    manifest_parquet_path: str
    manifest_xlsx_path: str | None = None
    mol2_path: str | None = None
    completed_parent_uuids: tuple[UUID, ...] = ()
    completed_parent_count: int
    generated_parent_count: int
    total_conformer_count: int
    cancelled: bool = False

    @model_validator(mode="after")
    def _validate_counts(self) -> ConformerBatchResult:
        if self.completed_parent_count < 0 or self.generated_parent_count < 0:
            raise ValueError("Parent counts must be non-negative.")
        if self.total_conformer_count < 0:
            raise ValueError("total_conformer_count must be non-negative.")
        return self


__all__ = [
    "CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION",
    "CONFORMER_BATCH_SEED_RULE_VERSION",
    "ConformerBatchCheckpoint",
    "ConformerBatchCheckpointMismatchError",
    "ConformerBatchConfig",
    "ConformerBatchError",
    "ConformerBatchErrorCode",
    "ConformerBatchIOError",
    "ConformerBatchParent",
    "ConformerBatchResult",
    "ConformerBatchShardValidationError",
    "ConformerManifestRow",
    "ConformerVariantInput",
    "RISKY_FORMULA_PREFIXES",
    "require_safe_identifier",
    "require_safe_relative_locator",
]
