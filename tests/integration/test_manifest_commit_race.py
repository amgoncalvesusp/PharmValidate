"""Deterministic regression for the final manifest check-to-save race."""

from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from rdkit import Chem

from pharmvalidate.adapters import CrossMinerAdapter
from pharmvalidate.application import validation_run
from pharmvalidate.application.commands import ConformerBatchCommand
from pharmvalidate.application.job_persistence import (
    load_conformer_command,
    persist_conformer_command,
)
from pharmvalidate.application.project_lifecycle import (
    ProjectLifecycleService,
    SaveProjectStateCommand,
)
from pharmvalidate.chemistry.conformers import ConformerGenerationConfig
from pharmvalidate.domain import ColumnMapping, MoleculeRecord, ScoreDirection
from pharmvalidate.jobs.models import ConformerBatchConfig, ConformerBatchParent
from pharmvalidate.projects import ProjectStore
from pharmvalidate.projects.store import ProjectPersistenceError
from pharmvalidate.validation.collapse import AggregationPolicy


def _conformer_command(root: Path) -> ConformerBatchCommand:
    molecule = Chem.MolFromSmiles("CCO")
    assert molecule is not None
    parent = ConformerBatchParent.from_structure(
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
        records=(parent,),
        config=ConformerBatchConfig(
            conformer_config=ConformerGenerationConfig(master_seed=17, max_conformers=1)
        ),
        project_root=str(root),
        run_id="conformers-pending",
        output_locator="artifacts/conformers",
        checkpoint_locator="checkpoints/conformers.json",
    )


def _registered_command(tmp_path):
    lifecycle = ProjectLifecycleService()
    session = lifecycle.create_project(tmp_path / "project", name="Concurrent writers")
    command = _conformer_command(session.root)
    lifecycle.save_project(
        SaveProjectStateCommand(
            project_root=session.root,
            project_id=session.manifest.metadata.project_id,
            manifest=session.manifest.model_copy(update={"run_ids": (command.run_id,)}),
        )
    )
    return session.root, command


def _import_scores(tmp_path):
    source = tmp_path / "scores.csv"
    source.write_text(
        "Molecule_ID,Class,Fit,Result_State\n"
        "A1,active,4,valid_score\nA2,active,2,valid_score\n"
        "D1,decoy,3,valid_score\nD2,decoy,1,valid_score\n",
        encoding="utf-8",
    )
    return CrossMinerAdapter(
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        mapping=ColumnMapping(
            molecule_id="Molecule_ID",
            experimental_class="Class",
            score="Fit",
            result_state="Result_State",
        ),
    ).read(source)


def _pause_final_check(monkeypatch):
    final_check, allow_commit = Event(), Event()
    checks = count(1)
    original_check = validation_run._require_unchanged_project

    def pause_after_successful_final_check(store):
        original_check(store)
        if next(checks) == 2:
            final_check.set()
            assert allow_commit.wait(10), "Competing writer did not release validation commit"

    monkeypatch.setattr(
        validation_run, "_require_unchanged_project", pause_after_successful_final_check
    )
    return final_check, allow_commit


def test_validation_commit_cannot_erase_job_persisted_after_final_disk_check(tmp_path, monkeypatch):
    root, command = _registered_command(tmp_path)
    imported = _import_scores(tmp_path)
    final_check, allow_commit = _pause_final_check(monkeypatch)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            validation_run.execute_validation_run,
            root,
            imported,
            aggregation_policy=AggregationPolicy(),
            scoring_policy=validation_run.ValidationRunPolicy(bootstrap_replicates=2),
        )
        try:
            assert final_check.wait(10), "Validation did not reach its final successful disk check"
            persist_conformer_command(command)
            saved_job = ProjectStore.open(root)
            assert (
                load_conformer_command(saved_job.root, saved_job.manifest, command.run_id)
                == command
            )
            sidecar = saved_job.resolve_artifact(saved_job.manifest.artifacts[0].artifact_id)
        finally:
            allow_commit.set()
        with pytest.raises(ProjectPersistenceError, match="changed since"):
            future.result(timeout=10)

    after = ProjectStore.open(root).manifest
    assert command.run_id in after.run_ids
    assert sidecar.is_file()
    descriptors = after.settings.get("interrupted_jobs", {})
    assert isinstance(descriptors, Mapping)
    assert command.run_id in descriptors
    assert load_conformer_command(root, after, command.run_id) == command
    outcome = validation_run.execute_validation_run(
        root,
        imported,
        aggregation_policy=AggregationPolicy(),
        scoring_policy=validation_run.ValidationRunPolicy(bootstrap_replicates=2),
    )
    assert outcome.run_id in outcome.session.manifest.run_ids
    assert load_conformer_command(root, outcome.session.manifest, command.run_id) == command


def test_stale_store_rejects_commit_without_changing_its_snapshot_or_disk(tmp_path):
    root, _ = _registered_command(tmp_path)
    stale = ProjectStore.open(root)
    expected = stale.manifest
    current = ProjectStore.open(root)
    saved = current.save(current.manifest.model_copy(update={"settings": {"winner": True}}))
    with pytest.raises(ProjectPersistenceError, match="changed since"):
        stale.save(expected.model_copy(update={"settings": {"loser": True}}))
    assert stale.manifest == expected
    assert ProjectStore.open(root).manifest == saved
