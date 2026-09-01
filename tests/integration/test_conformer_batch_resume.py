from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pandas as pd
import pytest
from rdkit import Chem

from pharmvalidate.chemistry.conformers import ConformerGenerationConfig
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.jobs.models import (
    ConformerBatchCheckpointMismatchError,
    ConformerBatchConfig,
    ConformerBatchParent,
    ConformerBatchShardValidationError,
    ConformerVariantInput,
)
from pharmvalidate.jobs.workers import run_conformer_batch
from pharmvalidate.projects import checkpoints as checkpoint_module


def _batch_config() -> ConformerBatchConfig:
    return ConformerBatchConfig(
        conformer_config=ConformerGenerationConfig(
            master_seed=17,
            max_conformers=4,
            prune_rms_threshold=0.1,
            minimization="none",
        ),
        write_manifest_xlsx=True,
    )


def _build_parent(index: int, smiles: str) -> ConformerBatchParent:
    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert molecule is not None

    parent_uuid = UUID(f"00000000-0000-4000-8000-{index:012d}")
    microspecies_uuid = UUID(f"10000000-0000-4000-8000-{index:012d}")
    stereoisomer_uuid = UUID(f"20000000-0000-4000-8000-{index:012d}")

    parent_record = MoleculeRecord(
        uuid=parent_uuid,
        user_id=f"MOL{index:02d}",
        canonical_smiles=Chem.MolToSmiles(Chem.RemoveHs(Chem.Mol(molecule)), canonical=True),
        original_smiles=smiles,
        isomeric_smiles=Chem.MolToSmiles(
            Chem.RemoveHs(Chem.Mol(molecule)),
            canonical=True,
            isomericSmiles=True,
        ),
    )

    return ConformerBatchParent.from_structure(
        parent_record=parent_record,
        microspecies_uuid=microspecies_uuid,
        microspecies_id=f"MOL{index:02d}__ms01",
        formal_charge=sum(atom.GetFormalCharge() for atom in molecule.GetAtoms()),
        stereoisomer_uuid=stereoisomer_uuid,
        stereoisomer_id=f"MOL{index:02d}__ms01__st01",
        molecule=molecule,
    )


def _build_records() -> tuple[ConformerBatchParent, ...]:
    smiles_values = ("CCO", "CCN", "CCC", "CCCl", "CC(=O)O")
    return tuple(_build_parent(index + 1, smiles) for index, smiles in enumerate(smiles_values))


def _read_sdf_records(path: Path) -> list[Chem.Mol]:
    supplier = Chem.SDMolSupplier(str(path), removeHs=False)
    records = [record for record in supplier if record is not None]
    assert len(records) == len(supplier)
    return records


def _manifest(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path)


