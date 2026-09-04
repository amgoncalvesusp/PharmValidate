from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from pharmvalidate.projects.audit_log import AuditLog, AuditLogError
from pharmvalidate.projects.migrations import migrate_project
from pharmvalidate.projects.schema import (
    ArtifactReference,
    ProjectManifest,
    ProjectMetadata,
    ProvenanceReference,
    WarningReference,
)
from pharmvalidate.projects.store import ProjectPersistenceError, ProjectStore

PROJECT_ID = UUID("00000000-0000-4000-8000-000000000017")


def _manifest(*, description: str = "Portable validation project") -> ProjectManifest:
    return ProjectManifest(
        metadata=ProjectMetadata(
            project_id=PROJECT_ID,
            name="PharmValidate example",
            description=description,
            inventor="Adriano Marques Gonçalves",
            affiliation="UNIARA",
        ),
        settings={"scoring": {"direction": "higher_is_better"}, "seed": 17},
        run_ids=("run-001",),
        artifacts=(
            ArtifactReference(
                artifact_id="ranked-table",
                kind="ranked_results",
                locator="artifacts/results.csv",
                run_id="run-001",
            ),
        ),
        warnings=(
            WarningReference(
                warning_id="warning-001",
                code="LOW_ACTIVE_COUNT",
                message="Only a small active set is available.",
                run_id="run-001",
            ),
        ),
        provenance_references=(
            ProvenanceReference(
                provenance_id="provenance-001",
                locator="provenance/run-001.json",
                run_id="run-001",
            ),
        ),
    )


def test_project_roundtrip_relocates_and_resolves_relative_artifacts(tmp_path: Path) -> None:
    original_root = tmp_path / "original" / "project"
    (original_root / "artifacts").mkdir(parents=True)
    (original_root / "provenance").mkdir()
    (original_root / "artifacts" / "results.csv").write_text("id,score\nM1,1.0\n")
    (original_root / "provenance" / "run-001.json").write_text("{}", encoding="utf-8")

    created = ProjectStore.create(original_root, _manifest())
    assert created.manifest_path == original_root / "project.json"

    destination_parent = tmp_path / "relocated"
    destination_parent.mkdir()
    relocated_root = Path(shutil.move(str(original_root), str(destination_parent)))
    reopened = ProjectStore.open(relocated_root)

    assert reopened.manifest == _manifest()
    assert (
        reopened.resolve_artifact("ranked-table")
        == (relocated_root / "artifacts" / "results.csv").resolve()
    )
    assert (
        reopened.resolve_provenance("provenance-001")
        == (relocated_root / "provenance" / "run-001.json").resolve()
    )


def test_manifest_is_metadata_only_strict_and_deeply_immutable(tmp_path: Path) -> None:
    manifest = _manifest()
    store = ProjectStore.create(tmp_path / "project", manifest)
    payload = json.loads(store.manifest_path.read_text(encoding="utf-8"))

    assert set(payload) == {
        "application_version",
        "artifacts",
        "metadata",
        "provenance_references",
        "run_ids",
        "schema_version",
        "settings",
        "warnings",
    }
    assert "coordinates" not in store.manifest_path.read_text(encoding="utf-8").lower()
    with pytest.raises(TypeError):
        manifest.settings["new"] = "value"  # type: ignore[index]
    scoring = manifest.settings["scoring"]
    assert isinstance(scoring, dict) is False
    with pytest.raises(TypeError):
        scoring["direction"] = "lower_is_better"  # type: ignore[index]

    with pytest.raises(ValidationError, match="extra_forbidden"):
        ProjectManifest.model_validate({**payload, "molecular_coordinates": [[0, 0, 0]]})
    with pytest.raises(ValidationError, match="coordinate"):
        ProjectManifest.model_validate(
            {**payload, "settings": {"coordinate_blob": [[0.0, 1.0, 2.0]]}}
        )


@pytest.mark.parametrize(
    "locator",
    [
        "",
        ".",
        "../escape.csv",
        "artifacts/../../escape.csv",
        "/absolute/results.csv",
        "C:/absolute/results.csv",
        "C:\\absolute\\results.csv",
        "\\\\server\\share\\results.csv",
        "artifacts\\results.csv",
        "artifacts//results.csv",
        "artifacts/./results.csv",
        "artifacts/results.csv\x00ignored",
    ],
)
def test_artifact_locator_rejects_nonportable_or_escaping_paths(locator: str) -> None:
    with pytest.raises(ValidationError, match="locator"):
        ArtifactReference(
            artifact_id="unsafe",
            kind="result",
            locator=locator,
            run_id="run-001",
        )


