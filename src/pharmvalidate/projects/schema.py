from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from copy import deepcopy
from pathlib import PurePosixPath
from typing import Any, Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, field_serializer, field_validator, model_validator

from pharmvalidate.domain.ids import (
    FrozenDomainModel,
    freeze_json_mapping,
    thaw_json_value,
)
from pharmvalidate.version import __version__

PROJECT_SCHEMA_VERSION = 1

_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")
_DIRECT_PAYLOAD_KEYS = frozenset(
    {
        "atom_coordinates",
        "atom_positions",
        "atomic_coordinates",
        "atomic_positions",
        "conformer_coordinates",
        "conformer_coords",
        "conformer_geometry",
        "coordinate_blob",
        "coordinates",
        "coords",
        "geometry",
        "molecular_coordinates",
        "molecular_geometry",
        "mol_block",
        "molblock",
        "pdb_block",
        "structure_blob",
        "structure_payload",
        "xyz",
    }
)
_COORDINATE_TOKENS = frozenset(
    {"coordinate", "coordinates", "coord", "coords", "geometry", "position", "positions", "xyz"}
)
_MOLECULAR_TOKENS = frozenset({"atom", "atomic", "conformer", "molecule", "molecular", "structure"})
_PAYLOAD_TOKENS = frozenset({"array", "blob", "block", "data", "payload", "values"})
_INVALID_WINDOWS_CHARACTERS = frozenset('<>:"|?*')
_WINDOWS_DEVICE_STEMS = frozenset({"AUX", "CON", "NUL", "PRN"})
_WINDOWS_NUMBERED_DEVICE = re.compile(r"^(?:COM|LPT)[1-9]$")


