from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Literal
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
_COORDINATE_PAYLOAD_KEYS = frozenset(
    {
        "coordinate_blob",
        "coordinates",
        "molecular_coordinates",
        "mol_block",
        "molblock",
        "pdb_block",
        "structure_blob",
    }
)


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
    return path.as_posix()


def _nonempty_text(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty.")
    return normalized


def _reject_coordinate_payloads(value: object, *, location: str = "settings") -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized_key = key.strip().lower().replace("-", "_").replace(" ", "_")
            if normalized_key in _COORDINATE_PAYLOAD_KEYS:
                raise ValueError(
                    f"{location} must not embed molecular coordinate payloads; "
                    "use an artifact locator."
                )
            _reject_coordinate_payloads(item, location=f"{location}.{key}")
    elif isinstance(value, tuple | list):
        for index, item in enumerate(value):
            _reject_coordinate_payloads(item, location=f"{location}[{index}]")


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
