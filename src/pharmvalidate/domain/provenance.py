from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from hashlib import sha256
from typing import Any

from pydantic import Field, field_serializer, field_validator

from .ids import FrozenDomainModel


def _normalize_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _normalize_value(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_normalize_value(item) for item in value]
    return value


class ProvenanceRecord(FrozenDomainModel):
    engine_name: str
    engine_version: str | None
    algorithm_name: str
    algorithm_version: str | None
    schema_version: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    input_hashes: dict[str, str]
    random_seed: int | None = None
    dependency_versions: dict[str, str | None] = Field(default_factory=dict)
    platform: dict[str, str | None] = Field(default_factory=dict)
    created_at: datetime

    @field_validator("parameters", mode="before")
    @classmethod
    def _normalize_parameters(cls, value: Mapping[str, Any]) -> dict[str, Any]:
        return _normalize_value(dict(value))

    @field_validator("input_hashes", mode="before")
    @classmethod
    def _normalize_hashes(cls, value: Mapping[str, str]) -> dict[str, str]:
        normalized = {key: value[key].lower() for key in sorted(value)}
        for hash_value in normalized.values():
            if len(hash_value) != 64 or any(ch not in "0123456789abcdef" for ch in hash_value):
                raise ValueError("Input hashes must be valid SHA-256 hex digests.")
        return normalized

    @field_validator("dependency_versions", "platform", mode="before")
    @classmethod
    def _normalize_string_maps(cls, value: Mapping[str, str | None]) -> dict[str, str | None]:
        return {key: value[key] for key in sorted(value)}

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

    @staticmethod
    def hash_bytes(payload: bytes) -> str:
        return sha256(payload).hexdigest()
