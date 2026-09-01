from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import cast
from uuid import UUID, uuid5

import pandas as pd
from openpyxl import Workbook
from rdkit import Chem
from rdkit.Chem.rdchem import Mol

from pharmvalidate.chemistry.conformers import RDKIT_SEED_MAX, generate_conformers
from pharmvalidate.domain.molecules import ConformerRecord
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.jobs.models import (
    CONFORMER_BATCH_SEED_RULE_VERSION,
    RISKY_FORMULA_PREFIXES,
    ConformerBatchCheckpoint,
    ConformerBatchConfig,
    ConformerBatchIOError,
    ConformerBatchParent,
    ConformerBatchResult,
    ConformerBatchShardValidationError,
    ConformerManifestRow,
    require_safe_relative_locator,
)
from pharmvalidate.projects import checkpoints as checkpoint_module

_CONFORMER_UUID_NAMESPACE = UUID("8f10f1cb-b7dd-41af-8b43-e83acbdf7827")
_ENSEMBLE_FILENAME = "conformers.sdf"
_MANIFEST_PARQUET_FILENAME = "conformers_manifest.parquet"
_MANIFEST_XLSX_FILENAME = "conformers_manifest.xlsx"
_MOL2_FILENAME = "conformers.mol2"
_SHARD_DIRNAME = "shards"
_REQUIRED_SDF_PROPERTIES = (
    "PARENT_UUID",
    "PARENT_ID",
    "MICROSPECIES_UUID",
    "MICROSPECIES_ID",
    "STEREOISOMER_UUID",
    "STEREOISOMER_ID",
    "CONFORMER_UUID",
    "CONFORMER_ID",
    "COORDINATES_LOCATOR",
    "SEED",
    "MINIMIZER",
)
_MANIFEST_COLUMNS = (
    "ensemble_record_index",
    "parent_uuid",
    "parent_id",
    "microspecies_uuid",
    "microspecies_id",
    "stereoisomer_uuid",
    "stereoisomer_id",
    "conformer_uuid",
    "conformer_id",
    "coordinates_locator",
    "energy_kcal_mol",
    "delta_energy_kcal_mol",
    "minimizer",
    "seed",
)


def run_conformer_batch(
    records: tuple[ConformerBatchParent, ...] | list[ConformerBatchParent],
    config: ConformerBatchConfig,
    output_dir: Path | str,
    checkpoint: Path | str,
    cancellation_token: CancellationToken,
) -> ConformerBatchResult:
    record_list = _normalize_records(records)
    output_root = Path(output_dir).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    checkpoint_path = Path(checkpoint).resolve()

    checkpoint_state = checkpoint_module.build_conformer_batch_checkpoint(
        records=record_list,
        config=config,
        completed_parent_uuids=(),
    )
    if checkpoint_path.exists():
        checkpoint_state = checkpoint_module.read_conformer_batch_checkpoint(checkpoint_path)
        checkpoint_module.ensure_checkpoint_matches_inputs(
            checkpoint_state,
            records=record_list,
            config=config,
        )
        _validate_completed_shards(record_list, checkpoint_state, output_root)

    total_conformer_count = _rebuild_derived_artifacts(
        record_list,
        checkpoint_state,
        output_root,
        config,
    )
    completed_set = set(checkpoint_state.completed_parent_uuids)
    generated_parent_count = 0

    for parent in record_list:
        if parent.parent_record.uuid in completed_set:
            continue
        if cancellation_token.is_cancelled:
            break

        _write_parent_shard(parent, config, output_root)
        checkpoint_state = checkpoint_module.build_conformer_batch_checkpoint(
            records=record_list,
            config=config,
            completed_parent_uuids=(
                checkpoint_state.completed_parent_uuids + (parent.parent_record.uuid,)
            ),
        )
        checkpoint_module.write_conformer_batch_checkpoint(checkpoint_path, checkpoint_state)
        total_conformer_count = _rebuild_derived_artifacts(
            record_list,
            checkpoint_state,
            output_root,
            config,
        )
        completed_set.add(parent.parent_record.uuid)
        generated_parent_count += 1

    return ConformerBatchResult(
        output_dir=str(output_root),
        checkpoint_path=str(checkpoint_path),
        ensemble_sdf_path=str(_output_path(output_root, _ENSEMBLE_FILENAME)),
        manifest_parquet_path=str(_output_path(output_root, _MANIFEST_PARQUET_FILENAME)),
        manifest_xlsx_path=(
            str(_output_path(output_root, _MANIFEST_XLSX_FILENAME))
            if config.write_manifest_xlsx
            else None
        ),
        mol2_path=str(_output_path(output_root, _MOL2_FILENAME)) if config.write_mol2 else None,
        completed_parent_uuids=checkpoint_state.completed_parent_uuids,
        completed_parent_count=len(checkpoint_state.completed_parent_uuids),
        generated_parent_count=generated_parent_count,
        total_conformer_count=total_conformer_count,
        cancelled=(
            cancellation_token.is_cancelled
            and len(checkpoint_state.completed_parent_uuids) < len(record_list)
        ),
    )