def validate_relative_locator(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("locator must be a non-empty relative POSIX path.")
    if "\x00" in value:
        raise ValueError("locator must not contain NUL characters.")
    if "\\" in value or value.startswith("/") or _WINDOWS_DRIVE.match(value):
        raise ValueError("locator must be a portable relative POSIX path.")

    path = PurePosixPath(value)
    parts = value.split("/")
    if value in {".", ".."} or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("locator must not contain empty, current, or parent path segments.")
    if path.is_absolute():
        raise ValueError("locator must be relative to the project root.")
    for part in parts:
        _validate_locator_segment(part)
    return path.as_posix()


def _validate_locator_segment(segment: str) -> None:
    if any(character in _INVALID_WINDOWS_CHARACTERS for character in segment):
        raise ValueError("locator contains a character forbidden in portable file names.")
    if any(unicodedata.category(character) == "Cc" for character in segment):
        raise ValueError("locator contains a control character.")
    if segment.endswith((".", " ")):
        raise ValueError("locator segments must not end with a dot or space.")
    device_stem = segment.split(".", 1)[0].rstrip(" ").upper()
    if device_stem in _WINDOWS_DEVICE_STEMS or _WINDOWS_NUMBERED_DEVICE.fullmatch(device_stem):
        raise ValueError("locator contains a reserved Windows device component.")


def _nonempty_text(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty.")
    return normalized


def _reject_coordinate_payloads(value: object, *, location: str = "settings") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{location} keys must be strings.")
            if _is_coordinate_payload_key(key):
                raise ValueError(
                    f"{location} must not embed molecular coordinate or structure payloads; "
                    "use an artifact locator instead."
                )
            _reject_coordinate_payloads(item, location=f"{location}.{key}")
    elif isinstance(value, tuple | list):
        for index, item in enumerate(value):
            _reject_coordinate_payloads(item, location=f"{location}[{index}]")


def _is_coordinate_payload_key(key: str) -> bool:
    tokens = tuple(re.findall(r"[a-z0-9]+", key.casefold()))
    normalized = "_".join(tokens)
    if normalized in _DIRECT_PAYLOAD_KEYS:
        return True
    token_set = set(tokens)
    coordinate_tokens = token_set & _COORDINATE_TOKENS
    if coordinate_tokens and (
        len(tokens) == 1 or token_set & _MOLECULAR_TOKENS or token_set & _PAYLOAD_TOKENS
    ):
        return True
    return "structure" in token_set and bool(token_set & _PAYLOAD_TOKENS)


class ProjectMetadata(FrozenDomainModel):
    project_id: UUID = Field(default_factory=uuid4)
    name: str
    description: str | None = None
    inventor: str | None = None
    affiliation: str | None = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _nonempty_text(value, field_name="name")

    @field_validator("description", "inventor", "affiliation")
    @classmethod
    def _normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _nonempty_text(value, field_name="metadata text")


class ArtifactReference(FrozenDomainModel):
    artifact_id: str
    kind: str
    locator: str
    run_id: str

    @field_validator("artifact_id", "kind", "run_id")
    @classmethod
    def _validate_text(cls, value: str, info) -> str:
        return _nonempty_text(value, field_name=info.field_name or "value")

    @field_validator("locator")
    @classmethod
    def _validate_locator(cls, value: str) -> str:
        return validate_relative_locator(value)


class WarningReference(FrozenDomainModel):
    warning_id: str
    code: str
    message: str
    run_id: str
    subject_id: str | None = None

    @field_validator("warning_id", "code", "message", "run_id")
    @classmethod
    def _validate_text(cls, value: str, info) -> str:
        return _nonempty_text(value, field_name=info.field_name or "value")

    @field_validator("subject_id")
    @classmethod
    def _validate_subject(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _nonempty_text(value, field_name="subject_id")


class ProvenanceReference(FrozenDomainModel):
    provenance_id: str
    locator: str
    run_id: str

    @field_validator("provenance_id", "run_id")
    @classmethod
    def _validate_text(cls, value: str, info) -> str:
        return _nonempty_text(value, field_name=info.field_name or "value")

    @field_validator("locator")
    @classmethod
    def _validate_locator(cls, value: str) -> str:
        return validate_relative_locator(value)


class ProjectManifest(FrozenDomainModel):
    schema_version: Literal[1] = PROJECT_SCHEMA_VERSION
    application_version: str = __version__
    metadata: ProjectMetadata
    settings: Mapping[str, object] = Field(default_factory=dict)
    run_ids: tuple[str, ...] = ()
    artifacts: tuple[ArtifactReference, ...] = ()
    warnings: tuple[WarningReference, ...] = ()
    provenance_references: tuple[ProvenanceReference, ...] = ()

    @field_validator("application_version")
    @classmethod
    def _validate_application_version(cls, value: str) -> str:
        return _nonempty_text(value, field_name="application_version")

    @field_validator("settings", mode="before")
    @classmethod
    def _freeze_settings(cls, value: object) -> Mapping[str, object]:
        _reject_coordinate_payloads(value)
        return freeze_json_mapping(value, field_name="settings")

    @field_validator("settings", mode="after")
    @classmethod
    def _refreeze_settings(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        _reject_coordinate_payloads(value)
        return freeze_json_mapping(value, field_name="settings")

    @field_validator("run_ids")
    @classmethod
    def _validate_run_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized = tuple(_nonempty_text(item, field_name="run_id") for item in value)
        if len(set(normalized)) != len(normalized):
            raise ValueError("run_ids must be unique.")
        return normalized

    @model_validator(mode="after")
    def _validate_references(self) -> ProjectManifest:
        _require_unique((item.artifact_id for item in self.artifacts), field_name="artifact_id")
        _require_unique((item.warning_id for item in self.warnings), field_name="warning_id")
        _require_unique(
            (item.provenance_id for item in self.provenance_references),
            field_name="provenance_id",
        )
        known_runs = set(self.run_ids)
        referenced_runs = {
            *(item.run_id for item in self.artifacts),
            *(item.run_id for item in self.warnings),
            *(item.run_id for item in self.provenance_references),
        }
        missing_runs = referenced_runs - known_runs
        if missing_runs:
            missing = ", ".join(sorted(missing_runs))
            raise ValueError(f"Referenced run IDs are not declared in run_ids: {missing}.")
        return self

    @field_serializer("settings")
    def _serialize_settings(self, value: Mapping[str, object]) -> object:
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


def _require_unique(values, *, field_name: str) -> None:
    materialized = tuple(values)
    if len(set(materialized)) != len(materialized):
        raise ValueError(f"{field_name} values must be unique.")


__all__ = [
    "PROJECT_SCHEMA_VERSION",
    "ArtifactReference",
    "ProjectManifest",
    "ProjectMetadata",
    "ProvenanceReference",
    "WarningReference",
    "validate_relative_locator",
]