def test_project_store_rejects_symlink_escape(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = project_root / "artifacts"
    if os.name == "nt":
        completed = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 0, completed.stderr
    else:
        link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ProjectPersistenceError, match="escapes project root"):
        ProjectStore.create(project_root, _manifest())


def test_v0_migration_is_pure_and_produces_valid_v1_manifest() -> None:
    legacy = {
        "schema_version": 0,
        "app_version": "0.0.9",
        "project": {
            "id": str(PROJECT_ID),
            "name": "Legacy project",
            "description": "Synthetic migration fixture",
            "inventor": "Adriano Marques Gonçalves",
            "affiliation": "UNIARA",
        },
        "settings": {"seed": 3},
        "runs": ["legacy-run"],
        "artifact_paths": [
            {
                "id": "legacy-results",
                "kind": "ranked_results",
                "path": "artifacts/legacy.csv",
                "run_id": "legacy-run",
            }
        ],
        "warnings": [],
        "provenance": [],
    }
    before = json.loads(json.dumps(legacy))

    migrated = migrate_project(legacy, from_version=0, to_version=1)
    manifest = ProjectManifest.model_validate(migrated)

    assert legacy == before
    assert migrated is not legacy
    assert manifest.schema_version == 1
    assert manifest.application_version == "0.0.9"
    assert manifest.artifacts[0].locator == "artifacts/legacy.csv"
    with pytest.raises(ValueError, match="No migration path"):
        migrate_project(legacy, from_version=0, to_version=2)


def test_open_migrates_v0_and_strictly_rejects_duplicate_or_nonfinite_json(
    tmp_path: Path,
) -> None:
    root = tmp_path / "legacy"
    root.mkdir()
    manifest_path = root / "project.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": 0,
                "app_version": "0.0.9",
                "project": {"id": str(PROJECT_ID), "name": "Legacy"},
                "settings": {},
                "runs": [],
                "artifact_paths": [],
                "warnings": [],
                "provenance": [],
            }
        ),
        encoding="utf-8",
    )
    assert ProjectStore.open(root).manifest.schema_version == 1

    manifest_path.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
    with pytest.raises(ProjectPersistenceError, match="duplicate JSON key"):
        ProjectStore.open(root)

    manifest_path.write_text('{"schema_version": 1, "settings": {"x": NaN}}', encoding="utf-8")
    with pytest.raises(ProjectPersistenceError, match="non-standard JSON constant"):
        ProjectStore.open(root)


def test_audit_log_appends_utc_entries_and_warning_reviews_preserve_history(
    tmp_path: Path,
) -> None:
    audit = AuditLog(tmp_path / "project")
    first = audit.append(
        action_code="warning.created",
        run_id="run-001",
        summary="Low active-count warning recorded.",
        related_artifact="artifacts/results.csv",
        warning_id="warning-001",
    )
    reviewed = audit.mark_warning_reviewed(
        warning_id="warning-001",
        run_id="run-001",
        summary="Warning reviewed by the inventor.",
    )

    entries = audit.read_entries()
    assert entries == (first, reviewed)
    assert entries[0].action_code == "warning.created"
    assert entries[1].action_code == "warning.reviewed"
    offsets = tuple(entry.timestamp.utcoffset() for entry in entries)
    assert all(offset is not None and offset.total_seconds() == 0 for offset in offsets)
    assert all(entry.warning_id == "warning-001" for entry in entries)
    assert len(audit.path.read_text(encoding="utf-8").splitlines()) == 2


def test_audit_log_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "project")
    audit.path.parent.mkdir(parents=True)
    audit.path.write_text(
        '{"timestamp":"2026-09-04T00:00:00Z","action_code":"warning.created",'
        '"action_code":"warning.reviewed","run_id":"run-001","summary":"x"}\n',
        encoding="utf-8",
    )

    with pytest.raises(AuditLogError, match="duplicate JSON key 'action_code'"):
        audit.read_entries()


def test_audit_log_rejects_symbolic_link_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audit = AuditLog(tmp_path / "project")
    audit.path.parent.mkdir(parents=True)
    audit.path.write_text("", encoding="utf-8")
    path_type = type(audit.path)
    original_is_symlink = path_type.is_symlink

    def _is_symlink(self: Path) -> bool:
        if self == audit.path:
            return True
        return original_is_symlink(self)

    monkeypatch.setattr(path_type, "is_symlink", _is_symlink)

    with pytest.raises(AuditLogError, match="must not be a symbolic link"):
        audit.append(
            action_code="warning.created",
            run_id="run-001",
            summary="blocked symbolic-link write",
        )
    with pytest.raises(AuditLogError, match="must not be a symbolic link"):
        audit.read_entries()
