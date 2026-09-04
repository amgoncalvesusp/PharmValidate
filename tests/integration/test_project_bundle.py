from __future__ import annotations

import json
import os
import stat
import zipfile
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

import pytest
from pydantic import ValidationError

import pharmvalidate.projects.bundles as bundles_module
from pharmvalidate.projects.audit_log import AuditLog
from pharmvalidate.projects.bundles import (
    BUNDLE_MANIFEST_FILENAME,
    BundleLimits,
    BundleMode,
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


def _manifest(*, colliding_artifact: bool = False) -> ProjectManifest:
    artifacts = [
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
    ]
    if colliding_artifact:
        artifacts.append(
            ArtifactReference(
                artifact_id="case-collision",
                kind="ranked_results",
                locator="artifacts/results.csv",
                run_id="run-001",
            )
        )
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
        artifacts=tuple(artifacts),
        provenance_references=(
            ProvenanceReference(
                provenance_id="provenance-001",
                locator="provenance/run-001.json",
                run_id="run-001",
            ),
        ),
    )


def _write_fixture_files(root: Path, *, include_collision: bool = False) -> None:
    (root / "artifacts").mkdir(parents=True)
    (root / "provenance").mkdir()
    (root / "artifacts" / "input.csv").write_text("id,class\nA1,active\n", encoding="utf-8")
    (root / "artifacts" / "results.csv").write_text("id,score\nA1,0.95\n", encoding="utf-8")
    (root / "provenance" / "run-001.json").write_text(
        json.dumps({"software": "PharmValidate", "run_id": "run-001"}),
        encoding="utf-8",
    )
    if include_collision:
        assert (root / "artifacts" / "results.csv").is_file()


def _store(tmp_path: Path, *, colliding_artifact: bool = False) -> ProjectStore:
    project_root = tmp_path / "project"
    _write_fixture_files(project_root, include_collision=colliding_artifact)
    store = ProjectStore.create(project_root, _manifest(colliding_artifact=colliding_artifact))
    AuditLog(project_root).append(
        action_code="bundle.fixture",
        run_id="run-001",
        summary="Created bundle fixture.",
    )
    return store


def _create_bundle(
    tmp_path: Path,
    *,
    mode: BundleMode = BundleMode.PORTABLE,
) -> tuple[ProjectStore, Path]:
    store = _store(tmp_path)
    bundle_path = tmp_path / "bundle.pharmvalidate.zip"
    create_project_bundle(
        store,
        bundle_path,
        mode=mode,
        input_artifact_ids=("input-dataset",),
    )
    return store, bundle_path


def _rewrite_member(bundle_path: Path, member_name: str, transform) -> None:
    with NamedTemporaryFile(delete=False, suffix=".zip", dir=bundle_path.parent) as handle:
        rewritten_path = Path(handle.name)
    try:
        with zipfile.ZipFile(bundle_path) as source, zipfile.ZipFile(rewritten_path, "w") as target:
            target.comment = source.comment
            for member in source.infolist():
                payload = source.read(member.filename)
                if member.filename == member_name:
                    payload = transform(payload)
                target.writestr(member, payload)
        os.replace(rewritten_path, bundle_path)
    finally:
        rewritten_path.unlink(missing_ok=True)


def test_portable_bundle_roundtrip_includes_all_allowlisted_payloads(tmp_path: Path) -> None:
    store, bundle_path = _create_bundle(tmp_path)

    imported = import_project_bundle(bundle_path, tmp_path / "imported")

    assert imported.mode is BundleMode.PORTABLE
    assert imported.unresolved_input_artifact_ids == ()
    assert imported.store.manifest == store.manifest
    assert imported.store.resolve_artifact("input-dataset").read_text(encoding="utf-8") == (
        "id,class\nA1,active\n"
    )
    assert imported.manifest == store.manifest
    assert imported.resolve_artifact("roc-results").is_file()
    assert imported.resolve_provenance("provenance-001").is_file()
    with zipfile.ZipFile(bundle_path) as archive:
        assert archive.namelist() == sorted(archive.namelist())
        assert set(archive.namelist()) == {
            BUNDLE_MANIFEST_FILENAME,
            "artifacts/input.csv",
            "artifacts/results.csv",
            "audit.ndjson",
            "project.json",
            "provenance/run-001.json",
        }
        assert archive.comment.startswith(b"PHARMVALIDATE-MANIFEST-SHA256:")


def test_referenced_bundle_omits_only_explicit_inputs_and_reports_relink_ids(
    tmp_path: Path,
) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path, mode=BundleMode.REFERENCED)

    imported = import_project_bundle(bundle_path, tmp_path / "imported")

    assert imported.mode is BundleMode.REFERENCED
    assert imported.unresolved_input_artifact_ids == ("input-dataset",)
    assert imported.relink_required is True
    assert not imported.store.resolve_artifact("input-dataset").exists()
    assert imported.store.resolve_artifact("roc-results").is_file()
    with zipfile.ZipFile(bundle_path) as archive:
        names = set(archive.namelist())
    assert "artifacts/input.csv" not in names
    assert "artifacts/results.csv" in names
    assert "provenance/run-001.json" in names
    assert "audit.ndjson" in names


def test_bundle_requires_explicit_known_input_artifact_ids(tmp_path: Path) -> None:
    store = _store(tmp_path)
    with pytest.raises(ProjectBundleError, match="Unknown input_artifact_ids"):
        create_project_bundle(
            store,
            tmp_path / "bundle.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("missing",),
        )


def test_bundle_is_byte_deterministic(tmp_path: Path) -> None:
    store = _store(tmp_path)
    first = tmp_path / "first.zip"
    second = tmp_path / "second.zip"
    for destination in (first, second):
        create_project_bundle(
            store,
            destination,
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )
    assert first.read_bytes() == second.read_bytes()