def _normalize_records(
    records: tuple[ConformerBatchParent, ...] | list[ConformerBatchParent],
) -> tuple[ConformerBatchParent, ...]:
    normalized = tuple(records)
    seen_parent_uuids: set[UUID] = set()
    for parent in normalized:
        if parent.parent_record.uuid in seen_parent_uuids:
            raise ValueError("Parent UUIDs must be unique within one conformer batch.")
        seen_parent_uuids.add(parent.parent_record.uuid)
    return normalized


def _validate_completed_shards(
    records: tuple[ConformerBatchParent, ...],
    checkpoint_state: ConformerBatchCheckpoint,
    output_root: Path,
) -> None:
    known_parent_uuids = {parent.parent_record.uuid for parent in records}
    for parent_uuid in checkpoint_state.completed_parent_uuids:
        if parent_uuid not in known_parent_uuids:
            raise ConformerBatchShardValidationError(
                "Checkpoint references a parent UUID that is not present in the current batch.",
                details={"parent_uuid": str(parent_uuid)},
            )
        _read_validated_shard(_shard_path(output_root, parent_uuid))


def _write_parent_shard(
    parent: ConformerBatchParent,
    config: ConformerBatchConfig,
    output_root: Path,
) -> None:
    shard_path = _shard_path(output_root, parent.parent_record.uuid)
    shard_path.parent.mkdir(parents=True, exist_ok=True)
    records = _build_parent_records(parent, config)
    if not records:
        raise ConformerBatchShardValidationError(
            f"Parent '{parent.parent_record.user_id}' did not produce any conformers.",
            details={"parent_uuid": str(parent.parent_record.uuid)},
        )

    with tempfile.NamedTemporaryFile(
        mode="w+b",
        delete=False,
        dir=shard_path.parent,
        prefix=f".{shard_path.stem}_",
        suffix=shard_path.suffix,
    ) as handle:
        temp_path = Path(handle.name)

    try:
        writer = Chem.SDWriter(str(temp_path))
        for record in records:
            writer.write(record)
        writer.close()
        _fsync_file(temp_path)
        _read_validated_shard(temp_path)
        temp_path.replace(shard_path)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise ConformerBatchIOError(
            f"Failed to write shard '{shard_path}'.",
            details={"path": str(shard_path), "operation": "write_shard"},
        ) from exc
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def _build_parent_records(parent: ConformerBatchParent, config: ConformerBatchConfig) -> list[Mol]:
    seed = _derive_parent_seed(config.conformer_config.master_seed, parent.parent_record.uuid)
    parent_config = config.conformer_config.model_copy(update={"master_seed": seed})
    shard_record_index = 0
    records: list[Mol] = []

    for variant in parent.variants:
        base_molecule = _load_variant_molecule(variant.structure_block)
        result = generate_conformers(base_molecule, parent_config)
        ensemble = result.molecule
        if ensemble is None:
            raise ConformerBatchShardValidationError(
                "Conformer generation returned no ensemble molecule.",
                details={"parent_uuid": str(parent.parent_record.uuid)},
            )

        energies = result.energy_kcal_mol or ()
        deltas = result.delta_energy_kcal_mol or ()
        for conformer_index, conformer_id in enumerate(result.conformer_ids, start=1):
            shard_record_index += 1
            user_conformer_id = f"{variant.stereoisomer_record.user_id}__conf{conformer_index:04d}"
            conformer_uuid = uuid5(
                _CONFORMER_UUID_NAMESPACE,
                f"{variant.stereoisomer_record.uuid}:{conformer_index}",
            )
            coordinates_locator = (
                f"{_SHARD_DIRNAME}/{parent.parent_record.uuid}.sdf#record={shard_record_index}"
            )
            conformer_record = ConformerRecord(
                uuid=conformer_uuid,
                parent_uuid=variant.stereoisomer_record.uuid,
                user_id=user_conformer_id,
                coordinates_locator=coordinates_locator,
                energy_kcal_mol=(energies[conformer_index - 1] if energies else None),
                delta_energy_kcal_mol=(deltas[conformer_index - 1] if deltas else None),
                generator={
                    "engine": "rdkit",
                    "minimizer": result.minimization_method or "none",
                    "seed": seed,
                    "seed_rule_version": CONFORMER_BATCH_SEED_RULE_VERSION,
                },
                metadata={"parent_uuid": str(parent.parent_record.uuid)},
            )
            records.append(
                _build_sdf_record(
                    ensemble=ensemble,
                    conformer_id=conformer_id,
                    parent=parent,
                    variant=variant,
                    conformer_record=conformer_record,
                    minimizer=result.minimization_method or "none",
                    seed=seed,
                )
            )

    return records


