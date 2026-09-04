from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from pydantic import ValidationError

from .migrations import migrate_project
from .schema import PROJECT_SCHEMA_VERSION, ProjectManifest

PROJECT_MANIFEST_FILENAME = "project.json"


class ProjectPersistenceError(RuntimeError):
    pass


class ProjectStore:
    def __init__(self, root: Path, manifest: ProjectManifest) -> None:
        self.root = root.resolve()
        self.manifest = manifest

    @property
    def manifest_path(self) -> Path:
        return self.root / PROJECT_MANIFEST_FILENAME

    @classmethod
    def create(cls, root: Path, manifest: ProjectManifest) -> ProjectStore:
        project_root = Path(root).resolve()
        project_root.mkdir(parents=True, exist_ok=True)
        store = cls(project_root, _validated_manifest(manifest))
        if store.manifest_path.exists():
            raise ProjectPersistenceError(f"Project already exists at '{store.manifest_path}'.")
        store.save(store.manifest)
        return store

    @classmethod
    def open(cls, root: Path) -> ProjectStore:
        project_root = Path(root).resolve()
        manifest_path = project_root / PROJECT_MANIFEST_FILENAME
        if manifest_path.is_symlink():
            raise ProjectPersistenceError("Project manifest must not be a symbolic link.")
        payload = _read_json_object(manifest_path)
        source_version = payload.get("schema_version")
        if isinstance(source_version, bool) or not isinstance(source_version, int):
            raise ProjectPersistenceError("Project schema_version must be an integer.")
        try:
            migrated = migrate_project(
                payload,
                from_version=source_version,
                to_version=PROJECT_SCHEMA_VERSION,
            )
            manifest = ProjectManifest.model_validate(migrated)
        except (ValueError, ValidationError) as exc:
            raise ProjectPersistenceError(f"Project manifest is invalid: {exc}") from exc
        store = cls(project_root, manifest)
        store._validate_all_locations()
        return store

    def save(self, manifest: ProjectManifest) -> ProjectManifest:
        try:
            validated = _validated_manifest(manifest)
            serialized = _serialize_manifest(validated)
            _validate_serialized_manifest(serialized)
            self._validate_locations(validated)
        except (ValueError, ValidationError, TypeError) as exc:
            raise ProjectPersistenceError(f"Serialized manifest failed validation: {exc}") from exc

        _atomic_write(self.manifest_path, serialized)
        self.manifest = validated
        return validated

    def resolve_artifact(self, artifact_id: str) -> Path:
        reference = next(
            (item for item in self.manifest.artifacts if item.artifact_id == artifact_id),
            None,
        )
        if reference is None:
            raise KeyError(f"Unknown artifact_id '{artifact_id}'.")
        return self._resolve_locator(reference.locator)

    def resolve_provenance(self, provenance_id: str) -> Path:
        reference = next(
            (
                item
                for item in self.manifest.provenance_references
                if item.provenance_id == provenance_id
            ),
            None,
        )
        if reference is None:
            raise KeyError(f"Unknown provenance_id '{provenance_id}'.")
        return self._resolve_locator(reference.locator)

    def _validate_all_locations(self) -> None:
        self._validate_locations(self.manifest)

    def _validate_locations(self, manifest: ProjectManifest) -> None:
        for reference in manifest.artifacts:
            self._resolve_locator(reference.locator)
        for reference in manifest.provenance_references:
            self._resolve_locator(reference.locator)

    def _resolve_locator(self, locator: str) -> Path:
        resolved_root = self.root.resolve()
        candidate = (resolved_root / Path(*locator.split("/"))).resolve(strict=False)
        try:
            candidate.relative_to(resolved_root)
        except ValueError as exc:
            raise ProjectPersistenceError(
                f"Artifact locator '{locator}' escapes project root through a symbolic link."
            ) from exc
        return candidate


def _validated_manifest(manifest: ProjectManifest) -> ProjectManifest:
    return ProjectManifest.model_validate(manifest.model_dump(mode="json"))


def _serialize_manifest(manifest: ProjectManifest) -> bytes:
    payload = manifest.model_dump(mode="json")
    text = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    )
    return f"{text}\n".encode()


def _validate_serialized_manifest(payload: bytes) -> ProjectManifest:
    try:
        decoded = payload.decode("utf-8", errors="strict")
        data = _strict_json_loads(decoded)
        return ProjectManifest.model_validate(data)
    except (UnicodeDecodeError, ValueError, ValidationError, TypeError) as exc:
        raise ValueError(f"serialized manifest failed validation: {exc}") from exc


def _atomic_write(destination: Path, payload: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w+b",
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
    except OSError as exc:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise ProjectPersistenceError(
            f"Atomic project save failed for '{destination}': {exc}"
        ) from exc
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


def _fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _read_json_object(path: Path) -> dict[str, object]:
    try:
        text = path.read_text(encoding="utf-8", errors="strict")
        return _strict_json_loads(text)
    except OSError as exc:
        raise ProjectPersistenceError(f"Failed to read project manifest '{path}': {exc}") from exc
    except (UnicodeDecodeError, ValueError, TypeError) as exc:
        raise ProjectPersistenceError(f"Project manifest JSON is invalid: {exc}") from exc


def _strict_json_loads(text: str) -> dict[str, object]:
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
        raise TypeError("project manifest must be a JSON object")
    return cast(dict[str, object], decoded)


__all__ = [
    "PROJECT_MANIFEST_FILENAME",
    "ProjectPersistenceError",
    "ProjectStore",
]
