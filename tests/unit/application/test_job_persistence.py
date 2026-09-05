from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from rdkit import Chem

from pharmvalidate.application.commands import ConformerBatchCommand
from pharmvalidate.application.job_persistence import (
    JobPersistenceError,
    load_conformer_command,
    persist_conformer_command,
)
from pharmvalidate.application.molecular import ConformerSetupCommand, MolecularWorkflowService
from pharmvalidate.application.services import ConformerJobService
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.jobs.models import ConformerBatchParent
from pharmvalidate.projects import ProjectManifest, ProjectMetadata, ProjectStore


@pytest.fixture
def command(tmp_path: Path) -> ConformerBatchCommand:
    molecule = Chem.MolFromSmiles("CCO")
    assert molecule is not None
    record = ConformerBatchParent.from_structure(
        parent_record=MoleculeRecord(user_id="MOL01", canonical_smiles="CCO"),
        microspecies_uuid=uuid4(),
        microspecies_id="MOL01__ms01",
        microspecies_index=1,
        formal_charge=0,
        stereoisomer_uuid=uuid4(),
        stereoisomer_id="MOL01__ms01__st01",
        stereoisomer_index=1,
        molecule=molecule,
    )
    return ConformerBatchCommand(
        records=(record,),
        config=MolecularWorkflowService()
        .configure_conformers(ConformerSetupCommand())
        .batch_config,
        project_root=str(tmp_path),
        output_locator="artifacts/conformers",
        checkpoint_locator="checkpoints/conformers.json",
        run_id="run-001",
    )


def _create(command: ConformerBatchCommand, **settings: object) -> ProjectStore:
    return ProjectStore.create(
        Path(command.project_root),
        ProjectManifest(
            metadata=ProjectMetadata(name="Resume"), run_ids=(command.run_id,), settings=settings
        ),
    )


def test_service_persists_before_dispatch_and_preserves_settings(command: ConformerBatchCommand):
    _create(command, user_preferences={"theme": "dark"}, interrupted_jobs={"older": {"kind": "x"}})
    manager = Mock()

    def dispatch(*_args: object, **_kwargs: object) -> str:
        manifest = ProjectStore.open(Path(command.project_root)).manifest
        loaded = load_conformer_command(Path(command.project_root), manifest, command.run_id)
        assert loaded == command
        assert manifest.settings["user_preferences"] == {"theme": "dark"}
        jobs = manifest.settings["interrupted_jobs"]
        assert isinstance(jobs, Mapping) and jobs["older"] == {"kind": "x"}
        assert "structure_block" not in manifest.model_dump_json()
        assert len(manifest.artifacts) == 1
        return "submitted"

    manager.submit.side_effect = dispatch
    service = ConformerJobService(manager=manager)
    assert service.submit(command) == "submitted"
    assert service.resume(command) == "submitted"
    assert manager.submit.call_count == 2


def test_standalone_submission_does_not_create_manifest(command: ConformerBatchCommand):
    manager = Mock()
    service = ConformerJobService(manager=manager)
    service.submit(command)
    manager.submit.assert_called_once()
    assert list(Path(command.project_root).iterdir()) == []


def test_unknown_run_prevents_dispatch(command: ConformerBatchCommand):
    _create(command)
    manager = Mock()
    with pytest.raises(JobPersistenceError, match="run"):
        ConformerJobService(manager=manager).submit(command.model_copy(update={"run_id": "other"}))
    manager.submit.assert_not_called()


def test_failed_manifest_save_prevents_dispatch(command: ConformerBatchCommand, monkeypatch):
    store = _create(command, original=True)
    original = store.manifest_path.read_bytes()
    monkeypatch.setattr(ProjectStore, "save", Mock(side_effect=OSError("write blocked")))
    manager = Mock()
    with pytest.raises(OSError, match="write blocked"):
        ConformerJobService(manager=manager).submit(command)
    manager.submit.assert_not_called()
    assert store.manifest_path.read_bytes() == original


def test_corrupted_sidecar_is_rejected(command: ConformerBatchCommand):
    _create(command)
    persist_conformer_command(command)
    store = ProjectStore.open(Path(command.project_root))
    artifact = store.resolve_artifact(store.manifest.artifacts[0].artifact_id)
    artifact.write_text("{}", encoding="utf-8")
    with pytest.raises(JobPersistenceError, match="hash"):
        load_conformer_command(store.root, store.manifest, command.run_id)