def _build_sdf_record(
    *,
    ensemble: Mol,
    conformer_id: int,
    parent: ConformerBatchParent,
    variant,
    conformer_record: ConformerRecord,
    minimizer: str,
    seed: int,
) -> Mol:
    molecule = Chem.Mol(ensemble)
    molecule.RemoveAllConformers()
    molecule.AddConformer(Chem.Conformer(ensemble.GetConformer(conformer_id)), assignId=True)
    molecule.SetProp("PARENT_UUID", str(parent.parent_record.uuid))
    molecule.SetProp("PARENT_ID", parent.parent_record.user_id)
    molecule.SetProp("MICROSPECIES_UUID", str(variant.microspecies_record.uuid))
    molecule.SetProp("MICROSPECIES_ID", variant.microspecies_record.user_id)
    molecule.SetProp("STEREOISOMER_UUID", str(variant.stereoisomer_record.uuid))
    molecule.SetProp("STEREOISOMER_ID", variant.stereoisomer_record.user_id)
    molecule.SetProp("CONFORMER_UUID", str(conformer_record.uuid))
    molecule.SetProp("CONFORMER_ID", conformer_record.user_id)
    molecule.SetProp("COORDINATES_LOCATOR", conformer_record.coordinates_locator)
    molecule.SetProp("SEED", str(seed))
    molecule.SetProp("MINIMIZER", minimizer)
    if conformer_record.energy_kcal_mol is not None:
        molecule.SetProp("ENERGY_KCAL_MOL", str(conformer_record.energy_kcal_mol))
    if conformer_record.delta_energy_kcal_mol is not None:
        molecule.SetProp("DELTA_ENERGY_KCAL_MOL", str(conformer_record.delta_energy_kcal_mol))
    return molecule


def _load_variant_molecule(structure_block: str) -> Mol:
    molecule = Chem.MolFromMolBlock(structure_block, removeHs=False, sanitize=True)
    if molecule is None:
        raise ConformerBatchShardValidationError(
            "Could not reconstruct RDKit molecule from structure block."
        )
    return molecule


def _derive_parent_seed(master_seed: int, parent_uuid: UUID) -> int:
    digest = uuid5(parent_uuid, f"{master_seed}:{CONFORMER_BATCH_SEED_RULE_VERSION}").int
    return int(digest % RDKIT_SEED_MAX) + 1


