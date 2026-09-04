from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from types import MappingProxyType
from typing import cast

from pharmvalidate.version import __version__

type Migration = Callable[[dict[str, object]], dict[str, object]]


def _migrate_v0_to_v1(source: dict[str, object]) -> dict[str, object]:
    project = _mapping(source.get("project"), field_name="project")
    artifact_paths = _mapping_list(source.get("artifact_paths", []), field_name="artifact_paths")
    artifacts = [
        {
            "artifact_id": artifact.get("id"),
            "kind": artifact.get("kind"),
            "locator": artifact.get("path"),
            "run_id": artifact.get("run_id"),
        }
        for artifact in artifact_paths
    ]
    return {
        "schema_version": 1,
        "application_version": source.get("app_version", __version__),
        "metadata": {
            "project_id": project.get("id"),
            "name": project.get("name"),
            "description": project.get("description"),
            "inventor": project.get("inventor"),
            "affiliation": project.get("affiliation"),
        },
        "settings": deepcopy(source.get("settings", {})),
        "run_ids": deepcopy(source.get("runs", [])),
        "artifacts": artifacts,
        "warnings": deepcopy(source.get("warnings", [])),
        "provenance_references": deepcopy(source.get("provenance", [])),
    }


def _mapping(value: object, *, field_name: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Legacy {field_name} must be a JSON object.")
    return cast(Mapping[str, object], value)


def _mapping_list(value: object, *, field_name: str) -> tuple[Mapping[str, object], ...]:
    if not isinstance(value, list):
        raise ValueError(f"Legacy {field_name} must be a JSON array.")
    return tuple(_mapping(item, field_name=field_name) for item in value)


MIGRATION_REGISTRY: Mapping[tuple[int, int], Migration] = MappingProxyType(
    {(0, 1): _migrate_v0_to_v1}
)


def migrate_project(
    data: Mapping[str, object],
    *,
    from_version: int,
    to_version: int,
) -> dict[str, object]:
    if isinstance(from_version, bool) or isinstance(to_version, bool):
        raise ValueError("Project schema versions must be integers.")
    if from_version < 0 or to_version < from_version:
        raise ValueError("Project schema migration versions are invalid.")
    observed = data.get("schema_version")
    if observed != from_version:
        raise ValueError(
            f"Source schema_version {observed!r} does not match from_version {from_version}."
        )

    migrated = cast(dict[str, object], deepcopy(dict(data)))
    current = from_version
    while current < to_version:
        migration = MIGRATION_REGISTRY.get((current, current + 1))
        if migration is None:
            raise ValueError(f"No migration path from schema v{current} to v{to_version}.")
        migrated = migration(migrated)
        current += 1
        if migrated.get("schema_version") != current:
            raise ValueError(f"Migration to schema v{current} returned an invalid version marker.")
    return migrated


__all__ = ["MIGRATION_REGISTRY", "Migration", "migrate_project"]
