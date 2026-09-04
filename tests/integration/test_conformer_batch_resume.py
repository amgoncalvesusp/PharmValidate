from __future__ import annotations

import math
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
    ConformerBatchExportBackendError,
    ConformerBatchParent,
    ConformerBatchShardValidationError,
    ConformerManifestRow,
    ConformerVariantInput,
)
from pharmvalidate.jobs.workers import run_conformer_batch, run_conformer_batch_job
from pharmvalidate.projects import checkpoints as checkpoint_module


def _batch_config(*, max_conformers: int = 4, write_mol2: bool = False) -> ConformerBatchConfig:
    return ConformerBatchConfig(
        conformer_config=ConformerGenerationConfig(
            master_seed=17,
            max_conformers=max_conformers,
            prune_rms_threshold=0.1,
            minimization="none",
        ),
        write_manifest_xlsx=True,
        write_mol2=write_mol2,
    )


def _build_variant(
    *,
    parent_uuid: UUID,
    microspecies_uuid: UUID,
    microspecies_id: str,
    microspecies_index: int,
    formal_charge: int,
    stereoisomer_uuid: UUID,
    stereoisomer_id: str,
    stereoisomer_index: int,
    molecule: Chem.Mol,
) -> ConformerVariantInput:
    return ConformerVariantInput.from_structure(
        parent_uuid=parent_uuid,
        microspecies_uuid=microspecies_uuid,
        microspecies_id=microspecies_id,
        microspecies_index=microspecies_index,
        formal_charge=formal_charge,
        stereoisomer_uuid=stereoisomer_uuid,
        stereoisomer_id=stereoisomer_id,
        stereoisomer_index=stereoisomer_index,
        molecule=molecule,
    )