def _rebuild_derived_artifacts(
    records: tuple[ConformerBatchParent, ...],
    checkpoint_state: ConformerBatchCheckpoint,
    output_root: Path,
    config: ConformerBatchConfig,
) -> int:
    completed = set(checkpoint_state.completed_parent_uuids)
    manifest_rows: list[ConformerManifestRow] = []
    ensemble_chunks: list[str] = []
    mol2_chunks: list[str] = []

    for parent in records:
        if parent.parent_record.uuid not in completed:
            continue
        shard_path = _shard_path(output_root, parent.parent_record.uuid)
        molecules = _read_validated_shard(shard_path)
        ensemble_chunks.append(_read_text_file(shard_path))
        for molecule in molecules:
            manifest_rows.append(
                _manifest_row_from_molecule(
                    molecule,
                    ensemble_record_index=len(manifest_rows) + 1,
                )
            )
            if config.write_mol2:
                mol2_chunks.append(_mol_to_mol2_block(molecule))

    checkpoint_module.atomic_write_bytes(
        _output_path(output_root, _ENSEMBLE_FILENAME),
        "".join(ensemble_chunks).encode("utf-8"),
    )
    _write_manifest_parquet(_output_path(output_root, _MANIFEST_PARQUET_FILENAME), manifest_rows)
    if config.write_manifest_xlsx:
        _write_manifest_xlsx(_output_path(output_root, _MANIFEST_XLSX_FILENAME), manifest_rows)
    if config.write_mol2:
        checkpoint_module.atomic_write_bytes(
            _output_path(output_root, _MOL2_FILENAME),
            "".join(mol2_chunks).encode("utf-8"),
        )
    return len(manifest_rows)


def _manifest_row_from_molecule(
    molecule: Mol,
    *,
    ensemble_record_index: int,
) -> ConformerManifestRow:
    for property_name in _REQUIRED_SDF_PROPERTIES:
        if not molecule.HasProp(property_name):
            raise ConformerBatchShardValidationError(
                f"Shard record is missing required property '{property_name}'.",
                details={"property": property_name},
            )

    def _optional_float(property_name: str) -> float | None:
        if not molecule.HasProp(property_name):
            return None
        value = molecule.GetProp(property_name).strip()
        if not value:
            return None
        try:
            return float(value)
        except ValueError as exc:
            raise ConformerBatchShardValidationError(
                f"Shard record contains an invalid float in '{property_name}'.",
                details={"property": property_name, "value": value},
            ) from exc

    try:
        return ConformerManifestRow(
            ensemble_record_index=ensemble_record_index,
            parent_uuid=UUID(molecule.GetProp("PARENT_UUID")),
            parent_id=molecule.GetProp("PARENT_ID"),
            microspecies_uuid=UUID(molecule.GetProp("MICROSPECIES_UUID")),
            microspecies_id=molecule.GetProp("MICROSPECIES_ID"),
            stereoisomer_uuid=UUID(molecule.GetProp("STEREOISOMER_UUID")),
            stereoisomer_id=molecule.GetProp("STEREOISOMER_ID"),
            conformer_uuid=UUID(molecule.GetProp("CONFORMER_UUID")),
            conformer_id=molecule.GetProp("CONFORMER_ID"),
            coordinates_locator=molecule.GetProp("COORDINATES_LOCATOR"),
            energy_kcal_mol=_optional_float("ENERGY_KCAL_MOL"),
            delta_energy_kcal_mol=_optional_float("DELTA_ENERGY_KCAL_MOL"),
            minimizer=molecule.GetProp("MINIMIZER"),
            seed=int(molecule.GetProp("SEED")),
        )
    except ValueError as exc:
        raise ConformerBatchShardValidationError(
            "Shard record metadata is invalid.",
            details={"record_name": molecule.GetProp("_Name") if molecule.HasProp("_Name") else ""},
        ) from exc


