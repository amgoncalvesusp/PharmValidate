from __future__ import annotations

import errno
import json
import os
import shutil
import stat
import zipfile
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError

import pharmvalidate.projects.bundle_io as bundle_io_module
import pharmvalidate.projects.bundles as bundles_module
from pharmvalidate.projects.audit_log import AuditLog
from pharmvalidate.projects.bundles import (
    BUNDLE_MANIFEST_FILENAME,
    BundleLimits,
    BundleMember,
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
        bundle_path, "artifacts/results.csv", lambda payload: payload.replace(b"0.95", b"0.10")
    )
    destination = tmp_path / "tampered-import"

    with pytest.raises(ProjectBundleError, match="SHA-256 mismatch"):
        import_project_bundle(bundle_path, destination)

    assert not destination.exists()


def test_bundle_import_rejects_tampered_manifest_digest(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)

    def _tamper(payload: bytes) -> bytes:
        document = json.loads(payload)
        document["application_version"] = "9.9.9"
        tampered = json.dumps(document).encode("utf-8")
        assert tampered != payload
        return tampered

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
    with pytest.raises(ValidationError, match="greater than 0"):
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


def test_bundle_manifest_name_is_reserved_for_envelope_metadata(tmp_path: Path) -> None:
    project_root = tmp_path / "reserved"
    project_root.mkdir()
    (project_root / BUNDLE_MANIFEST_FILENAME).write_text("artifact", encoding="utf-8")
    manifest = _manifest().model_copy(
        update={
            "artifacts": (
                ArtifactReference(
                    artifact_id="reserved-artifact",
                    kind="result",
                    locator=BUNDLE_MANIFEST_FILENAME,
                    run_id="run-001",
                ),
            )
        }
    )
    store = ProjectStore.create(project_root, manifest)

    with pytest.raises(ProjectBundleError, match="reserved"):
        create_project_bundle(
            store,
            tmp_path / "reserved.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=(),
        )

    with pytest.raises(ValidationError, match="reserved"):
        BundleMember(
            path=BUNDLE_MANIFEST_FILENAME,
            sha256="0" * 64,
            size_bytes=1,
            member_kind="artifact",
            artifact_id="reserved-artifact",
        )


def test_referenced_bundle_rejects_locator_alias_to_omitted_input(tmp_path: Path) -> None:
    project_root = tmp_path / "aliased"
    (project_root / "artifacts").mkdir(parents=True)
    shared = project_root / "artifacts" / "shared.csv"
    shared.write_text("secret input bytes", encoding="utf-8")
    manifest = _manifest().model_copy(
        update={
            "artifacts": (
                ArtifactReference(
                    artifact_id="input-dataset",
                    kind="input",
                    locator="artifacts/shared.csv",
                    run_id="run-001",
                ),
                ArtifactReference(
                    artifact_id="analysis-result",
                    kind="result",
                    locator="artifacts/shared.csv",
                    run_id="run-001",
                ),
            ),
            "provenance_references": (),
        }
    )
    store = ProjectStore.create(project_root, manifest)

    with pytest.raises(ProjectBundleError, match="portable path collision|shared locator"):
        create_project_bundle(
            store,
            tmp_path / "aliased.zip",
            mode=BundleMode.REFERENCED,
            input_artifact_ids=("input-dataset",),
        )


def test_referenced_bundle_rejects_hardlink_alias_to_omitted_input(tmp_path: Path) -> None:
    project_root = tmp_path / "hardlinked"
    (project_root / "artifacts").mkdir(parents=True)
    input_path = project_root / "artifacts" / "input.csv"
    result_path = project_root / "artifacts" / "result.csv"
    input_path.write_text("secret input bytes", encoding="utf-8")
    os.link(input_path, result_path)
    manifest = _manifest().model_copy(
        update={
            "artifacts": (
                ArtifactReference(
                    artifact_id="input-dataset",
                    kind="input",
                    locator="artifacts/input.csv",
                    run_id="run-001",
                ),
                ArtifactReference(
                    artifact_id="analysis-result",
                    kind="result",
                    locator="artifacts/result.csv",
                    run_id="run-001",
                ),
            ),
            "provenance_references": (),
        }
    )
    store = ProjectStore.create(project_root, manifest)

    with pytest.raises(ProjectBundleError, match="physical file"):
        create_project_bundle(
            store,
            tmp_path / "hardlinked.zip",
            mode=BundleMode.REFERENCED,
            input_artifact_ids=("input-dataset",),
        )


