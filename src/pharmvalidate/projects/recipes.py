from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pydantic import Field, field_serializer, field_validator

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.version import __version__

RECIPE_SCHEMA_VERSION = 1
_MODULE_ID = re.compile(r"^[a-z][a-z0-9_.-]*$")
_UUID = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


class AnalysisRecipe(FrozenDomainModel):
    schema_version: int = RECIPE_SCHEMA_VERSION
    application_version: str = __version__
    name: str
    module_ids: tuple[str, ...]
    input_artifact_ids: tuple[str, ...] = ()
    config: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("schema_version", mode="before")
    @classmethod
    def _validate_schema_version(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError(f"schema_version must be {RECIPE_SCHEMA_VERSION}.")
        return value

    @field_validator("schema_version")
    @classmethod
    def _require_schema_version(cls, value: int) -> int:
        if value != RECIPE_SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {RECIPE_SCHEMA_VERSION}.")
        return value

    @field_validator("application_version", "name")
    @classmethod
    def _validate_text(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized

    @field_validator("module_ids")
    @classmethod
    def _validate_module_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value:
            raise ValueError("module_ids must not be empty.")
        normalized = tuple(item.strip() for item in value)
        if any(not item for item in normalized):
            raise ValueError("module_ids must not contain empty values.")
        if len(set(normalized)) != len(normalized):
            raise ValueError("module_ids must be unique.")
        if any(_MODULE_ID.fullmatch(item) is None for item in normalized):
            raise ValueError("module_ids must use stable lowercase dotted identifiers.")
        return normalized

    @field_validator("input_artifact_ids")
    @classmethod
    def _validate_artifact_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(item.strip() for item in value)
        if any(not item for item in normalized):
            raise ValueError("input_artifact_ids must not contain empty values.")
        if len(set(normalized)) != len(normalized):
            raise ValueError("input_artifact_ids must be unique.")
        return normalized

    @field_validator("config", mode="before")
    @classmethod
    def _freeze_config(cls, value: object) -> Mapping[str, object]:
        _reject_recipe_value(value, location="config")
        return freeze_json_mapping(value, field_name="config")

    @field_validator("config", mode="after")
    @classmethod
    def _refreeze_config(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        _reject_recipe_value(value, location="config")
        return freeze_json_mapping(value, field_name="config")

    @field_serializer("config")
    def _serialize_config(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    def to_json(self) -> str:
        return _serialize_payload(self.model_dump(mode="json"))

    @classmethod
    def from_json(cls, text: str) -> AnalysisRecipe:
        return cls.model_validate(_strict_json_object(text))

    def to_yaml(self) -> str:
        return self.to_json()

    @classmethod
    def from_yaml(cls, text: str) -> AnalysisRecipe:
        return cls.from_json(text)


def save_recipe(path: Path, recipe: AnalysisRecipe) -> Path:
    destination = Path(path).resolve()
    if destination.suffix.lower() == ".json":
        payload = recipe.to_json()
    elif destination.suffix.lower() in {".yaml", ".yml"}:
        payload = recipe.to_yaml()
    else:
        raise ValueError("Recipe files must use .json, .yaml, or .yml extensions.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(f"{payload}\n", encoding="utf-8")
    return destination


def load_recipe(path: Path) -> AnalysisRecipe:
    source = Path(path).resolve()
    payload = source.read_text(encoding="utf-8", errors="strict")
    if source.suffix.lower() == ".json":
        return AnalysisRecipe.from_json(payload)
    if source.suffix.lower() in {".yaml", ".yml"}:
        return AnalysisRecipe.from_yaml(payload)
    raise ValueError("Recipe files must use .json, .yaml, or .yml extensions.")


def _reject_recipe_value(value: object, *, location: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{location} keys must be strings.")
            _reject_recipe_value(item, location=f"{location}.{key}")
        return
    if isinstance(value, tuple | list):
        for index, item in enumerate(value):
            _reject_recipe_value(item, location=f"{location}[{index}]")
        return
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return
        if normalized.startswith("/") or normalized.startswith("\\\\") or _WINDOWS_DRIVE.match(
            normalized
        ):
            raise ValueError(f"{location} must not contain absolute path values.")
        if _UUID.fullmatch(normalized):
            raise ValueError(f"{location} must not contain project-specific UUID values.")


def _serialize_payload(payload: object) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    )


def _strict_json_object(text: str) -> dict[str, object]:
    def _reject_constant(value: str) -> object:
        raise ValueError(f"non-standard JSON constant '{value}' is forbidden")

    def _reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key '{key}'")
            result[key] = value
        return result

    decoded = json.loads(
        text,
        parse_constant=_reject_constant,
        object_pairs_hook=_reject_duplicates,
    )
    if not isinstance(decoded, Mapping):
        raise TypeError("recipe payload must be a JSON object")
    return cast(dict[str, object], decoded)


__all__ = [
    "AnalysisRecipe",
    "RECIPE_SCHEMA_VERSION",
    "load_recipe",
    "save_recipe",
]