def _read_validated_shard(path: Path) -> list[Mol]:
    shard_path = path.resolve()
    if not shard_path.exists():
        raise ConformerBatchShardValidationError(
            f"Completed shard '{shard_path}' is missing.",
            details={"path": str(shard_path)},
        )
    supplier = Chem.SDMolSupplier(str(shard_path), removeHs=False)
    molecules = list(supplier)
    if not molecules or any(molecule is None for molecule in molecules):
        raise ConformerBatchShardValidationError(
            f"Completed shard '{shard_path}' is corrupt or unreadable.",
            details={"path": str(shard_path)},
        )
    validated: list[Mol] = []
    for molecule in molecules:
        assert molecule is not None
        _manifest_row_from_molecule(molecule, ensemble_record_index=1)
        validated.append(molecule)
    return validated


def _write_manifest_parquet(path: Path, rows: list[ConformerManifestRow]) -> None:
    column_names = pd.Index(cast(tuple[str, ...], _MANIFEST_COLUMNS))
    frame = pd.DataFrame([row.model_dump(mode="json") for row in rows], columns=column_names)
    with tempfile.NamedTemporaryFile(
        mode="w+b",
        delete=False,
        dir=path.parent,
        prefix=f".{path.stem}_",
        suffix=path.suffix,
    ) as handle:
        temp_path = Path(handle.name)

    try:
        frame.to_parquet(temp_path, index=False)
        _fsync_file(temp_path)
        temp_path.replace(path)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise ConformerBatchIOError(
            f"Failed to write manifest '{path}'.",
            details={"path": str(path), "operation": "write_parquet"},
        ) from exc
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def _write_manifest_xlsx(path: Path, rows: list[ConformerManifestRow]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    if sheet is None:
        raise ConformerBatchIOError("Workbook did not create a manifest worksheet.")
    sheet.title = "Manifest"
    sheet.append(list(_MANIFEST_COLUMNS))
    for row in rows:
        payload = row.model_dump(mode="json")
        sheet.append([_sanitize_spreadsheet_cell(payload[column]) for column in _MANIFEST_COLUMNS])

    with tempfile.NamedTemporaryFile(
        mode="w+b",
        delete=False,
        dir=path.parent,
        prefix=f".{path.stem}_",
        suffix=path.suffix,
    ) as handle:
        temp_path = Path(handle.name)

    try:
        workbook.save(temp_path)
        _fsync_file(temp_path)
        temp_path.replace(path)
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise ConformerBatchIOError(
            f"Failed to write XLSX manifest '{path}'.",
            details={"path": str(path), "operation": "write_xlsx"},
        ) from exc
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def _sanitize_spreadsheet_cell(value: object) -> object:
    if isinstance(value, str) and value.startswith(RISKY_FORMULA_PREFIXES):
        return f"'{value}"
    return value


def _mol_to_mol2_block(molecule: Mol) -> str:
    mol_to_mol2_block = getattr(Chem, "MolToMol2Block", None)
    if mol_to_mol2_block is None:
        raise ConformerBatchIOError("This RDKit build does not provide MOL2 export support.")
    return str(mol_to_mol2_block(molecule))


def _fsync_file(path: Path) -> None:
    with path.open("r+b") as handle:
        handle.flush()
        os.fsync(handle.fileno())


def _read_text_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConformerBatchIOError(
            f"Failed to read shard '{path}'.",
            details={"path": str(path), "operation": "read_text"},
        ) from exc


def _output_path(output_root: Path, filename: str) -> Path:
    require_safe_relative_locator(filename, field_name="filename")
    path = (output_root / filename).resolve()
    if output_root not in path.parents and path != output_root:
        raise ConformerBatchIOError(
            f"Output path '{path}' escapes the configured output directory.",
            details={"path": str(path), "output_dir": str(output_root)},
        )
    return path


def _shard_path(output_root: Path, parent_uuid: UUID) -> Path:
    return _output_path(output_root, f"{_SHARD_DIRNAME}/{parent_uuid}.sdf")


__all__ = ["run_conformer_batch"]