@pytest.mark.parametrize(
    "field,value", [("command_locator", "../outside.json"), ("project_id", "bad")]
)
def test_tampered_descriptor_is_rejected(command: ConformerBatchCommand, field: str, value: str):
    _create(command)
    persist_conformer_command(command)
    store = ProjectStore.open(Path(command.project_root))
    payload = store.manifest.model_dump(mode="json")
    payload["settings"]["interrupted_jobs"][command.run_id][field] = value
    # A settings locator is not checked by ProjectManifest; the reader must validate it.
    manifest = ProjectManifest.model_validate(payload)
    with pytest.raises((JobPersistenceError, ValueError)):
        load_conformer_command(store.root, manifest, command.run_id)


def test_malformed_existing_jobs_are_not_discarded(command: ConformerBatchCommand):
    store = _create(command, interrupted_jobs=["invalid"])
    original = store.manifest_path.read_bytes()
    with pytest.raises(JobPersistenceError):
        persist_conformer_command(command)
    assert store.manifest_path.read_bytes() == original


def test_sidecar_symlink_is_rejected(command: ConformerBatchCommand, tmp_path: Path):
    _create(command)
    outside = tmp_path / "outside"
    outside.mkdir()
    artifacts = tmp_path / "artifacts"
    try:
        artifacts.symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks is unavailable on this platform")
    with pytest.raises(JobPersistenceError, match="links"):
        persist_conformer_command(command)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "updates,match",
    [
        ({"output_locator": "project.json"}, "directory"),
        ({"checkpoint_locator": "project.json"}, "metadata"),
        ({"checkpoint_locator": "artifacts/conformers"}, "[Oo]utput"),
    ],
)
def test_unsafe_output_targets_fail_before_writes(command: ConformerBatchCommand, updates, match):
    store = _create(command)
    original = store.manifest_path.read_bytes()
    with pytest.raises(ValueError, match=match):
        persist_conformer_command(command.model_copy(update=updates))
    assert store.manifest_path.read_bytes() == original
    assert not (store.root / "artifacts").exists()


def test_directory_checkpoint_is_rejected(command: ConformerBatchCommand):
    store = _create(command)
    (store.root / command.checkpoint_locator).mkdir(parents=True)
    with pytest.raises(JobPersistenceError, match="checkpoint must be a file"):
        persist_conformer_command(command)


@pytest.mark.parametrize("descriptor", [None, {}, {"kind": "other"}, {"kind": "conformer_batch"}])
def test_missing_or_unsupported_descriptor_is_rejected(command: ConformerBatchCommand, descriptor):
    store = _create(command, interrupted_jobs={command.run_id: descriptor})
    with pytest.raises(JobPersistenceError):
        load_conformer_command(store.root, store.manifest, command.run_id)


def test_sidecar_cannot_be_loaded_for_another_run(command: ConformerBatchCommand):
    store = _create(command)
    persist_conformer_command(command)
    payload = ProjectStore.open(store.root).manifest.model_dump(mode="json")
    payload["run_ids"].append("other")
    payload["settings"]["interrupted_jobs"]["other"] = payload["settings"]["interrupted_jobs"][
        command.run_id
    ]
    manifest = ProjectManifest.model_validate(payload)
    with pytest.raises(JobPersistenceError, match="another run"):
        load_conformer_command(store.root, manifest, "other")


def test_parent_traversal_in_root_is_rejected(command: ConformerBatchCommand):
    store = _create(command)
    nested = store.root / "nested"
    nested.mkdir()
    invalid = command.model_copy(update={"project_root": str(nested / "..")})
    with pytest.raises(JobPersistenceError, match="parent traversal"):
        persist_conformer_command(invalid)


def test_concurrent_settings_saved_during_sidecar_write_are_preserved(
    command: ConformerBatchCommand, monkeypatch: pytest.MonkeyPatch
):
    from pharmvalidate.application import job_persistence

    store = _create(command, original=True)
    writer = job_persistence.atomic_write_bytes

    def write_and_update(destination: Path, payload: bytes) -> Path:
        result = writer(destination, payload)
        latest = ProjectStore.open(store.root)
        latest.save(latest.manifest.model_copy(update={"settings": {"new_setting": "keep"}}))
        return result

    monkeypatch.setattr(job_persistence, "atomic_write_bytes", write_and_update)
    persist_conformer_command(command)
    assert ProjectStore.open(store.root).manifest.settings["new_setting"] == "keep"