def _build_parent(index: int, smiles: str, *, user_id: str | None = None) -> ConformerBatchParent:
    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert molecule is not None

    parent_uuid = UUID(f"00000000-0000-4000-8000-{index:012d}")
    microspecies_uuid = UUID(f"10000000-0000-4000-8000-{index:012d}")
    stereoisomer_uuid = UUID(f"20000000-0000-4000-8000-{index:012d}")

    parent_record = MoleculeRecord(
        uuid=parent_uuid,
        user_id=user_id or f"MOL{index:02d}",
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
        microspecies_index=1,
        formal_charge=sum(atom.GetFormalCharge() for atom in molecule.GetAtoms()),
        stereoisomer_uuid=stereoisomer_uuid,
        stereoisomer_id=f"MOL{index:02d}__ms01__st01",
        stereoisomer_index=1,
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


def _rewrite_first_shard_record_property(
    shard_path: Path,
    *,
    property_name: str,
    property_value: str,
) -> None:
    supplier = Chem.SDMolSupplier(str(shard_path), removeHs=False)
    molecules = [molecule for molecule in supplier if molecule is not None]
    assert molecules
    molecules[0].SetProp(property_name, property_value)

    writer = Chem.SDWriter(str(shard_path))
    for molecule in molecules:
        writer.write(molecule)
    writer.close()


def _rewrite_shard_records(shard_path: Path, molecules: list[Chem.Mol]) -> None:
    writer = Chem.SDWriter(str(shard_path))
    for molecule in molecules:
        writer.write(molecule)
    writer.close()


def test_job_runner_adapter_reports_real_progress_and_observes_cancellation(
    tmp_path: Path,
) -> None:
    token = CancellationToken()
    token.cancel()
    progress_events: list[dict[str, object]] = []

    def _capture_progress(**payload: object) -> None:
        progress_events.append(payload)

    result = run_conformer_batch_job(
        token,
        _capture_progress,
        (_build_parent(1, "CCO"),),
        _batch_config(max_conformers=1),
        tmp_path / "batch",
        tmp_path / "checkpoint.json",
    )

    assert result.cancelled is True
    assert result.completed_parent_count == 0
    assert [event["completed_units"] for event in progress_events] == [0, 0]
    assert progress_events[-1]["current_entity_id"] == "MOL01"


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


def test_resume_rejects_legacy_checkpoint_without_shard_evidence(tmp_path: Path) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"

    run_conformer_batch(
        records=records[:1],
        config=_batch_config(),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    checkpoint_path.write_text(
        """
        {
          "schema_version": 1,
          "seed_rule_version": "parent-seed-v1",
          "input_sha256": "legacy",
          "config_sha256": "legacy",
          "completed_parent_uuids": ["00000000-0000-4000-8000-000000000001"]
        }
        """.strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConformerBatchCheckpointMismatchError):
        run_conformer_batch(
            records=records[:1],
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


def test_resume_rejects_valid_but_swapped_completed_shards(tmp_path: Path) -> None:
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

    first_shard = output_dir / "shards" / f"{records[0].parent_record.uuid}.sdf"
    second_shard = output_dir / "shards" / f"{records[1].parent_record.uuid}.sdf"
    first_bytes = first_shard.read_bytes()
    second_bytes = second_shard.read_bytes()
    first_shard.write_bytes(second_bytes)
    second_shard.write_bytes(first_bytes)

    with pytest.raises(ConformerBatchShardValidationError):
        run_conformer_batch(
            records=records[:2],
            config=_batch_config(),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )


def test_resume_rejects_truncated_same_parent_completed_shard(tmp_path: Path) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"

    run_conformer_batch(
        records=records[:1],
        config=_batch_config(max_conformers=3),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    shard_path = output_dir / "shards" / f"{records[0].parent_record.uuid}.sdf"
    molecules = _read_sdf_records(shard_path)
    assert len(molecules) >= 2
    _rewrite_shard_records(shard_path, molecules[:-1])

    with pytest.raises(ConformerBatchShardValidationError):
        run_conformer_batch(
            records=records[:1],
            config=_batch_config(max_conformers=3),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )


def test_resume_rejects_reordered_same_parent_completed_shard(tmp_path: Path) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"

    run_conformer_batch(
        records=records[:1],
        config=_batch_config(max_conformers=3),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    shard_path = output_dir / "shards" / f"{records[0].parent_record.uuid}.sdf"
    molecules = _read_sdf_records(shard_path)
    assert len(molecules) >= 2
    _rewrite_shard_records(shard_path, list(reversed(molecules)))

    with pytest.raises(ConformerBatchShardValidationError):
        run_conformer_batch(
            records=records[:1],
            config=_batch_config(max_conformers=3),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )


def test_resume_rejects_same_parent_completed_shard_with_modified_content(tmp_path: Path) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"

    run_conformer_batch(
        records=records[:1],
        config=_batch_config(max_conformers=3),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    shard_path = output_dir / "shards" / f"{records[0].parent_record.uuid}.sdf"
    molecules = _read_sdf_records(shard_path)
    assert molecules
    molecules[0].SetProp("MINIMIZER", "tampered")
    _rewrite_shard_records(shard_path, molecules)

    with pytest.raises(ConformerBatchShardValidationError):
        run_conformer_batch(
            records=records[:1],
            config=_batch_config(max_conformers=3),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )


def test_unsupported_mol2_export_fails_before_creating_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"
    monkeypatch.setattr(Chem, "MolToMol2Block", None, raising=False)

    with pytest.raises(ConformerBatchExportBackendError):
        run_conformer_batch(
            records=_build_records()[:1],
            config=_batch_config(write_mol2=True),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )

    assert output_dir.exists() is False
    assert checkpoint_path.exists() is False


def test_manifest_row_rejects_non_finite_optional_energy_values() -> None:
    for invalid_value in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            ConformerManifestRow(
                ensemble_record_index=1,
                parent_uuid=UUID("00000000-0000-4000-8000-000000000001"),
                parent_id="MOL01",
                microspecies_uuid=UUID("10000000-0000-4000-8000-000000000001"),
                microspecies_id="MOL01__ms01",
                stereoisomer_uuid=UUID("20000000-0000-4000-8000-000000000001"),
                stereoisomer_id="MOL01__ms01__st01",
                conformer_uuid=UUID("30000000-0000-4000-8000-000000000001"),
                conformer_id="MOL01__ms01__st01__conf0001",
                coordinates_locator="shards/00000000-0000-4000-8000-000000000001.sdf#record=1",
                energy_kcal_mol=invalid_value,
                delta_energy_kcal_mol=0.0,
                minimizer="none",
                seed=1,
            )

        with pytest.raises(ValueError, match="finite"):
            ConformerManifestRow(
                ensemble_record_index=1,
                parent_uuid=UUID("00000000-0000-4000-8000-000000000001"),
                parent_id="MOL01",
                microspecies_uuid=UUID("10000000-0000-4000-8000-000000000001"),
                microspecies_id="MOL01__ms01",
                stereoisomer_uuid=UUID("20000000-0000-4000-8000-000000000001"),
                stereoisomer_id="MOL01__ms01__st01",
                conformer_uuid=UUID("30000000-0000-4000-8000-000000000001"),
                conformer_id="MOL01__ms01__st01__conf0001",
                coordinates_locator="shards/00000000-0000-4000-8000-000000000001.sdf#record=1",
                energy_kcal_mol=0.0,
                delta_energy_kcal_mol=invalid_value,
                minimizer="none",
                seed=1,
            )


def test_resume_rejects_non_finite_energy_metadata_in_completed_shard(tmp_path: Path) -> None:
    records = _build_records()
    output_dir = tmp_path / "batch"
    checkpoint_path = tmp_path / "checkpoint.json"

    run_conformer_batch(
        records=records[:1],
        config=_batch_config(),
        output_dir=output_dir,
        checkpoint=checkpoint_path,
        cancellation_token=CancellationToken(),
    )

    shard_path = output_dir / "shards" / f"{records[0].parent_record.uuid}.sdf"
    _rewrite_first_shard_record_property(
        shard_path,
        property_name="ENERGY_KCAL_MOL",
        property_value=str(math.nan),
    )

    with pytest.raises(ConformerBatchShardValidationError):
        run_conformer_batch(
            records=records[:1],
            config=_batch_config(),
            output_dir=output_dir,
            checkpoint=checkpoint_path,
            cancellation_token=CancellationToken(),
        )


def test_batch_uses_canonical_indices_not_upstream_variant_ids(tmp_path: Path) -> None:
    parent_uuid = UUID("90000000-0000-4000-8000-000000000001")
    parent_record = MoleculeRecord(
        uuid=parent_uuid,
        user_id="Mol 01!",
        canonical_smiles="CCO",
        original_smiles="CCO",
        isomeric_smiles="CCO",
    )
    molecule = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert molecule is not None
    charge = sum(atom.GetFormalCharge() for atom in molecule.GetAtoms())

    parent = ConformerBatchParent(
        parent_record=parent_record,
        variants=(
            _build_variant(
                parent_uuid=parent_uuid,
                microspecies_uuid=UUID("91000000-0000-4000-8000-000000000001"),
                microspecies_id="duplicate upstream id",
                microspecies_index=2,
                formal_charge=charge,
                stereoisomer_uuid=UUID("92000000-0000-4000-8000-000000000001"),
                stereoisomer_id="same weird id",
                stereoisomer_index=1,
                molecule=molecule,
            ),
            _build_variant(
                parent_uuid=parent_uuid,
                microspecies_uuid=UUID("91000000-0000-4000-8000-000000000003"),
                microspecies_id="duplicate upstream id",
                microspecies_index=1,
                formal_charge=charge,
                stereoisomer_uuid=UUID("92000000-0000-4000-8000-000000000002"),
                stereoisomer_id="same weird id",
                stereoisomer_index=2,
                molecule=molecule,
            ),
            _build_variant(
                parent_uuid=parent_uuid,
                microspecies_uuid=UUID("91000000-0000-4000-8000-000000000003"),
                microspecies_id="duplicate upstream id",
                microspecies_index=1,
                formal_charge=charge,
                stereoisomer_uuid=UUID("92000000-0000-4000-8000-000000000003"),
                stereoisomer_id="same weird id",
                stereoisomer_index=1,
                molecule=molecule,
            ),
        ),
    )

    result = run_conformer_batch(
        records=(parent,),
        config=_batch_config(max_conformers=1),
        output_dir=tmp_path / "canonical",
        checkpoint=tmp_path / "canonical-checkpoint.json",
        cancellation_token=CancellationToken(),
    )

    manifest = _manifest(Path(result.manifest_parquet_path))
    assert manifest["parent_id"].tolist() == ["Mol_01"] * 3
    assert manifest["microspecies_id"].tolist() == [
        "Mol_01__ms01",
        "Mol_01__ms01",
        "Mol_01__ms02",
    ]
    assert manifest["stereoisomer_id"].tolist() == [
        "Mol_01__ms01__st01",
        "Mol_01__ms01__st02",
        "Mol_01__ms02__st01",
    ]
    assert manifest["conformer_id"].tolist() == [
        "Mol_01__ms01__st01__conf0001",
        "Mol_01__ms01__st02__conf0001",
        "Mol_01__ms02__st01__conf0001",
    ]
    assert manifest["coordinates_locator"].tolist() == [
        f"shards/{parent_uuid}.sdf#record=1",
        f"shards/{parent_uuid}.sdf#record=2",
        f"shards/{parent_uuid}.sdf#record=3",
    ]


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
                    microspecies_index=1,
                    formal_charge=0,
                    stereoisomer_uuid=UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
                    stereoisomer_id="../escape__ms01__st01",
                    stereoisomer_index=1,
                    molecule=molecule,
                ),
            ),
        )
