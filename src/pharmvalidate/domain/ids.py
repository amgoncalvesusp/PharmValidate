from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class FrozenDomainModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )


def freeze_json_value(value: object, *, field_name: str) -> object:
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field_name} must contain only finite JSON numbers.")
        return value
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, Mapping):
        normalized: dict[str, object] = {}
        for key in sorted(value):
            if not isinstance(key, str):
                raise ValueError(f"{field_name} keys must be strings.")
            normalized[key] = freeze_json_value(value[key], field_name=field_name)
        return MappingProxyType(normalized)
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return tuple(freeze_json_value(item, field_name=field_name) for item in value)
    raise ValueError(f"{field_name} must contain only JSON-serializable values.")


def freeze_json_mapping(value: object, *, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a JSON object.")
    return cast(Mapping[str, object], freeze_json_value(value, field_name=field_name))


def freeze_string_mapping(
    value: object,
    *,
    field_name: str,
    value_name: str,
) -> Mapping[str, str]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a mapping.")

    normalized: dict[str, str] = {}
    for key in sorted(value):
        if not isinstance(key, str):
            raise ValueError(f"{field_name} keys must be strings.")
        item = value[key]
        if not isinstance(item, str):
            raise ValueError(f"{field_name} values must be {value_name}.")
        normalized[key] = item
    return MappingProxyType(normalized)


def thaw_json_value(value: object) -> object:
    if isinstance(value, Mapping):
        return {key: thaw_json_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [thaw_json_value(item) for item in value]
    return value


def thaw_string_mapping(value: Mapping[str, str]) -> dict[str, str]:
    return {key: item for key, item in value.items()}


class EntityId(FrozenDomainModel):
    uuid: UUID = Field(default_factory=uuid4)
    user_id: str