def test_bundle_import_rejects_tampered_member_hash_without_partial_destination(
    tmp_path: Path,
) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    _rewrite_member(
        bundle_path, "artifacts/results.csv", lambda _payload: b"id,score\r\nA1,0.10\r\n"
    )
    destination = tmp_path / "tampered-import"

    with pytest.raises(ProjectBundleError, match="SHA-256 mismatch"):
        import_project_bundle(bundle_path, destination)

    assert not destination.exists()


def test_bundle_import_rejects_tampered_manifest_digest(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)

    def _tamper(payload: bytes) -> bytes:
        return payload.replace(b'"application_version":"0.1.0"', b'"application_version":"9.9.9"')

    _rewrite_member(bundle_path, BUNDLE_MANIFEST_FILENAME, _tamper)
    with pytest.raises(ProjectBundleError, match="manifest SHA-256 mismatch"):
        import_project_bundle(bundle_path, tmp_path / "manifest-tamper")


@pytest.mark.parametrize("unsafe_name", ["../escape", "/absolute", "C:/drive", "bad\\name"])
def test_bundle_import_rejects_unsafe_or_unlisted_names(
    tmp_path: Path,
    unsafe_name: str,
) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    with zipfile.ZipFile(bundle_path, "a") as archive:
        archive.writestr(unsafe_name, b"bad")

    with pytest.raises(ProjectBundleError, match="invalid|portable|unlisted"):
        import_project_bundle(bundle_path, tmp_path / "unsafe-import")


def test_bundle_import_rejects_duplicate_names(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    with pytest.warns(UserWarning, match="Duplicate name"):
        with zipfile.ZipFile(bundle_path, "a") as archive:
            archive.writestr("project.json", b"duplicate")

    with pytest.raises(ProjectBundleError, match="duplicate"):
        import_project_bundle(bundle_path, tmp_path / "duplicate-import")


def test_bundle_import_rejects_symlink_member_metadata(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    link = zipfile.ZipInfo("linked-payload")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(bundle_path, "a") as archive:
        archive.writestr(link, b"project.json")

    with pytest.raises(ProjectBundleError, match="not a regular file"):
        import_project_bundle(bundle_path, tmp_path / "symlink-import")


def test_bundle_import_rejects_existing_destination_even_when_empty(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    destination = tmp_path / "existing"
    destination.mkdir()

    with pytest.raises(ProjectBundleError, match="must not exist"):
        import_project_bundle(bundle_path, destination)

    assert destination.is_dir()


def test_bundle_import_enforces_configurable_archive_limit(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    limits = BundleLimits(max_archive_bytes=bundle_path.stat().st_size - 1)

    with pytest.raises(ProjectBundleError, match="archive byte limit"):
        import_project_bundle(bundle_path, tmp_path / "limited", limits=limits)

    with pytest.raises(ProjectBundleError, match="compression-ratio limit"):
        import_project_bundle(
            bundle_path,
            tmp_path / "ratio-limited",
            limits=BundleLimits(max_compression_ratio=0.5),
        )


def test_bundle_rejects_non_enum_mode_and_invalid_limit() -> None:
    with pytest.raises(ValidationError, match="positive integers"):
        BundleLimits(max_members=0)


def test_bundle_export_rejects_non_regular_and_colliding_sources(tmp_path: Path) -> None:
    project_root = tmp_path / "nonregular"
    _write_fixture_files(project_root)
    (project_root / "artifacts" / "input.csv").unlink()
    (project_root / "artifacts" / "input.csv").mkdir()
    store = ProjectStore.create(project_root, _manifest())
    with pytest.raises(ProjectBundleError, match="regular file"):
        create_project_bundle(
            store,
            tmp_path / "nonregular.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )

    colliding_store = _store(tmp_path / "collision", colliding_artifact=True)
    with pytest.raises(ProjectBundleError, match="portable path collision"):
        create_project_bundle(
            colliding_store,
            tmp_path / "collision.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )


def test_bundle_export_is_atomic_when_publish_fails(tmp_path: Path, monkeypatch) -> None:
    store = _store(tmp_path)
    destination = tmp_path / "existing.zip"
    destination.write_bytes(b"original")

    def _fail_replace(_source: Path, _destination: Path) -> None:
        raise OSError("simulated publish failure")

    monkeypatch.setattr(bundles_module.os, "replace", _fail_replace)
    with pytest.raises(ProjectBundleError, match="Failed to write bundle"):
        create_project_bundle(
            store,
            destination,
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )

    assert destination.read_bytes() == b"original"
    assert not tuple(tmp_path.glob(".existing_*"))


def test_bundle_manifest_rejects_boolean_schema_version() -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        ProjectBundleManifest.model_validate(
            {
                "schema_version": True,
                "mode": "portable",
                "input_artifact_ids": [],
                "unresolved_input_artifact_ids": [],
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


def test_referenced_manifest_cannot_embed_an_explicit_input() -> None:
    with pytest.raises(ValidationError, match="must omit"):
        ProjectBundleManifest.model_validate(
            {
                "mode": "referenced",
                "input_artifact_ids": ["input"],
                "unresolved_input_artifact_ids": ["input"],
                "members": [
                    {
                        "path": "artifacts/input.csv",
                        "sha256": "0" * 64,
                        "size_bytes": 0,
                        "member_kind": "artifact",
                        "artifact_id": "input",
                    },
                    {
                        "path": "project.json",
                        "sha256": "0" * 64,
                        "size_bytes": 0,
                        "member_kind": "project_manifest",
                    },
                ],
            }
        )
