from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Hashable, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any, Self, cast
from uuid import UUID

import yaml
from pydantic import Field, field_serializer, field_validator
from yaml.events import (
    AliasEvent,
    CollectionEndEvent,
    CollectionStartEvent,
    ScalarEvent,
)
from yaml.nodes import MappingNode

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.version import __version__

RECIPE_SCHEMA_VERSION = 1
_MAX_RECIPE_BYTES = 1024 * 1024
_MAX_YAML_DEPTH = 64
_MAX_YAML_NODES = 10_000
_MODULE_ID = re.compile(r"^[a-z][a-z0-9_.-]*$")
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
_IDENTITY_ROOTS = ("artifact", "project", "provenance", "run", "warning")
_IDENTITY_EXACT = frozenset({"id", "ids", "uuid", "uuids"})
_IDENTITY_SUFFIXES = tuple(
    f"{root}{suffix}" for root in _IDENTITY_ROOTS for suffix in ("id", "ids", "uuid", "uuids")
)


class _RecipeSafeLoader(yaml.SafeLoader):
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        if not isinstance(node, MappingNode):
            raise ValueError("YAML mapping node is invalid.")
        result: dict[Hashable, Any] = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ValueError("YAML merge keys are forbidden.")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ValueError("YAML mapping keys must be strings.")
            if key in result:
                raise ValueError(f"duplicate YAML key '{key}'")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


class _RecipeSafeDumper(yaml.SafeDumper):
    def ignore_aliases(self, data: object) -> bool:
        return True


