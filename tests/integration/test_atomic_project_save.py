from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest

from pharmvalidate.projects import store as store_module
from pharmvalidate.projects.schema import ProjectManifest, ProjectMetadata
from pharmvalidate.projects.store import ProjectPersistenceError, ProjectStore


def _manifest(description: str) -> ProjectManifest:
    return ProjectManifest(
        metadata=ProjectMetadata(
            project_id=UUID("00000000-0000-4000-8000-000000000017"),
            name="Atomic project",
            description=description,
        ),
        settings={},
        run_ids=(),
        artifacts=(),
        warnings=(),
        provenance_references=(),
    )


def test_atomic_save_failure_before_replace_preserves_original_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "project"
    store = ProjectStore.create(root, _manifest("original"))
    original_bytes = store.manifest_path.read_bytes()

    def _fail_before_replace(source: str | bytes | Path, destination: str | bytes | Path) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(store_module.os, "replace", _fail_before_replace)
    with pytest.raises(ProjectPersistenceError, match="(?i)atomic project save failed"):
        store.save(_manifest("updated"))

    assert store.manifest_path.read_bytes() == original_bytes
    assert ProjectStore.open(root).manifest.metadata.description == "original"
    assert list(root.glob(".project_*.json")) == []


def test_save_validates_serialized_manifest_before_atomic_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "project"
    store = ProjectStore.create(root, _manifest("original"))
    original_bytes = store.manifest_path.read_bytes()
    replace_called = False

    def _track_replace(source: str | bytes | Path, destination: str | bytes | Path) -> None:
        nonlocal replace_called
        replace_called = True

    monkeypatch.setattr(store_module.os, "replace", _track_replace)
    invalid = ProjectManifest.model_construct(
        schema_version=1,
        application_version="0.1.0",
        metadata=ProjectMetadata(project_id=UUID(int=17), name="Invalid"),
        settings={"coordinate_blob": [[0, 0, 0]]},
        run_ids=(),
        artifacts=(),
        warnings=(),
        provenance_references=(),
    )

    with pytest.raises(ProjectPersistenceError, match="(?i)serialized manifest failed validation"):
        store.save(invalid)

    assert replace_called is False
    assert store.manifest_path.read_bytes() == original_bytes


def test_successful_save_is_valid_json_and_updates_store_state(tmp_path: Path) -> None:
    root = tmp_path / "project"
    store = ProjectStore.create(root, _manifest("original"))

    saved = store.save(_manifest("updated"))
    decoded = json.loads(store.manifest_path.read_text(encoding="utf-8"))

    assert saved.metadata.description == "updated"
    assert store.manifest.metadata.description == "updated"
    assert decoded["metadata"]["description"] == "updated"
    assert ProjectStore.open(root).manifest == saved


def test_create_never_overwrites_manifest_won_by_concurrent_creator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    manifest_path = root / "project.json"
    concurrent_bytes = b'{"owner":"concurrent creator"}\n'
    original_open = store_module.os.open

    def _race_open(path, flags: int, mode: int = 0o777) -> int:
        if Path(path) == manifest_path and flags & store_module.os.O_EXCL:
            manifest_path.write_bytes(concurrent_bytes)
        return original_open(path, flags, mode)

    monkeypatch.setattr(store_module.os, "open", _race_open)

    with pytest.raises(ProjectPersistenceError, match="already exists"):
        ProjectStore.create(root, _manifest("losing creator"))
    assert manifest_path.read_bytes() == concurrent_bytes
    assert list(root.glob(".project_*.json")) == []
