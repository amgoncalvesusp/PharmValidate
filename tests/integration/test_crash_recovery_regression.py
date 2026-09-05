from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pandas as pd
from rdkit import Chem

from pharmvalidate.application.commands import ConformerBatchCommand
from pharmvalidate.application.job_persistence import (
    load_conformer_command,
    persist_conformer_command,
)
from pharmvalidate.application.project_lifecycle import ProjectLifecycleService
from pharmvalidate.chemistry.conformers import ConformerGenerationConfig
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.jobs.models import ConformerBatchConfig, ConformerBatchParent
from pharmvalidate.projects import ProjectManifest, ProjectMetadata, ProjectStore
from pharmvalidate.projects.checkpoints import read_conformer_batch_checkpoint

FIXTURES = Path(__file__).parents[1] / "fixtures/chemistry_regression"
WORKER = FIXTURES / "crash_worker.py"


def _command(root: Path) -> ConformerBatchCommand:
    cases = json.loads((FIXTURES / "corpus.json").read_text(encoding="utf-8"))["cases"]
    records = tuple(_parent(case) for case in cases if case["status"] == "supported")
    return ConformerBatchCommand(
        records=records,
        config=ConformerBatchConfig(
            conformer_config=ConformerGenerationConfig(master_seed=91, max_conformers=3)
        ),
        project_root=str(root),
        output_locator="artifacts/conformers",
        checkpoint_locator="checkpoints/conformers.json",
        run_id="regression-crash-run",
    )


def _parent(case) -> ConformerBatchParent:
    identifier = case["id"]
    molecule = Chem.MolFromSmiles(case["smiles"])
    assert molecule is not None
    return ConformerBatchParent.from_structure(
        parent_record=MoleculeRecord(
            uuid=uuid5(NAMESPACE_URL, f"regression:{identifier}:parent"),
            user_id=identifier,
            canonical_smiles=Chem.MolToSmiles(molecule),
        ),
        microspecies_uuid=uuid5(NAMESPACE_URL, f"regression:{identifier}:microspecies"),
        microspecies_id=f"{identifier}__ms01",
        microspecies_index=1,
        formal_charge=case["formal_charge"],
        stereoisomer_uuid=uuid5(NAMESPACE_URL, f"regression:{identifier}:stereoisomer"),
        stereoisomer_id=f"{identifier}__ms01__st01",
        stereoisomer_index=1,
        molecule=Chem.AddHs(molecule),
    )


def _project(command: ConformerBatchCommand) -> None:
    ProjectStore.create(
        Path(command.project_root),
        ProjectManifest(
            metadata=ProjectMetadata(name="Crash regression"), run_ids=(command.run_id,)
        ),
    )
    persist_conformer_command(command)


def _complete_in_new_process(root: Path) -> dict:
    result = subprocess.run(
        [sys.executable, str(WORKER), str(root), "complete"],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads((root / "finished.json").read_text(encoding="utf-8"))


def _kill_after_committed_checkpoint(root: Path) -> None:
    process = subprocess.Popen(
        [sys.executable, str(WORKER), str(root), "pause"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 30
        marker = root / "checkpoint-ready.json"
        while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if not marker.exists():
            if process.poll() is None:
                process.kill()
            stdout, stderr = process.communicate(timeout=10)
            raise AssertionError(
                "Child did not reach its checkpoint stop point: "
                + (stdout + stderr).decode("utf-8", errors="replace")
            )
        assert process.poll() is None
        assert not (root / "finished.json").exists()
        checkpoint = read_conformer_batch_checkpoint(root / "checkpoints/conformers.json")
        assert len(checkpoint.completed_parent_uuids) == 2
        process.kill()
        process.wait(timeout=10)
        assert process.returncode != 0
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=10)


def test_killed_process_reopens_project_and_resumes_without_loss_or_recomputation(tmp_path: Path):
    command = _command(tmp_path / "interrupted")
    root = Path(command.project_root)
    _project(command)
    _kill_after_committed_checkpoint(root)
    before = read_conformer_batch_checkpoint(root / command.checkpoint_locator)
    shard_state = {
        path.relative_to(root): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in (root / command.output_locator / "shards").glob("*.sdf")
    }
    assert len(shard_state) == 2

    session = ProjectLifecycleService().open_project(root)
    assert load_conformer_command(session.root, session.manifest, command.run_id) == command
    recovered = _complete_in_new_process(root)
    assert recovered["completed_parent_count"] == len(command.records)
    assert recovered["generated_parent_count"] == len(command.records) - 2
    assert recovered["cancelled"] is False
    for locator, (content, mtime) in shard_state.items():
        assert (root / locator).read_bytes() == content
        assert (root / locator).stat().st_mtime_ns == mtime

    after = read_conformer_batch_checkpoint(root / command.checkpoint_locator)
    expected_parents = tuple(record.parent_record.uuid for record in command.records)
    assert after.completed_parent_uuids == expected_parents
    assert len(after.completed_parent_uuids) == len(set(after.completed_parent_uuids))
    assert set(before.completed_parent_uuids) < set(after.completed_parent_uuids)

    baseline = command.model_copy(update={"project_root": str(tmp_path / "uninterrupted")})
    _project(baseline)
    complete = _complete_in_new_process(Path(baseline.project_root))
    assert complete["generated_parent_count"] == len(command.records)
    output = root / command.output_locator
    baseline_output = Path(baseline.project_root) / baseline.output_locator
    resumed_frame = pd.read_parquet(output / "conformers_manifest.parquet")
    reference_frame = pd.read_parquet(baseline_output / "conformers_manifest.parquet")
    pd.testing.assert_frame_equal(resumed_frame, reference_frame, check_exact=True)
    assert not resumed_frame["conformer_uuid"].duplicated().any()
    assert not resumed_frame["conformer_id"].duplicated().any()
    assert set(resumed_frame["parent_uuid"]) == {str(value) for value in expected_parents}
    for parent in command.records:
        variant = parent.variants[0]
        rows = resumed_frame[resumed_frame["parent_uuid"] == str(parent.parent_record.uuid)]
        assert set(rows["microspecies_uuid"]) == {str(variant.microspecies_record.uuid)}
        assert set(rows["stereoisomer_uuid"]) == {str(variant.stereoisomer_record.uuid)}
        assert set(rows["parent_id"]) == {parent.canonical_parent_id}
        assert set(rows["microspecies_id"]) == {f"{parent.canonical_parent_id}__ms01"}
        assert set(rows["stereoisomer_id"]) == {f"{parent.canonical_parent_id}__ms01__st01"}
    assert len(resumed_frame) == recovered["total_conformer_count"]
    # Exact SDF parity also covers atom coordinates, charge, stereo and per-record lineage.
    assert (output / "conformers.sdf").read_bytes() == (
        baseline_output / "conformers.sdf"
    ).read_bytes()