def test_interrupted_run_resumes_without_duplicate_ids_or_recompute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"
    cancellation_token = CancellationToken()

    original_write = checkpoint_module.write_conformer_batch_checkpoint
    checkpoint_writes = {"count": 0}

    def _cancel_after_two(path: Path, checkpoint) -> None:
        original_write(path, checkpoint)
        checkpoint_writes["count"] += 1
        if checkpoint_writes["count"] == 2:
            cancellation_token.cancel()

    monkeypatch.setattr(
        checkpoint_module,
        "write_conformer_batch_checkpoint",
        _cancel_after_two,
    )

    interrupted = run_conformer_batch(
        records=records,
        config=_batch_config(),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=cancellation_token,
    )

    assert interrupted.cancelled is True
    assert interrupted.completed_parent_count == 2
    assert interrupted.completed_parent_uuids == tuple(
        parent.parent_record.uuid for parent in records[:2]
    )

    checkpoint_state = checkpoint_module.read_conformer_batch_checkpoint(checkpoint_path)
    assert checkpoint_state.completed_parent_uuids == interrupted.completed_parent_uuids

    partial_sdf_records = _read_sdf_records(output_dir / "conformers.sdf")
    assert {record.GetProp("PARENT_ID") for record in partial_sdf_records} == {"MOL01", "MOL02"}

    partial_manifest = _manifest(output_dir / "conformers_manifest.parquet")
    assert set(partial_manifest["parent_id"]) == {"MOL01", "MOL02"}
    initial_ids = tuple(partial_manifest["conformer_id"].tolist())

    monkeypatch.undo()

    generated_parent_ids: list[str] = []
    from pharmvalidate.jobs import workers as workers_module

    original_generate = workers_module.generate_conformers

    def _tracking_generate(molecule: Chem.Mol, config: ConformerGenerationConfig):
        generated_parent_ids.append(str(config.master_seed))
        return original_generate(molecule, config)

    monkeypatch.setattr(workers_module, "generate_conformers", _tracking_generate)

    resumed = run_conformer_batch(
        records=records,
        config=_batch_config(),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    assert resumed.cancelled is False
    assert resumed.completed_parent_count == 5
    assert resumed.completed_parent_uuids == tuple(parent.parent_record.uuid for parent in records)
    assert len(generated_parent_ids) == 3

    manifest = _manifest(output_dir / "conformers_manifest.parquet")
    conformer_ids = manifest["conformer_id"].tolist()
    assert len(conformer_ids) == len(set(conformer_ids))
    assert conformer_ids[: len(initial_ids)] == list(initial_ids)
    assert manifest["ensemble_record_index"].tolist() == list(range(1, len(manifest) + 1))

    full_sdf_records = _read_sdf_records(output_dir / "conformers.sdf")
    assert len(full_sdf_records) == len(manifest)


def test_resume_rejects_checkpoint_hash_mismatch(tmp_path: Path) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"

    run_conformer_batch(
        records=records,
        config=_batch_config(),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    with pytest.raises(ConformerBatchCheckpointMismatchError):
        run_conformer_batch(
            records=tuple(reversed(records)),
            config=_batch_config(),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )


def test_parent_seed_is_independent_of_input_order(tmp_path: Path) -> None:
    records = _build_records()
    forward = run_conformer_batch(
        records=records,
        config=_batch_config(),
        output_dir=tmp_path / "forward",
        checkpoint=tmp_path / "forward-checkpoint.json",
        cancellation_token=CancellationToken(),
    )
    reverse = run_conformer_batch(
        records=tuple(reversed(records)),
        config=_batch_config(),
        output_dir=tmp_path / "reverse",
        checkpoint=tmp_path / "reverse-checkpoint.json",
        cancellation_token=CancellationToken(),
    )

    forward_manifest = _manifest(Path(forward.manifest_parquet_path))
    reverse_manifest = _manifest(Path(reverse.manifest_parquet_path))

    forward_by_parent = (
        forward_manifest.sort_values(["parent_uuid", "conformer_id"])[
            ["parent_uuid", "seed", "conformer_id"]
        ]
        .groupby("parent_uuid")
        .agg(list)
    )
    reverse_by_parent = (
        reverse_manifest.sort_values(["parent_uuid", "conformer_id"])[
            ["parent_uuid", "seed", "conformer_id"]
        ]
        .groupby("parent_uuid")
        .agg(list)
    )

    assert forward_by_parent.to_dict() == reverse_by_parent.to_dict()


def test_resume_rejects_corrupt_completed_shard(tmp_path: Path) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"

    run_conformer_batch(
        records=records[:2],
        config=_batch_config(),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    shard_path = output_dir / "shards" / f"{records[0].parent_record.uuid}.sdf"
    shard_path.write_text("this is not an sdf shard", encoding="utf-8")

    with pytest.raises(ConformerBatchShardValidationError):
        run_conformer_batch(
            records=records[:2],
            config=_batch_config(),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )


def test_parent_input_rejects_path_traversal_identifiers() -> None:
    molecule = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert molecule is not None

    parent_record = MoleculeRecord(
        uuid=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        user_id="../escape",
        canonical_smiles="CCO",
        original_smiles="CCO",
        isomeric_smiles="CCO",
    )

    with pytest.raises(ValueError, match="unsafe"):
        ConformerBatchParent(
            parent_record=parent_record,
            variants=(
                ConformerVariantInput.from_structure(
                    parent_uuid=parent_record.uuid,
                    microspecies_uuid=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
                    microspecies_id="../escape__ms01",
                    formal_charge=0,
                    stereoisomer_uuid=UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
                    stereoisomer_id="../escape__ms01__st01",
                    molecule=molecule,
                ),
            ),
        )
