from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from enum import Enum, StrEnum
from pathlib import PurePath
from typing import cast
from uuid import UUID

from pydantic import Field, field_serializer, field_validator, model_validator
from rdkit import Chem
from rdkit.Chem.rdchem import Mol

from pharmvalidate.chemistry.conformers import ConformerGenerationConfig
from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.molecules import MicrospeciesRecord, MoleculeRecord, StereoisomerRecord

CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION = 2
CONFORMER_BATCH_SEED_RULE_VERSION = "parent-seed-v1"
RISKY_FORMULA_PREFIXES = ("=", "+", "-", "@")
_JOB_KIND = re.compile(r"^[a-z][a-z0-9_.-]*$")


def require_job_type_identifier(value: str, *, field_name: str = "job_type") -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty.")
    if _JOB_KIND.fullmatch(normalized) is None:
        raise ValueError("job_type must use a stable lowercase dotted identifier.")
    return normalized


class ConformerBatchErrorCode(str, Enum):
    CHECKPOINT_MISMATCH = "CHECKPOINT_MISMATCH"
    EXPORT_BACKEND_UNAVAILABLE = "EXPORT_BACKEND_UNAVAILABLE"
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


class ConformerBatchExportBackendError(ConformerBatchError):
    def __init__(self, message: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(
            ConformerBatchErrorCode.EXPORT_BACKEND_UNAVAILABLE,
            message,
            details=details,
        )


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


def sanitize_parent_prefix(value: str) -> str:
    require_safe_identifier(value, field_name="parent_record.user_id")
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", value.strip()).strip("_")
    if not normalized:
        raise ValueError("parent_record.user_id does not contain any canonical identifier text.")
    return normalized


class ConformerVariantInput(FrozenDomainModel):
    microspecies_record: MicrospeciesRecord
    stereoisomer_record: StereoisomerRecord
    microspecies_index: int
    stereoisomer_index: int
    structure_block: str

    @field_validator("structure_block")
    @classmethod
    def _validate_structure_block(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("structure_block must be non-empty.")
        return value

    @field_validator("microspecies_index", "stereoisomer_index")
    @classmethod
    def _validate_positive_index(cls, value: int) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError("Variant indices must be positive integers.")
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

    def canonical_microspecies_id(self, parent_prefix: str) -> str:
        return f"{parent_prefix}__ms{self.microspecies_index:02d}"

    def canonical_stereoisomer_id(self, parent_prefix: str) -> str:
        return (
            f"{parent_prefix}__ms{self.microspecies_index:02d}" f"__st{self.stereoisomer_index:02d}"
        )

    @classmethod
    def from_structure(
        cls,
        *,
        parent_uuid: UUID,
        microspecies_uuid: UUID,
        microspecies_id: str,
        microspecies_index: int,
        formal_charge: int,
        stereoisomer_uuid: UUID,
        stereoisomer_id: str,
        stereoisomer_index: int,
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
            microspecies_index=microspecies_index,
            stereoisomer_index=stereoisomer_index,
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
        parent_prefix = sanitize_parent_prefix(self.parent_record.user_id)
        if not self.variants:
            raise ValueError("variants must contain at least one entry.")

        seen_stereoisomers: set[UUID] = set()
        seen_index_pairs: set[tuple[int, int]] = set()
        microspecies_by_index: dict[int, UUID] = {}
        microspecies_index_by_uuid: dict[UUID, int] = {}
        canonical_stereoisomer_ids: set[str] = set()
        for variant in self.variants:
            if variant.microspecies_record.parent_uuid != self.parent_record.uuid:
                raise ValueError("Microspecies parent_uuid must reference parent_record.uuid.")
            if variant.stereoisomer_record.uuid in seen_stereoisomers:
                raise ValueError("Duplicate stereoisomer UUID in parent batch.")
            index_pair = (variant.microspecies_index, variant.stereoisomer_index)
            if index_pair in seen_index_pairs:
                raise ValueError("Duplicate microspecies/stereoisomer index pair in parent batch.")
            seen_index_pairs.add(index_pair)
            existing_index = microspecies_index_by_uuid.get(variant.microspecies_record.uuid)
            if existing_index is None:
                microspecies_index_by_uuid[variant.microspecies_record.uuid] = (
                    variant.microspecies_index
                )
            elif existing_index != variant.microspecies_index:
                raise ValueError(
                    "Variants that share a microspecies UUID must also share "
                    "the same microspecies index."
                )
            existing_microspecies_uuid = microspecies_by_index.get(variant.microspecies_index)
            if existing_microspecies_uuid is None:
                microspecies_by_index[variant.microspecies_index] = variant.microspecies_record.uuid
            elif existing_microspecies_uuid != variant.microspecies_record.uuid:
                raise ValueError(
                    "Variants that share a microspecies_index must also share "
                    "the same microspecies UUID."
                )
            canonical_stereoisomer_id = variant.canonical_stereoisomer_id(parent_prefix)
            if canonical_stereoisomer_id in canonical_stereoisomer_ids:
                raise ValueError(
                    "Canonical stereoisomer IDs must be unique within one parent batch."
                )
            canonical_stereoisomer_ids.add(canonical_stereoisomer_id)
            seen_stereoisomers.add(variant.stereoisomer_record.uuid)
        return self

    @property
    def canonical_parent_id(self) -> str:
        return sanitize_parent_prefix(self.parent_record.user_id)

    @classmethod
    def from_structure(
        cls,
        *,
        parent_record: MoleculeRecord,
        microspecies_uuid: UUID,
        microspecies_id: str,
        microspecies_index: int,
        formal_charge: int,
        stereoisomer_uuid: UUID,
        stereoisomer_id: str,
        stereoisomer_index: int,
        molecule: Mol,
    ) -> ConformerBatchParent:
        return cls(
            parent_record=parent_record,
            variants=(
                ConformerVariantInput.from_structure(
                    parent_uuid=parent_record.uuid,
                    microspecies_uuid=microspecies_uuid,
                    microspecies_id=microspecies_id,
                    microspecies_index=microspecies_index,
                    formal_charge=formal_charge,
                    stereoisomer_uuid=stereoisomer_uuid,
                    stereoisomer_id=stereoisomer_id,
                    stereoisomer_index=stereoisomer_index,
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

    @field_validator("energy_kcal_mol", "delta_energy_kcal_mol")
    @classmethod
    def _validate_optional_finite_float(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if not math.isfinite(value):
            raise ValueError("Optional energy values must be finite JSON-safe numbers.")
        return float(value)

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


class ConformerShardEvidence(FrozenDomainModel):
    parent_uuid: UUID
    sha256: str
    record_count: int
    conformer_id_digest: str
    variant_digest: str

    @field_validator("sha256", "conformer_id_digest", "variant_digest")
    @classmethod
    def _validate_non_empty_digest(cls, value: str) -> str:
        normalized = value.strip().lower()
        if len(normalized) != 64 or any(
            character not in "0123456789abcdef" for character in normalized
        ):
            raise ValueError("Shard evidence digests must be lowercase SHA-256 hex strings.")
        return normalized

    @field_validator("record_count")
    @classmethod
    def _validate_record_count(cls, value: int) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError("record_count must be a positive integer.")
        return value


class ConformerBatchCheckpoint(FrozenDomainModel):
    schema_version: int = CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION
    seed_rule_version: str = CONFORMER_BATCH_SEED_RULE_VERSION
    input_sha256: str
    config_sha256: str
    completed_parent_uuids: tuple[UUID, ...] = ()
    shard_evidence: Mapping[str, ConformerShardEvidence] = {}

    @field_validator("completed_parent_uuids", mode="before")
    @classmethod
    def _freeze_completed(cls, value: object) -> tuple[UUID, ...]:
        if value is None:
            return ()
        if not isinstance(value, Sequence) or isinstance(value, str | bytes | bytearray):
            raise ValueError("completed_parent_uuids must be a sequence of UUIDs.")
        return tuple(cast(Sequence[UUID], value))

    @field_validator("shard_evidence", mode="before")
    @classmethod
    def _freeze_shard_evidence(
        cls,
        value: object,
    ) -> Mapping[str, ConformerShardEvidence]:
        if not isinstance(value, Mapping):
            raise ValueError("shard_evidence must be a mapping.")
        normalized: dict[str, ConformerShardEvidence] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("shard_evidence keys must be parent UUID strings.")
            normalized[key] = (
                item
                if isinstance(item, ConformerShardEvidence)
                else ConformerShardEvidence.model_validate(item)
            )
        return cast(Mapping[str, ConformerShardEvidence], normalized)

    @model_validator(mode="after")
    def _validate_completed(self) -> ConformerBatchCheckpoint:
        if self.schema_version != CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION:
            raise ValueError("Unsupported checkpoint schema version.")
        if len(set(self.completed_parent_uuids)) != len(self.completed_parent_uuids):
            raise ValueError("completed_parent_uuids must be unique.")
        if len(self.shard_evidence) != len(self.completed_parent_uuids):
            raise ValueError("Every completed parent must have shard evidence.")
        for parent_uuid in self.completed_parent_uuids:
            evidence = self.shard_evidence.get(str(parent_uuid))
            if evidence is None:
                raise ValueError(f"Missing shard evidence for completed parent '{parent_uuid}'.")
            if evidence.parent_uuid != parent_uuid:
                raise ValueError(
                    "Shard evidence parent_uuid must match the mapping key/completed parent."
                )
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


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DispatchMode(StrEnum):
    AUTO = "auto"
    THREAD = "thread"
    PROCESS = "process"


class JobProgressEvent(FrozenDomainModel):
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    job_id: str
    completed_units: int
    total_units: int | None = None
    message: str
    current_entity_id: str | None = None

    @field_validator("timestamp")
    @classmethod
    def _require_utc(cls, value: datetime) -> datetime:
        offset = value.utcoffset()
        if value.tzinfo is None or offset is None or offset.total_seconds() != 0:
            raise ValueError("job progress timestamps must be timezone-aware UTC.")
        return value

    @field_validator("job_id", "message")
    @classmethod
    def _validate_required_text(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized

    @field_validator("current_entity_id")
    @classmethod
    def _validate_optional_entity(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("current_entity_id must not be empty.")
        return normalized

    @field_validator("completed_units")
    @classmethod
    def _validate_completed_units(cls, value: int) -> int:
        if isinstance(value, bool) or value < 0:
            raise ValueError("completed_units must be a non-negative integer.")
        return value

    @field_validator("total_units")
    @classmethod
    def _validate_total_units(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or value <= 0:
            raise ValueError("total_units must be a positive integer when provided.")
        return value

    @model_validator(mode="after")
    def _validate_progress_range(self) -> JobProgressEvent:
        if self.total_units is not None and self.completed_units > self.total_units:
            raise ValueError("completed_units must not exceed total_units.")
        return self

    @field_serializer("timestamp")
    def _serialize_timestamp(self, value: datetime) -> str:
        return value.isoformat().replace("+00:00", "Z")


class JobSnapshot(FrozenDomainModel):
    job_id: str
    job_type: str
    status: JobStatus
    dispatch_mode: DispatchMode
    worker_count: int
    submitted_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    completed_units: int = 0
    total_units: int | None = None
    message: str | None = None
    current_entity_id: str | None = None
    progress_events: tuple[JobProgressEvent, ...] = ()
    result_payload: Mapping[str, object] | None = None
    error_type: str | None = None
    error_message: str | None = None

    @field_validator("job_id", "job_type")
    @classmethod
    def _validate_job_text(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        if info.field_name == "job_type":
            return require_job_type_identifier(normalized, field_name=info.field_name)
        return normalized

    @field_validator("worker_count", "completed_units")
    @classmethod
    def _validate_nonnegative_ints(cls, value: int, info) -> int:
        if isinstance(value, bool) or value < 0:
            raise ValueError(f"{info.field_name} must be a non-negative integer.")
        if info.field_name == "worker_count" and value == 0:
            raise ValueError("worker_count must be positive.")
        return value

    @field_validator("total_units")
    @classmethod
    def _validate_optional_total(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or value <= 0:
            raise ValueError("total_units must be a positive integer when provided.")
        return value

    @field_validator("message", "current_entity_id", "error_type", "error_message")
    @classmethod
    def _validate_optional_text(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty when provided.")
        return normalized

    @field_validator("result_payload", mode="before")
    @classmethod
    def _freeze_result_payload(cls, value: object) -> Mapping[str, object] | None:
        if value is None:
            return None
        return freeze_json_mapping(value, field_name="result_payload")

    @field_validator("result_payload", mode="after")
    @classmethod
    def _refreeze_result_payload(
        cls,
        value: Mapping[str, object] | None,
    ) -> Mapping[str, object] | None:
        if value is None:
            return None
        return freeze_json_mapping(value, field_name="result_payload")

    @model_validator(mode="after")
    def _validate_snapshot(self) -> JobSnapshot:
        if self.total_units is not None and self.completed_units > self.total_units:
            raise ValueError("completed_units must not exceed total_units.")
        return self

    @field_serializer("submitted_at", "started_at", "finished_at")
    def _serialize_datetimes(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.isoformat().replace("+00:00", "Z")

    @field_serializer("result_payload")
    def _serialize_result_payload(self, value: Mapping[str, object] | None) -> object:
        if value is None:
            return None
        return thaw_json_value(value)


__all__ = [
    "CONFORMER_BATCH_CHECKPOINT_SCHEMA_VERSION",
    "CONFORMER_BATCH_SEED_RULE_VERSION",
    "ConformerBatchCheckpoint",
    "ConformerBatchCheckpointMismatchError",
    "ConformerBatchConfig",
    "ConformerBatchError",
    "ConformerBatchErrorCode",
    "ConformerBatchExportBackendError",
    "ConformerBatchIOError",
    "ConformerBatchParent",
    "ConformerBatchResult",
    "ConformerShardEvidence",
    "ConformerBatchShardValidationError",
    "ConformerManifestRow",
    "ConformerVariantInput",
    "DispatchMode",
    "JobProgressEvent",
    "JobSnapshot",
    "JobStatus",
    "RISKY_FORMULA_PREFIXES",
    "require_job_type_identifier",
    "require_safe_identifier",
    "require_safe_relative_locator",
    "sanitize_parent_prefix",
]