def test_bundle_import_applies_dedicated_small_manifest_limit(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    oversized = b"{" + b" " * (1024 * 1024) + b"}"
    with NamedTemporaryFile(delete=False, suffix=".zip", dir=tmp_path) as handle:
        rewritten = Path(handle.name)
    try:
        with zipfile.ZipFile(bundle_path) as source, zipfile.ZipFile(rewritten, "w") as target:
            for member in source.infolist():
                payload = source.read(member.filename)
                if member.filename == BUNDLE_MANIFEST_FILENAME:
                    payload = oversized
                target.writestr(member, payload)
            target.comment = b"PHARMVALIDATE-MANIFEST-SHA256:" + sha256(
                oversized
            ).hexdigest().encode("ascii")
        os.replace(rewritten, bundle_path)
    finally:
        rewritten.unlink(missing_ok=True)

    with pytest.raises(ProjectBundleError, match="manifest byte limit"):
        import_project_bundle(bundle_path, tmp_path / "oversized-manifest")


def test_bundle_member_bounds_identifiers_and_requires_nfc_paths() -> None:
    with pytest.raises(ValidationError, match="artifact_id.*length"):
        BundleMember(
            path="artifact.csv",
            sha256="0" * 64,
            size_bytes=1,
            member_kind="artifact",
            artifact_id="x" * 257,
        )
    with pytest.raises(ValidationError, match="NFC"):
        BundleMember(
            path="artifacts/cafe\u0301.csv",
            sha256="0" * 64,
            size_bytes=1,
            member_kind="artifact",
            artifact_id="result",
        )


def test_bundle_export_detects_source_swap_between_lstat_and_open(
    tmp_path: Path, monkeypatch
) -> None:
    store = _store(tmp_path)
    source = store.root / "artifacts" / "input.csv"
    original_open = bundle_io_module.os.open
    swapped = False

    def _swap_then_open(path, flags, *args, **kwargs):
        nonlocal swapped
        if (Path(path) == source or (path == "input.csv" and "dir_fd" in kwargs)) and not swapped:
            swapped = True
            source.unlink()
            source.write_text("replacement bytes", encoding="utf-8")
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(bundle_io_module.os, "open", _swap_then_open)
    with pytest.raises(ProjectBundleError, match="changed during verified (?:open|traversal)"):
        create_project_bundle(
            store,
            tmp_path / "swapped.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )
    assert not tuple(tmp_path.glob(".swapped*-snapshot-*"))


def test_bundle_import_uses_exclusive_cooperating_writer_lock(tmp_path: Path) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    destination = tmp_path / "locked"
    lock = tmp_path / ".locked.import.lock"
    lock.write_text("other writer", encoding="utf-8")

    with pytest.raises(ProjectBundleError, match="already in progress"):
        import_project_bundle(bundle_path, destination)

    assert not destination.exists()
    assert lock.read_text(encoding="utf-8") == "other writer"


def test_bundle_import_race_never_removes_external_destination(tmp_path: Path, monkeypatch) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    destination = tmp_path / "raced"

    def _race_rename(_source: Path, target: Path) -> None:
        target.mkdir()
        (target / "external.txt").write_text("external", encoding="utf-8")
        raise FileExistsError("simulated destination race")

    monkeypatch.setattr(bundle_io_module, "publish_directory_no_replace", _race_rename)
    with pytest.raises(ProjectBundleError, match="simulated destination race"):
        import_project_bundle(bundle_path, destination)

    assert (destination / "external.txt").read_text(encoding="utf-8") == "external"


def test_bundle_import_removes_just_published_destination_on_post_open_failure(
    tmp_path: Path, monkeypatch
) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    destination = tmp_path / "post-open"
    original_open = ProjectStore.open
    call_count = 0

    def _fail_second_open(cls, root: Path):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise RuntimeError("simulated post-publish validation failure")
        return original_open(root)

    monkeypatch.setattr(ProjectStore, "open", classmethod(_fail_second_open))
    with pytest.raises(ProjectBundleError, match="not a valid project"):
        import_project_bundle(bundle_path, destination)

    assert not destination.exists()


def test_bundle_import_publish_race_preserves_external_destination_identity(
    tmp_path: Path, monkeypatch
) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    destination = tmp_path / "publish-race"
    original_publish = bundle_io_module.publish_directory_no_replace
    external_identity: tuple[int, int] | None = None

    def _race_publish(source: Path, target: Path) -> None:
        nonlocal external_identity
        target.mkdir()
        (target / "external.txt").write_text("external", encoding="utf-8")
        metadata = target.stat(follow_symlinks=False)
        external_identity = (metadata.st_dev, metadata.st_ino)
        original_publish(source, target)

    monkeypatch.setattr(bundle_io_module, "publish_directory_no_replace", _race_publish)
    with pytest.raises(ProjectBundleError, match="already exists|publication"):
        import_project_bundle(bundle_path, destination)

    observed = destination.stat(follow_symlinks=False)
    assert (observed.st_dev, observed.st_ino) == external_identity
    assert (destination / "external.txt").read_text(encoding="utf-8") == "external"


def test_bundle_export_rejects_parent_directory_swap_even_for_same_file_identity(
    tmp_path: Path, monkeypatch
) -> None:
    project_root = tmp_path / "parent-swap"
    artifacts = project_root / "artifacts"
    artifacts.mkdir(parents=True)
    source = artifacts / "input.csv"
    source.write_text("secret input", encoding="utf-8")
    manifest = _manifest().model_copy(
        update={
            "artifacts": (
                ArtifactReference(
                    artifact_id="input-dataset",
                    kind="input",
                    locator="artifacts/input.csv",
                    run_id="run-001",
                ),
            ),
            "provenance_references": (),
        }
    )
    store = ProjectStore.create(project_root, manifest)
    original_open = bundle_io_module.os.open
    swapped = False

    def _swap_parent_then_open(path, flags, *args, **kwargs):
        nonlocal swapped
        if (Path(path) == source or str(path) == "artifacts") and not swapped:
            swapped = True
            original_artifacts = project_root / "original-artifacts"
            artifacts.rename(original_artifacts)
            artifacts.mkdir()
            os.link(original_artifacts / "input.csv", artifacts / "input.csv")
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(bundle_io_module.os, "open", _swap_parent_then_open)
    with pytest.raises(ProjectBundleError, match="reparse|verified traversal"):
        create_project_bundle(
            store,
            tmp_path / "parent-swap.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )


def test_referenced_bundle_never_snapshots_omitted_input(tmp_path: Path, monkeypatch) -> None:
    store = _store(tmp_path)
    original_snapshot = bundle_io_module.snapshot_regular_source

    def _forbid_input_snapshot(root: Path, source: Path, label: str, snapshot: Path):
        if label == "artifacts/input.csv":
            raise AssertionError("omitted input bytes must never be snapshotted")
        return original_snapshot(root, source, label, snapshot)

    monkeypatch.setattr(bundle_io_module, "snapshot_regular_source", _forbid_input_snapshot)
    bundle_path = tmp_path / "referenced-no-input-read.zip"
    create_project_bundle(
        store,
        bundle_path,
        mode=BundleMode.REFERENCED,
        input_artifact_ids=("input-dataset",),
    )

    with zipfile.ZipFile(bundle_path) as archive:
        assert "artifacts/input.csv" not in archive.namelist()


def test_bundle_export_cleanup_does_not_remove_replaced_snapshot_tree(
    tmp_path: Path, monkeypatch
) -> None:
    store = _store(tmp_path)
    original_collect = bundles_module._collect_source_entries
    replacement_marker: Path | None = None

    def _replace_snapshot_tree(*args, **kwargs):
        nonlocal replacement_marker
        snapshot_root = args[3]
        original_collect(*args, **kwargs)
        shutil.rmtree(snapshot_root)
        snapshot_root.mkdir()
        marker = snapshot_root / "external.txt"
        marker.write_text("external", encoding="utf-8")
        replacement_marker = marker
        raise ProjectBundleError("simulated post-snapshot failure")

    monkeypatch.setattr(bundles_module, "_collect_source_entries", _replace_snapshot_tree)
    with pytest.raises(ProjectBundleError, match="post-snapshot"):
        create_project_bundle(
            store,
            tmp_path / "cleanup.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )

    assert replacement_marker is not None
    assert replacement_marker.read_text(encoding="utf-8") == "external"


def test_bundle_import_cleanup_does_not_remove_replaced_temp_tree(
    tmp_path: Path, monkeypatch
) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    replacement_marker: Path | None = None

    def _replace_import_tree(_archive: Path, temp_root: Path, _limits: BundleLimits):
        nonlocal replacement_marker
        shutil.rmtree(temp_root)
        temp_root.mkdir()
        replacement_marker = temp_root / "external.txt"
        replacement_marker.write_text("external", encoding="utf-8")
        raise ProjectBundleError("simulated extraction failure")

    monkeypatch.setattr(bundles_module, "_extract_validated_archive", _replace_import_tree)
    with pytest.raises(ProjectBundleError, match="extraction failure"):
        import_project_bundle(bundle_path, tmp_path / "cleanup-import")

    assert replacement_marker is not None
    assert replacement_marker.read_text(encoding="utf-8") == "external"


def test_bundle_import_releases_lock_even_when_cleanup_raises(tmp_path: Path, monkeypatch) -> None:
    _store_value, bundle_path = _create_bundle(tmp_path)
    destination = tmp_path / "cleanup-error"

    def _fail_extract(*_args, **_kwargs):
        raise ProjectBundleError("simulated extraction failure")

    def _fail_cleanup(_path: Path, _identity: tuple[int, int]) -> None:
        raise RuntimeError("simulated cleanup failure")

    monkeypatch.setattr(bundles_module, "_extract_validated_archive", _fail_extract)
    monkeypatch.setattr(bundle_io_module, "remove_owned_tree", _fail_cleanup)
    with pytest.raises((ProjectBundleError, RuntimeError)):
        import_project_bundle(bundle_path, destination)

    assert not (tmp_path / ".cleanup-error.import.lock").exists()


@pytest.mark.parametrize(
    ("helper_name", "native_name", "expected_flag"),
    [
        ("_publish_linux", "renameat2", 1),
        ("_publish_macos", "renamex_np", 4),
    ],
)
def test_posix_publish_helpers_request_native_exclusive_rename(
    tmp_path: Path,
    monkeypatch,
    helper_name: str,
    native_name: str,
    expected_flag: int,
) -> None:
    calls: list[tuple[object, ...]] = []

    class _NativeRename:
        argtypes: object = None
        restype: object = None

        def __call__(self, *args):
            calls.append(args)
            return 0

    library = SimpleNamespace(**{native_name: _NativeRename()})
    monkeypatch.setattr(bundle_io_module.ctypes, "CDLL", lambda *_args, **_kwargs: library)
    helper = getattr(bundle_io_module, helper_name)
    helper(tmp_path / "source", tmp_path / "destination")

    assert calls
    assert calls[0][-1] == expected_flag


def test_linux_publish_helper_fails_closed_without_renameat2(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        bundle_io_module.ctypes,
        "CDLL",
        lambda *_args, **_kwargs: SimpleNamespace(),
    )

    with pytest.raises(bundle_io_module.BundleIoError, match="unavailable"):
        bundle_io_module._publish_linux(tmp_path / "source", tmp_path / "destination")


def test_verified_source_identity_distinguishes_missing_optional_source(tmp_path: Path) -> None:
    missing = tmp_path / "missing.csv"

    assert (
        bundle_io_module.verified_source_identity(tmp_path, missing, "missing.csv", missing_ok=True)
        is None
    )
    with pytest.raises(bundle_io_module.BundleIoError, match="unavailable"):
        bundle_io_module.verified_source_identity(tmp_path, missing, "missing.csv")


def test_verified_snapshot_stops_at_byte_limit_and_removes_partial_file(tmp_path: Path) -> None:
    source = tmp_path / "source.csv"
    source.write_bytes(b"0123456789")
    snapshot = tmp_path / "snapshot.csv"

    with pytest.raises(bundle_io_module.BundleIoError, match="byte limit"):
        bundle_io_module.snapshot_regular_source(
            tmp_path,
            source,
            "source.csv",
            snapshot,
            max_bytes=4,
        )

    assert not snapshot.exists()
    for invalid in (0, -1, True):
        with pytest.raises(ValueError, match="positive integer"):
            bundle_io_module.snapshot_regular_source(
                tmp_path,
                source,
                "source.csv",
                snapshot,
                max_bytes=invalid,
            )


def test_publish_rejects_nonsibling_paths(tmp_path: Path) -> None:
    with pytest.raises(bundle_io_module.BundleIoError, match="sibling"):
        bundle_io_module.publish_directory_no_replace(
            tmp_path / "one" / "source",
            tmp_path / "two" / "destination",
        )


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (errno.EEXIST, "already exists"),
        (errno.ENOSYS, "unsupported"),
        (errno.EPERM, "publication failed"),
    ],
)
def test_native_publish_errors_are_typed(error: int, message: str, tmp_path: Path) -> None:
    with pytest.raises(bundle_io_module.BundleIoError, match=message):
        bundle_io_module._raise_publish_errno(tmp_path / "destination", error, "native rename")


def test_owned_temp_creation_cleans_up_if_identity_capture_fails(
    tmp_path: Path, monkeypatch
) -> None:
    def _fail_identity(_path: Path) -> tuple[int, int]:
        raise OSError("simulated identity failure")

    monkeypatch.setattr(bundle_io_module, "path_identity", _fail_identity)
    with pytest.raises(OSError, match="identity failure"):
        bundle_io_module.create_owned_temp_directory(tmp_path, ".identity-failure-")

    assert not tuple(tmp_path.glob(".identity-failure-*"))


def test_posix_descriptor_open_rejects_leaf_swap(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "root"
    artifacts = root / "artifacts"
    artifacts.mkdir(parents=True)
    source = artifacts / "input.csv"
    replacement = artifacts / "replacement.csv"
    source.write_text("original", encoding="utf-8")
    replacement.write_text("replacement", encoding="utf-8")
    metadata = {
        10: root.stat(follow_symlinks=False),
        11: artifacts.stat(follow_symlinks=False),
        12: replacement.stat(follow_symlinks=False),
    }
    closed: list[int] = []

    def _fake_open(path, _flags, *, dir_fd=None):
        if Path(path) == root:
            return 10
        if path == "artifacts" and dir_fd == 10:
            return 11
        if path == "input.csv" and dir_fd == 11:
            return 12
        raise AssertionError(f"unexpected descriptor open: {path!r}, {dir_fd!r}")

    monkeypatch.setattr(bundle_io_module, "_posix_descriptor_traversal_supported", lambda: True)
    monkeypatch.setattr(
        bundle_io_module,
        "_stat_posix_directory",
        lambda *_args: artifacts.stat(follow_symlinks=False),
        raising=False,
    )
    monkeypatch.setattr(
        bundle_io_module,
        "_stat_posix_leaf",
        lambda *_args: source.stat(follow_symlinks=False),
        raising=False,
    )
    monkeypatch.setattr(bundle_io_module.os, "open", _fake_open)
    monkeypatch.setattr(bundle_io_module.os, "fstat", metadata.__getitem__)
    monkeypatch.setattr(bundle_io_module.os, "close", closed.append)

    with pytest.raises(bundle_io_module.BundleIoError, match="changed during verified traversal"):
        bundle_io_module._open_posix_source(root, ("artifacts", "input.csv"), "input.csv")

    assert 12 in closed


@pytest.mark.parametrize(
    ("platform", "helper_name"),
    [("linux", "_publish_linux"), ("darwin", "_publish_macos")],
)
def test_posix_publish_dispatch_selects_supported_native_helper(
    tmp_path: Path, monkeypatch, platform: str, helper_name: str
) -> None:
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    calls: list[tuple[Path, Path]] = []
    monkeypatch.setattr(bundle_io_module.os, "name", "posix")
    monkeypatch.setattr(bundle_io_module.sys, "platform", platform)
    monkeypatch.setattr(
        bundle_io_module,
        helper_name,
        lambda source_path, destination_path: calls.append((source_path, destination_path)),
    )

    bundle_io_module.publish_directory_no_replace(source, destination)

    assert calls == [(source, destination)]


def test_unknown_posix_publish_platform_fails_closed(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    monkeypatch.setattr(bundle_io_module.os, "name", "posix")
    monkeypatch.setattr(bundle_io_module.sys, "platform", "unsupported-posix")

    with pytest.raises(bundle_io_module.BundleIoError, match="unsupported"):
        bundle_io_module.publish_directory_no_replace(source, destination)


def test_posix_descriptor_open_rejects_parent_identity_swap(tmp_path: Path, monkeypatch) -> None:
    original = tmp_path / "original"
    replacement = tmp_path / "replacement"
    original.mkdir()
    replacement.mkdir()
    metadata = {10: tmp_path.stat(), 11: replacement.stat()}
    monkeypatch.setattr(bundle_io_module, "_posix_descriptor_traversal_supported", lambda: True)
    monkeypatch.setattr(
        bundle_io_module,
        "_stat_posix_directory",
        lambda *_args: original.stat(),
        raising=False,
    )
    monkeypatch.setattr(
        bundle_io_module.os,
        "open",
        lambda path, *_args, **_kwargs: 10 if path == tmp_path else 11,
    )
    monkeypatch.setattr(bundle_io_module.os, "fstat", metadata.__getitem__)
    monkeypatch.setattr(bundle_io_module.os, "close", lambda *_args: None)
    with pytest.raises(bundle_io_module.BundleIoError, match="changed during verified traversal"):
        bundle_io_module._open_posix_source(tmp_path, ("original", "input.csv"), "input.csv")


@pytest.mark.parametrize("replacement", ["file", "symlink"])
def test_import_cleanup_preserves_original_error_for_nondirectory_replacement(
    tmp_path: Path, monkeypatch, replacement: str
) -> None:
    if replacement == "symlink" and os.name != "posix":
        pytest.skip("Native POSIX symlink test")
    _store_value, bundle_path = _create_bundle(tmp_path)
    external = tmp_path / "external.txt"
    external.write_text("external", encoding="utf-8")
    replaced: list[Path] = []

    def _replace_then_fail(_archive, temp_root, _limits):
        temp_root.rmdir()
        if replacement == "symlink":
            temp_root.symlink_to(external)
        else:
            temp_root.write_text("replacement", encoding="utf-8")
        replaced.append(temp_root)
        raise ProjectBundleError("original extraction failure")

    monkeypatch.setattr(bundles_module, "_extract_validated_archive", _replace_then_fail)
    with pytest.raises(ProjectBundleError, match="original extraction failure"):
        import_project_bundle(bundle_path, tmp_path / "import-replaced")
    assert replaced[0].read_text(encoding="utf-8") == (
        "external" if replacement == "symlink" else "replacement"
    )
    assert external.read_text(encoding="utf-8") == "external"
    assert not (tmp_path / ".import-replaced.import.lock").exists()


@pytest.mark.skipif(os.name != "posix", reason="Native POSIX descriptor cleanup")
def test_owned_cleanup_remains_anchored_when_root_is_renamed(tmp_path: Path, monkeypatch) -> None:
    root, owner = bundle_io_module.create_owned_temp_directory(tmp_path, ".owned-")
    (root / "owned.txt").write_text("owned", encoding="utf-8")
    moved = tmp_path / "moved-owned"
    original_remove = bundle_io_module._remove_posix_contents

    def _swap_then_remove(descriptor):
        root.rename(moved)
        root.mkdir()
        (root / "external.txt").write_text("external", encoding="utf-8")
        original_remove(descriptor)

    monkeypatch.setattr(bundle_io_module, "_remove_posix_contents", _swap_then_remove)
    try:
        bundle_io_module.remove_owned_tree(root, owner)
        assert (root / "external.txt").read_text(encoding="utf-8") == "external"
        assert not tuple(moved.iterdir())
    finally:
        bundle_io_module.release_owned_directory(owner)


@pytest.mark.skipif(os.name != "posix", reason="Native POSIX descriptor lifecycle")
@pytest.mark.parametrize("operation", ["export", "import"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_bundle_releases_owned_descriptors(
    tmp_path: Path, monkeypatch, operation: str, cleanup_fails: bool
) -> None:
    store, bundle_path = _create_bundle(tmp_path)
    descriptors: list[int] = []
    original_create = bundle_io_module.create_owned_temp_directory

    def _capture_owner(parent, prefix):
        path, owner = original_create(parent, prefix)
        assert owner.descriptor is not None
        descriptors.append(owner.descriptor)
        return path, owner

    def _fail(*_args, **_kwargs):
        raise RuntimeError("simulated cleanup failure")

    monkeypatch.setattr(bundle_io_module, "create_owned_temp_directory", _capture_owner)
    if cleanup_fails:
        monkeypatch.setattr(bundle_io_module, "remove_owned_tree", _fail)
        if operation == "import":
            monkeypatch.setattr(bundles_module, "_extract_validated_archive", _fail)

    def _run():
        if operation == "import":
            return import_project_bundle(bundle_path, tmp_path / "descriptor-import")
        return create_project_bundle(
            store,
            tmp_path / "descriptor-export.zip",
            mode=BundleMode.PORTABLE,
            input_artifact_ids=("input-dataset",),
        )

    if cleanup_fails:
        with pytest.raises(RuntimeError, match="simulated cleanup failure"):
            _run()
    else:
        _run()
    assert descriptors
    for descriptor in descriptors:
        with pytest.raises(OSError) as exc_info:
            os.fstat(descriptor)
        assert exc_info.value.errno == errno.EBADF
