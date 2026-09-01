from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from hashlib import sha256
from typing import cast

from pydantic import Field, ValidationInfo, field_serializer, field_validator

from .ids import (
    FrozenDomainModel,
    freeze_json_mapping,
    freeze_string_mapping,
    thaw_json_value,
    thaw_string_mapping,
)


class ProvenanceRecord(FrozenDomainModel):
    engine_name: str
    engine_version: str | None
    algorithm_name: str
    algorithm_version: str | None
    schema_version: str
    parameters: Mapping[str, object] = Field(default_factory=dict)
    input_hashes: Mapping[str, str]
    random_seed: int | None = None
    dependency_versions: Mapping[str, object] = Field(default_factory=dict)
    platform: Mapping[str, object] = Field(default_factory=dict)
    created_at: datetime

    @field_validator("parameters", mode="before")
    @classmethod
    def _normalize_parameters(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="parameters")

    @field_validator("parameters", mode="after")
    @classmethod
    def _refreeze_parameters(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="parameters")

    @field_validator("input_hashes", mode="before")
    @classmethod
    def _normalize_hashes(cls, value: object) -> Mapping[str, str]:
        normalized = {
            key: hash_value.lower()
            for key, hash_value in dict(
                freeze_string_mapping(
                    value,
                    field_name="input_hashes",
                    value_name="strings",
                )
            ).items()
        }
        if not normalized:
            raise ValueError("input_hashes must include at least one SHA-256 digest.")
        for hash_value in normalized.values():
            if len(hash_value) != 64 or any(ch not in "0123456789abcdef" for ch in hash_value):
                raise ValueError("Input hashes must be valid SHA-256 hex digests.")
        return cast(
            Mapping[str, str],
            freeze_string_mapping(
                normalized,
                field_name="input_hashes",
                value_name="strings",
            ),
        )

    @field_validator("input_hashes", mode="after")
    @classmethod
    def _refreeze_hashes(cls, value: Mapping[str, str]) -> Mapping[str, str]:
        return freeze_string_mapping(value, field_name="input_hashes", value_name="strings")

    @field_validator("dependency_versions", "platform", mode="before")
    @classmethod
    def _normalize_json_maps(cls, value: object, info: ValidationInfo) -> Mapping[str, object]:
        field_name = info.field_name or "payload"
        return freeze_json_mapping(value, field_name=field_name)

    @field_validator("dependency_versions", "platform", mode="after")
    @classmethod
    def _refreeze_json_maps(
        cls,
        value: Mapping[str, object],
        info: ValidationInfo,
    ) -> Mapping[str, object]:
        field_name = info.field_name or "payload"
        return freeze_json_mapping(value, field_name=field_name)

    @field_validator("created_at")
    @classmethod
    def _require_utc_aware_timestamp(cls, value: datetime) -> datetime:
        offset = value.utcoffset()
        if value.tzinfo is None or offset is None:
            raise ValueError("created_at must be timezone-aware and UTC.")
        if offset.total_seconds() != 0:
            raise ValueError("created_at must be in UTC.")
        return value

    @field_serializer("created_at")
    def _serialize_created_at(self, value: datetime) -> str:
        return value.isoformat().replace("+00:00", "Z")

    @field_serializer("parameters", "dependency_versions", "platform")
    def _serialize_json_mapping(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    @field_serializer("input_hashes")
    def _serialize_hashes(self, value: Mapping[str, str]) -> dict[str, str]:
        return thaw_string_mapping(value)

    @staticmethod
    def hash_bytes(payload: bytes) -> str:
        return sha256(payload).hexdigest()
