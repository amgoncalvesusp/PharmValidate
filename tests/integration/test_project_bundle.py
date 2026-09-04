from __future__ import annotations

import json
import zipfile
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

import pytest
from pydantic import ValidationError

from pharmvalidate.projects.bundles import (
    BUNDLE_MANIFEST_FILENAME,
    ProjectBundleError,
    ProjectBundleManifest,
    create_project_bundle,
    import_project_bundle,
)
from pharmvalidate.projects.schema import (
    ArtifactReference,
    ProjectManifest,
    ProjectMetadata,
    ProvenanceReference,
)
from pharmvalidate.projects.store import ProjectStore

PROJECT_ID = UUID("00000000-0000-4000-8000-000000000018")


def _manifest() -> ProjectManifest:
    return ProjectManifest(
        metadata=ProjectMetadata(
            project_id=PROJECT_ID,
            name="Portable bundle project",
            description="Bundle fixture",
            inventor="Adriano Marques Gonçalves",
            affiliation="UNIARA",
        ),
        settings={"workflow": {"module_ids": ["datasets.import", "validation.roc"]}},
        run_ids=("run-001",),
        artifacts=(
            ArtifactReference(
                artifact_id="input-dataset",
                kind="dataset_csv",
                locator="artifacts/input.csv",
                run_id="run-001",
            ),
            ArtifactReference(
                artifact_id="roc-results",
                kind="ranked_results",
                locator="artifacts/results.csv",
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


def _write_fixture_files(root: Path) -> None:
    (root / "artifacts").mkdir(parents=True)
    (root / "provenance").mkdir()
    (root / "artifacts" / "input.csv").write_text("id,class\nA1,active\n", encoding="utf-8")
    (root / "artifacts" / "results.csv").write_text("id,score\nA1,0.95\n", encoding="utf-8")
    (root / "provenance" / "run-001.json").write_text(
        json.dumps({"software": "PharmValidate", "run_id": "run-001"}),
        encoding="utf-8",
    )


def test_bundle_roundtrip_preserves_project_manifest_and_portable_inputs(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    _write_fixture_files(project_root)
    store = ProjectStore.create(project_root, _manifest())
    bundle_path = tmp_path / "bundle.pharmvalidate.zip"

    bundle = create_project_bundle(
        store,
        bundle_path,
        portable_input_artifact_ids=("input-dataset",),
    )
    imported = import_project_bundle(bundle_path, tmp_path / "imported")

    assert bundle.path == bundle_path
    assert bundle.manifest.portable_input_artifact_ids == ("input-dataset",)
    assert imported.manifest == store.manifest
    assert imported.resolve_artifact("input-dataset").read_text(encoding="utf-8") == (
        "id,class\nA1,active\n"
    )
    assert imported.resolve_artifact("roc-results").read_text(encoding="utf-8") == (
        "id,score\nA1,0.95\n"
    )
    assert imported.resolve_provenance("provenance-001").read_text(encoding="utf-8") == (
        '{"software": "PharmValidate", "run_id": "run-001"}'
    )

    with zipfile.ZipFile(bundle_path) as archive:
        members = set(archive.namelist())
    assert members == {
        BUNDLE_MANIFEST_FILENAME,
        "artifacts/input.csv",
        "artifacts/results.csv",
        "project.json",
        "provenance/run-001.json",
    }


def test_bundle_import_rejects_tampered_member_hash(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    _write_fixture_files(project_root)
    store = ProjectStore.create(project_root, _manifest())
    bundle_path = tmp_path / "bundle.pharmvalidate.zip"
    create_project_bundle(store, bundle_path, portable_input_artifact_ids=("input-dataset",))

    with NamedTemporaryFile(delete=False, suffix=".zip", dir=tmp_path) as handle:
        rewritten_path = Path(handle.name)
    try:
        with zipfile.ZipFile(bundle_path) as source, zipfile.ZipFile(
            rewritten_path,
            mode="w",
        ) as target:
            for member in source.infolist():
                payload = source.read(member.filename)
                if member.filename == "artifacts/results.csv":
                    payload = b"id,score\nA1,0.10\n"
                target.writestr(member, payload)
        rewritten_path.replace(bundle_path)
    finally:
        rewritten_path.unlink(missing_ok=True)

    with pytest.raises(ProjectBundleError, match="SHA-256 mismatch"):
        import_project_bundle(bundle_path, tmp_path / "tampered-import")


def test_bundle_export_rejects_missing_referenced_files_with_typed_error(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    project_root.mkdir()
    store = ProjectStore.create(project_root, _manifest())

    with pytest.raises(ProjectBundleError, match="Failed to read bundle member"):
        create_project_bundle(store, tmp_path / "bundle.pharmvalidate.zip")


def test_bundle_manifest_rejects_boolean_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        ProjectBundleManifest.model_validate(
            {
                "schema_version": True,
                "members": [
                    {
                        "path": "project.json",
                        "sha256": "0" * 64,
                        "size_bytes": 0,
                        "member_kind": "project_manifest",
                    }
                ],
            }
        )
