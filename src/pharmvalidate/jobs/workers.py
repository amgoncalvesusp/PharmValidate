from __future__ import annotations

import math
import os
import shutil
import tempfile
from collections import defaultdict
from collections.abc import Callable
from contextlib import ExitStack
from hashlib import sha256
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
from pharmvalidate.jobs.ensemble_rebuild import atomic_binary_writer
from pharmvalidate.jobs.models import (
    CONFORMER_BATCH_SEED_RULE_VERSION,
    RISKY_FORMULA_PREFIXES,
    ConformerBatchCheckpoint,
    ConformerBatchConfig,
    ConformerBatchExportBackendError,
    ConformerBatchIOError,
    ConformerBatchParent,
    ConformerBatchResult,
    ConformerBatchShardValidationError,
    ConformerManifestRow,
    ConformerShardEvidence,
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
ProgressCallback = Callable[..., None]


def run_conformer_batch_job(
    cancellation_token: CancellationToken,
    emit_progress: ProgressCallback,
    records: tuple[ConformerBatchParent, ...] | list[ConformerBatchParent],
    config: ConformerBatchConfig,
    output_dir: Path | str,
    checkpoint: Path | str,
) -> ConformerBatchResult:
    """Adapt the conformer worker to the picklable JobManager runner protocol."""
    return run_conformer_batch(
        records,
        config,
        output_dir,
        checkpoint,
        cancellation_token,
        emit_progress,
    )


def run_conformer_batch(
    records: tuple[ConformerBatchParent, ...] | list[ConformerBatchParent],
    config: ConformerBatchConfig,
    output_dir: Path | str,
    checkpoint: Path | str,
    cancellation_token: CancellationToken,
    progress_callback: ProgressCallback | None = None,
) -> ConformerBatchResult:
    record_list = _normalize_records(records)
    _preflight_export_backends(config)
    output_root = Path(output_dir).resolve()
    checkpoint_path = Path(checkpoint).resolve()

    checkpoint_state = checkpoint_module.build_conformer_batch_checkpoint(
        records=record_list,
        config=config,
        completed_parent_uuids=(),
        shard_evidence={},
    )
    if checkpoint_path.exists():
        checkpoint_state = checkpoint_module.read_conformer_batch_checkpoint(checkpoint_path)
        checkpoint_module.ensure_checkpoint_matches_inputs(
            checkpoint_state,
            records=record_list,
            config=config,
        )
        _validate_completed_shards(
            record_list,
            checkpoint_state,
            output_root,
            master_seed=config.conformer_config.master_seed,
        )

    output_root.mkdir(parents=True, exist_ok=True)
    total_conformer_count = _rebuild_derived_artifacts(
        record_list,
        checkpoint_state,
        output_root,
        config,
    )
    completed_set = set(checkpoint_state.completed_parent_uuids)
    generated_parent_count = 0
    _emit_progress(
        progress_callback,
        completed_units=len(checkpoint_state.completed_parent_uuids),
        total_units=len(record_list),
        message="Conformer batch ready.",
        current_entity_id=None,
    )

    for parent in record_list:
        if parent.parent_record.uuid in completed_set:
            continue
        if cancellation_token.is_cancelled:
            _emit_progress(
                progress_callback,
                completed_units=len(checkpoint_state.completed_parent_uuids),
                total_units=len(record_list),
                message="Conformer batch cancellation requested.",
                current_entity_id=parent.canonical_parent_id,
            )
            break

        parent_evidence = _write_parent_shard(parent, config, output_root)
        checkpoint_state = checkpoint_module.build_conformer_batch_checkpoint(
            records=record_list,
            config=config,
            completed_parent_uuids=(
                checkpoint_state.completed_parent_uuids + (parent.parent_record.uuid,)
            ),
            shard_evidence={
                **dict(checkpoint_state.shard_evidence),
                str(parent.parent_record.uuid): parent_evidence,
            },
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
        _emit_progress(
            progress_callback,
            completed_units=len(checkpoint_state.completed_parent_uuids),
            total_units=len(record_list),
            message="Generated parent conformers.",
            current_entity_id=parent.canonical_parent_id,
        )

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


def _emit_progress(
    callback: ProgressCallback | None,
    *,
    completed_units: int,
    total_units: int | None,
    message: str,
    current_entity_id: str | None,
) -> None:
    if callback is None:
        return
    callback(
        completed_units=completed_units,
        total_units=total_units,
        message=message,
        current_entity_id=current_entity_id,
    )


def _normalize_records(
    records: tuple[ConformerBatchParent, ...] | list[ConformerBatchParent],
) -> tuple[ConformerBatchParent, ...]:
    normalized = tuple(records)
    seen_parent_uuids: set[UUID] = set()
    seen_parent_ids: set[str] = set()
    for parent in normalized:
        if parent.parent_record.uuid in seen_parent_uuids:
            raise ValueError("Parent UUIDs must be unique within one conformer batch.")
        if parent.canonical_parent_id in seen_parent_ids:
            raise ValueError("Canonical parent IDs must be unique within one conformer batch.")
        seen_parent_uuids.add(parent.parent_record.uuid)
        seen_parent_ids.add(parent.canonical_parent_id)
    return normalized


def _preflight_export_backends(config: ConformerBatchConfig) -> None:
    if config.write_mol2 and not callable(getattr(Chem, "MolToMol2Block", None)):
        raise ConformerBatchExportBackendError(
            "This RDKit build does not provide MOL2 export support.",
            details={"export_format": "mol2"},
        )


def _validate_completed_shards(
    records: tuple[ConformerBatchParent, ...],
    checkpoint_state: ConformerBatchCheckpoint,
    output_root: Path,
    *,
    master_seed: int,
) -> None:
    expected_parents = {parent.parent_record.uuid: parent for parent in records}
    for parent_uuid in checkpoint_state.completed_parent_uuids:
        expected_parent = expected_parents.get(parent_uuid)
        if expected_parent is None:
            raise ConformerBatchShardValidationError(
                "Checkpoint references a parent UUID that is not present in the current batch.",
                details={"parent_uuid": str(parent_uuid)},
            )
        _read_validated_shard(
            _shard_path(output_root, parent_uuid),
            expected_parent=expected_parent,
            master_seed=master_seed,
            expected_shard_path=None,
            expected_evidence=checkpoint_state.shard_evidence.get(str(parent_uuid)),
        )


def _write_parent_shard(
    parent: ConformerBatchParent,
    config: ConformerBatchConfig,
    output_root: Path,
) -> ConformerShardEvidence:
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
        _read_validated_shard(
            temp_path,
            expected_parent=parent,
            master_seed=config.conformer_config.master_seed,
            expected_shard_path=shard_path,
            expected_evidence=None,
        )
        temp_path.replace(shard_path)
        return _build_shard_evidence(
            shard_path,
            expected_parent=parent,
            master_seed=config.conformer_config.master_seed,
        )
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
    parent_prefix = parent.canonical_parent_id

    for variant in _sorted_variants(parent):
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
            canonical_stereoisomer_id = variant.canonical_stereoisomer_id(parent_prefix)
            user_conformer_id = f"{canonical_stereoisomer_id}__conf{conformer_index:04d}"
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
                    parent_prefix=parent_prefix,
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
    parent_prefix: str,
    conformer_record: ConformerRecord,
    minimizer: str,
    seed: int,
) -> Mol:
    molecule = Chem.Mol(ensemble)
    molecule.RemoveAllConformers()
    molecule.AddConformer(Chem.Conformer(ensemble.GetConformer(conformer_id)), assignId=True)
    molecule.SetProp("PARENT_UUID", str(parent.parent_record.uuid))
    molecule.SetProp("PARENT_ID", parent_prefix)
    molecule.SetProp("MICROSPECIES_UUID", str(variant.microspecies_record.uuid))
    molecule.SetProp("MICROSPECIES_ID", variant.canonical_microspecies_id(parent_prefix))
    molecule.SetProp("STEREOISOMER_UUID", str(variant.stereoisomer_record.uuid))
    molecule.SetProp("STEREOISOMER_ID", variant.canonical_stereoisomer_id(parent_prefix))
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
    with ExitStack() as streams:
        ensemble = streams.enter_context(
            atomic_binary_writer(_output_path(output_root, _ENSEMBLE_FILENAME))
        )
        mol2 = (
            streams.enter_context(atomic_binary_writer(_output_path(output_root, _MOL2_FILENAME)))
            if config.write_mol2
            else None
        )
        for parent in records:
            if parent.parent_record.uuid not in completed:
                continue
            shard_path = _shard_path(output_root, parent.parent_record.uuid)
            molecules = _read_validated_shard(
                shard_path,
                expected_parent=parent,
                master_seed=config.conformer_config.master_seed,
                expected_shard_path=None,
                expected_evidence=checkpoint_state.shard_evidence.get(
                    str(parent.parent_record.uuid)
                ),
            )
            with shard_path.open("rb") as source:
                shutil.copyfileobj(source, ensemble, length=64 * 1024)
            for molecule in molecules:
                manifest_rows.append(
                    _manifest_row_from_molecule(
                        molecule, ensemble_record_index=len(manifest_rows) + 1
                    )
                )
                if mol2 is not None:
                    mol2.write(_mol_to_mol2_block(molecule).encode("utf-8"))
            del molecules
    _write_manifest_parquet(_output_path(output_root, _MANIFEST_PARQUET_FILENAME), manifest_rows)
    if config.write_manifest_xlsx:
        _write_manifest_xlsx(_output_path(output_root, _MANIFEST_XLSX_FILENAME), manifest_rows)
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
            parsed = float(value)
        except ValueError as exc:
            raise ConformerBatchShardValidationError(
                f"Shard record contains an invalid float in '{property_name}'.",
                details={"property": property_name, "value": value},
            ) from exc
        if not math.isfinite(parsed):
            raise ConformerBatchShardValidationError(
                f"Shard record contains a non-finite float in '{property_name}'.",
                details={"property": property_name, "value": value},
            )
        return parsed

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


def _read_validated_shard(
    path: Path,
    *,
    expected_parent: ConformerBatchParent,
    master_seed: int,
    expected_shard_path: Path | None,
    expected_evidence: ConformerShardEvidence | None,
) -> list[Mol]:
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
    _validate_shard_identity(
        shard_path,
        cast(list[Mol], molecules),
        expected_parent=expected_parent,
        master_seed=master_seed,
        expected_shard_path=(
            expected_shard_path.resolve() if expected_shard_path is not None else None
        ),
    )
    if expected_evidence is not None:
        _validate_shard_evidence(
            shard_path,
            cast(list[Mol], molecules),
            expected_parent=expected_parent,
            expected_evidence=expected_evidence,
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
    if not callable(mol_to_mol2_block):
        raise ConformerBatchExportBackendError(
            "This RDKit build does not provide MOL2 export support.",
            details={"export_format": "mol2"},
        )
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


def _sorted_variants(parent: ConformerBatchParent):
    return tuple(
        sorted(
            parent.variants,
            key=lambda variant: (variant.microspecies_index, variant.stereoisomer_index),
        )
    )


def _validate_shard_identity(
    shard_path: Path,
    molecules: list[Mol],
    *,
    expected_parent: ConformerBatchParent,
    master_seed: int,
    expected_shard_path: Path | None,
) -> None:
    shard_identity_path = expected_shard_path or shard_path
    parent_prefix = expected_parent.canonical_parent_id
    expected_relative_prefix = f"{_SHARD_DIRNAME}/{expected_parent.parent_record.uuid}.sdf"
    variant_by_stereoisomer_uuid = {
        variant.stereoisomer_record.uuid: variant for variant in expected_parent.variants
    }
    conformer_counts_by_stereoisomer: defaultdict[UUID, int] = defaultdict(int)

    if shard_identity_path.stem != str(expected_parent.parent_record.uuid):
        raise ConformerBatchShardValidationError(
            "Shard filename does not match the expected parent UUID.",
            details={
                "path": str(shard_identity_path),
                "expected_parent_uuid": str(expected_parent.parent_record.uuid),
            },
        )

    for record_index, molecule in enumerate(molecules, start=1):
        observed_parent_uuid = _required_prop(molecule, "PARENT_UUID", shard_path)
        if observed_parent_uuid != str(expected_parent.parent_record.uuid):
            raise ConformerBatchShardValidationError(
                "Shard record parent UUID does not match the expected parent.",
                details={
                    "path": str(shard_path),
                    "expected_parent_uuid": str(expected_parent.parent_record.uuid),
                    "observed_parent_uuid": observed_parent_uuid,
                },
            )
        if _required_prop(molecule, "PARENT_ID", shard_path) != parent_prefix:
            raise ConformerBatchShardValidationError(
                "Shard record parent ID does not match the canonical parent prefix.",
                details={"path": str(shard_path), "expected_parent_id": parent_prefix},
            )
        try:
            stereoisomer_uuid = UUID(_required_prop(molecule, "STEREOISOMER_UUID", shard_path))
        except ValueError as exc:
            raise ConformerBatchShardValidationError(
                "Shard record stereoisomer UUID is invalid.",
                details={"path": str(shard_path)},
            ) from exc
        variant = variant_by_stereoisomer_uuid.get(stereoisomer_uuid)
        if variant is None:
            raise ConformerBatchShardValidationError(
                "Shard record stereoisomer UUID is not part of the expected parent batch.",
                details={"path": str(shard_path), "stereoisomer_uuid": str(stereoisomer_uuid)},
            )
        if _required_prop(molecule, "MICROSPECIES_UUID", shard_path) != str(
            variant.microspecies_record.uuid
        ):
            raise ConformerBatchShardValidationError(
                "Shard record microspecies UUID does not match the expected variant.",
                details={"path": str(shard_path), "stereoisomer_uuid": str(stereoisomer_uuid)},
            )
        expected_microspecies_id = variant.canonical_microspecies_id(parent_prefix)
        if _required_prop(molecule, "MICROSPECIES_ID", shard_path) != expected_microspecies_id:
            raise ConformerBatchShardValidationError(
                "Shard record microspecies ID is not canonical for the expected variant.",
                details={
                    "path": str(shard_path),
                    "expected_microspecies_id": expected_microspecies_id,
                },
            )
        expected_stereoisomer_id = variant.canonical_stereoisomer_id(parent_prefix)
        if _required_prop(molecule, "STEREOISOMER_ID", shard_path) != expected_stereoisomer_id:
            raise ConformerBatchShardValidationError(
                "Shard record stereoisomer ID is not canonical for the expected variant.",
                details={
                    "path": str(shard_path),
                    "expected_stereoisomer_id": expected_stereoisomer_id,
                },
            )
        observed_locator = _required_prop(molecule, "COORDINATES_LOCATOR", shard_path)
        expected_locator = f"{expected_relative_prefix}#record={record_index}"
        if observed_locator != expected_locator:
            raise ConformerBatchShardValidationError(
                "Shard record coordinates locator does not match the canonical shard path.",
                details={"path": str(shard_path), "expected_locator": expected_locator},
            )
        observed_seed = _required_prop(molecule, "SEED", shard_path)
        expected_seed = _derive_parent_seed(master_seed, expected_parent.parent_record.uuid)
        if observed_seed != str(expected_seed):
            raise ConformerBatchShardValidationError(
                "Shard record seed does not match the deterministic parent seed.",
                details={"path": str(shard_path), "expected_seed": expected_seed},
            )
        conformer_counts_by_stereoisomer[stereoisomer_uuid] += 1
        conformer_index = conformer_counts_by_stereoisomer[stereoisomer_uuid]
        expected_conformer_id = f"{expected_stereoisomer_id}__conf{conformer_index:04d}"
        if _required_prop(molecule, "CONFORMER_ID", shard_path) != expected_conformer_id:
            raise ConformerBatchShardValidationError(
                "Shard record conformer ID is not canonical for the expected variant.",
                details={"path": str(shard_path), "expected_conformer_id": expected_conformer_id},
            )
        expected_conformer_uuid = str(
            uuid5(
                _CONFORMER_UUID_NAMESPACE,
                f"{variant.stereoisomer_record.uuid}:{conformer_index}",
            )
        )
        if _required_prop(molecule, "CONFORMER_UUID", shard_path) != expected_conformer_uuid:
            raise ConformerBatchShardValidationError(
                "Shard record conformer UUID does not match the deterministic canonical value.",
                details={
                    "path": str(shard_path),
                    "expected_conformer_uuid": expected_conformer_uuid,
                },
            )


def _required_prop(molecule: Mol, property_name: str, shard_path: Path) -> str:
    if not molecule.HasProp(property_name):
        raise ConformerBatchShardValidationError(
            f"Shard record is missing required property '{property_name}'.",
            details={"path": str(shard_path), "property": property_name},
        )
    return molecule.GetProp(property_name)


def _build_shard_evidence(
    shard_path: Path,
    *,
    expected_parent: ConformerBatchParent,
    master_seed: int,
) -> ConformerShardEvidence:
    molecules = _read_sdf_records_for_evidence(shard_path)
    return ConformerShardEvidence(
        parent_uuid=expected_parent.parent_record.uuid,
        sha256=_file_sha256(shard_path),
        record_count=len(molecules),
        conformer_id_digest=_ordered_record_digest(molecules, "CONFORMER_ID", shard_path),
        variant_digest=_ordered_variant_digest(
            molecules,
            master_seed=master_seed,
            shard_path=shard_path,
        ),
    )


def _validate_shard_evidence(
    shard_path: Path,
    molecules: list[Mol],
    *,
    expected_parent: ConformerBatchParent,
    expected_evidence: ConformerShardEvidence,
) -> None:
    observed_sha256 = _file_sha256(shard_path)
    if observed_sha256 != expected_evidence.sha256:
        raise ConformerBatchShardValidationError(
            "Completed shard SHA-256 does not match checkpoint evidence.",
            details={"path": str(shard_path), "expected_sha256": expected_evidence.sha256},
        )
    if len(molecules) != expected_evidence.record_count:
        raise ConformerBatchShardValidationError(
            "Completed shard record count does not match checkpoint evidence.",
            details={
                "path": str(shard_path),
                "expected_record_count": expected_evidence.record_count,
            },
        )
    conformer_id_digest = _ordered_record_digest(molecules, "CONFORMER_ID", shard_path)
    if conformer_id_digest != expected_evidence.conformer_id_digest:
        raise ConformerBatchShardValidationError(
            "Completed shard conformer ordering does not match checkpoint evidence.",
            details={
                "path": str(shard_path),
                "expected_conformer_id_digest": expected_evidence.conformer_id_digest,
            },
        )
    variant_digest = _ordered_variant_digest(molecules, master_seed=0, shard_path=shard_path)
    if variant_digest != expected_evidence.variant_digest:
        raise ConformerBatchShardValidationError(
            "Completed shard variant content does not match checkpoint evidence.",
            details={
                "path": str(shard_path),
                "expected_variant_digest": expected_evidence.variant_digest,
            },
        )


def _read_sdf_records_for_evidence(shard_path: Path) -> list[Mol]:
    supplier = Chem.SDMolSupplier(str(shard_path), removeHs=False)
    molecules = list(supplier)
    if not molecules or any(molecule is None for molecule in molecules):
        raise ConformerBatchShardValidationError(
            f"Completed shard '{shard_path}' is corrupt or unreadable.",
            details={"path": str(shard_path)},
        )
    return cast(list[Mol], molecules)


def _file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ordered_record_digest(
    molecules: list[Mol],
    property_name: str,
    shard_path: Path,
) -> str:
    values = [_required_prop(molecule, property_name, shard_path) for molecule in molecules]
    return sha256("\n".join(values).encode("utf-8")).hexdigest()


def _ordered_variant_digest(
    molecules: list[Mol],
    *,
    master_seed: int,
    shard_path: Path,
) -> str:
    payload_rows: list[str] = []
    for molecule in molecules:
        payload_rows.append(
            "|".join(
                (
                    _required_prop(molecule, "PARENT_UUID", shard_path),
                    _required_prop(molecule, "PARENT_ID", shard_path),
                    _required_prop(molecule, "MICROSPECIES_UUID", shard_path),
                    _required_prop(molecule, "MICROSPECIES_ID", shard_path),
                    _required_prop(molecule, "STEREOISOMER_UUID", shard_path),
                    _required_prop(molecule, "STEREOISOMER_ID", shard_path),
                    _required_prop(molecule, "CONFORMER_UUID", shard_path),
                    _required_prop(molecule, "CONFORMER_ID", shard_path),
                    _required_prop(molecule, "COORDINATES_LOCATOR", shard_path),
                    _required_prop(molecule, "SEED", shard_path),
                    _required_prop(molecule, "MINIMIZER", shard_path),
                    (
                        molecule.GetProp("ENERGY_KCAL_MOL")
                        if molecule.HasProp("ENERGY_KCAL_MOL")
                        else ""
                    ),
                    (
                        molecule.GetProp("DELTA_ENERGY_KCAL_MOL")
                        if molecule.HasProp("DELTA_ENERGY_KCAL_MOL")
                        else ""
                    ),
                )
            )
        )
    return sha256("\n".join(payload_rows).encode("utf-8")).hexdigest()


__all__ = ["run_conformer_batch", "run_conformer_batch_job"]