class AnalysisRecipe(FrozenDomainModel):
    schema_version: int = RECIPE_SCHEMA_VERSION
    application_version: str = __version__
    name: str
    module_ids: tuple[str, ...]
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
        if any(_MODULE_ID.fullmatch(item) is None for item in normalized):
            raise ValueError("module_ids must use stable lowercase dotted identifiers.")
        if len(set(normalized)) != len(normalized):
            raise ValueError("module_ids must be unique while retaining their declared order.")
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

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        payload = self.model_dump(mode="python", round_trip=True)
        if update:
            payload = {**payload, **dict(update)}
        if deep:
            payload = deepcopy(payload)
        return type(self).model_validate(payload)

    def copy(
        self,
        *,
        include: Any = None,
        exclude: Any = None,
        update: dict[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        if include is not None or exclude is not None:
            raise ValueError("AnalysisRecipe.copy does not support include/exclude projections.")
        return self.model_copy(update=update, deep=deep)

    def to_json(self) -> str:
        return _serialize_json(self.model_dump(mode="json"))

    @classmethod
    def from_json(cls, text: str) -> AnalysisRecipe:
        _check_text_size(text)
        return cls.model_validate(_strict_json_object(text))

    def to_yaml(self) -> str:
        return yaml.dump(
            self.model_dump(mode="json"),
            Dumper=_RecipeSafeDumper,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=True,
            width=1000,
        ).rstrip("\n")

    @classmethod
    def from_yaml(cls, text: str) -> AnalysisRecipe:
        return cls.model_validate(_strict_yaml_object(text))


def save_recipe(path: Path, recipe: AnalysisRecipe) -> Path:
    destination = Path(path).resolve()
    suffix = destination.suffix.lower()
    if suffix == ".json":
        payload = recipe.to_json()
    elif suffix in {".yaml", ".yml"}:
        payload = recipe.to_yaml()
    else:
        raise ValueError("Recipe files must use .json, .yaml, or .yml extensions.")
    _atomic_write(destination, payload.rstrip("\n").encode("utf-8") + b"\n")
    return destination


def load_recipe(path: Path) -> AnalysisRecipe:
    source = Path(path).resolve()
    try:
        if source.stat().st_size > _MAX_RECIPE_BYTES:
            raise ValueError("Recipe exceeds configured byte limit.")
        payload = source.read_text(encoding="utf-8", errors="strict")
    except OSError:
        raise
    suffix = source.suffix.lower()
    if suffix == ".json":
        return AnalysisRecipe.from_json(payload)
    if suffix in {".yaml", ".yml"}:
        return AnalysisRecipe.from_yaml(payload)
    raise ValueError("Recipe files must use .json, .yaml, or .yml extensions.")


def _reject_recipe_value(value: object, *, location: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{location} keys must be strings.")
            normalized_key = _normalize_key(key)
            if normalized_key in _IDENTITY_EXACT or normalized_key.endswith(_IDENTITY_SUFFIXES):
                raise ValueError(f"{location}.{key} is a project-specific identity key.")
            _reject_recipe_value(item, location=f"{location}.{key}")
        return
    if isinstance(value, tuple | list):
        for index, item in enumerate(value):
            _reject_recipe_value(item, location=f"{location}[{index}]")
        return
    if isinstance(value, str):
        _reject_recipe_string(value, location=location)


def _normalize_key(value: str) -> str:
    return "".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _reject_recipe_string(value: str, *, location: str) -> None:
    normalized = value.strip()
    if not normalized:
        return
    if normalized.casefold().startswith("file:"):
        raise ValueError(f"{location} must not contain a file URI.")
    if normalized.startswith(("/", "\\")) or _WINDOWS_DRIVE.match(normalized):
        raise ValueError(f"{location} must not contain absolute path values.")
    if _is_canonical_uuid(normalized):
        raise ValueError(f"{location} must not contain project-specific UUID values.")


def _is_canonical_uuid(value: str) -> bool:
    try:
        return str(UUID(value)) == value.casefold()
    except (ValueError, AttributeError):
        return False


def _serialize_json(payload: object) -> str:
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
        text, parse_constant=_reject_constant, object_pairs_hook=_reject_duplicates
    )
    if not isinstance(decoded, Mapping):
        raise TypeError("recipe payload must be a JSON object")
    return cast(dict[str, object], decoded)


def _strict_yaml_object(text: str) -> dict[str, object]:
    _check_text_size(text)
    _scan_yaml_events(text)
    loader = _RecipeSafeLoader(text)
    try:
        decoded = loader.get_single_data()
    except yaml.YAMLError as exc:
        raise ValueError(f"Recipe YAML is invalid: {exc}") from exc
    finally:
        loader.dispose()
    if not isinstance(decoded, Mapping):
        raise ValueError("Recipe YAML must have a mapping root.")
    return cast(dict[str, object], decoded)


def _check_text_size(text: str) -> None:
    if len(text.encode("utf-8")) > _MAX_RECIPE_BYTES:
        raise ValueError("Recipe exceeds configured byte limit.")


def _scan_yaml_events(text: str) -> None:
    depth = 0
    nodes = 0
    try:
        for event in yaml.parse(text, Loader=_RecipeSafeLoader):
            if isinstance(event, AliasEvent) or (
                isinstance(event, ScalarEvent | CollectionStartEvent) and event.anchor is not None
            ):
                raise ValueError("YAML anchors or aliases are forbidden.")
            if isinstance(event, ScalarEvent | CollectionStartEvent) and event.tag is not None:
                raise ValueError("explicit YAML tags are forbidden.")
            if isinstance(event, CollectionStartEvent):
                depth += 1
                nodes += 1
                if depth > _MAX_YAML_DEPTH:
                    raise ValueError("Recipe YAML exceeds the depth limit.")
            elif isinstance(event, CollectionEndEvent):
                depth -= 1
            elif isinstance(event, ScalarEvent):
                nodes += 1
            if nodes > _MAX_YAML_NODES:
                raise ValueError("Recipe YAML exceeds the node-count limit.")
    except yaml.YAMLError as exc:
        raise ValueError(f"Recipe YAML is invalid: {exc}") from exc


def _atomic_write(destination: Path, payload: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w+b",
            delete=False,
            dir=destination.parent,
            prefix=f".{destination.stem}_",
            suffix=destination.suffix,
        ) as handle:
            temp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, destination)
        _fsync_directory(destination.parent)
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


def _fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


__all__ = [
    "AnalysisRecipe",
    "RECIPE_SCHEMA_VERSION",
    "load_recipe",
    "save_recipe",
]
