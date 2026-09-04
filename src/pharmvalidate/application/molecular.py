"""Typed application boundaries for molecular conversion and conformer workflows."""

from __future__ import annotations

import math
import os
import secrets
import stat
import tempfile
from collections.abc import Callable, Iterable
from importlib import import_module
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import field_validator, model_validator
from rdkit import Chem

from pharmvalidate.adapters import export_smiles2docking_input
from pharmvalidate.chemistry import (
    ConformerGenerationConfig,
    ConversionBatchResult,
    ConversionResult,
    convert_file_to_smiles,
)
from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.jobs.manager import resolve_worker_count
from pharmvalidate.jobs.models import ConformerBatchConfig
from pharmvalidate.jobs.workers import run_conformer_batch_job
from pharmvalidate.projects import validate_relative_locator

from .commands import (
    ConformerBatchCommand,
    ConformerBatchOutcome,
    CrossMinerArtifactExposureCommand,
    expose_crossminer_artifacts,
)

MolecularExportFormat = Literal["smi", "csv", "xlsx"]
MinimizationMode = Literal["auto", "mmff94s", "mmff94", "uff", "none"]
WorkerPolicy = int | Literal["auto"]
PreviewKind = Literal["2d_smiles", "3d_coordinates"]

DEFAULT_MASTER_SEED = 20_240_517
DEFAULT_BYTES_PER_STRUCTURE = 4_096
_SUPPORTED_INPUT_SUFFIXES = frozenset({".sdf", ".mol2", ".pdb"})
_EXPORT_SUFFIXES = {"smi": ".smi", "csv": ".csv", "xlsx": ".xlsx"}
_RESERVED_WINDOWS_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class MolecularConversionCommand(FrozenDomainModel):
    source_path: str
    max_file_size_bytes: int = 5_000_000
    max_records: int = 1_000

    @field_validator("source_path")
    @classmethod
    def _validate_source(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("source_path must not be empty.")
        if Path(normalized).suffix.casefold() not in _SUPPORTED_INPUT_SUFFIXES:
            raise ValueError("Molecular conversion supports only SDF, MOL2, and PDB inputs.")
        return normalized

    @field_validator("max_file_size_bytes", "max_records")
    @classmethod
    def _validate_limits(cls, value: int, info: Any) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value


class MolecularPreview(FrozenDomainModel):
    result: ConversionResult
    structure_svg: str

    @field_validator("structure_svg")
    @classmethod
    def _validate_svg(cls, value: str) -> str:
        if "<svg" not in value:
            raise ValueError("structure_svg must contain an SVG document.")
        return value


class MolecularConversionOutcome(FrozenDomainModel):
    result: ConversionBatchResult
    previews: tuple[MolecularPreview, ...]

    @classmethod
    def from_batch(cls, batch: ConversionBatchResult) -> MolecularConversionOutcome:
        return cls(
            result=batch,
            previews=tuple(
                MolecularPreview(result=result, structure_svg=_smiles_svg(result))
                for result in batch.results
            ),
        )

    @model_validator(mode="after")
    def _match_results(self) -> MolecularConversionOutcome:
        if tuple(item.result for item in self.previews) != self.result.results:
            raise ValueError("Molecular previews must match converted results in order.")
        return self


class MolecularExportCommand(FrozenDomainModel):
    records: tuple[ConversionResult, ...]
    output_path: str
    format: MolecularExportFormat

    @field_validator("records", mode="before")
    @classmethod
    def _freeze_records(cls, value: object) -> tuple[ConversionResult, ...]:
        if not isinstance(value, Iterable) or isinstance(value, str | bytes | bytearray):
            raise ValueError("records must be a sequence of conversion results.")
        return tuple(cast(Iterable[ConversionResult], value))

    @field_validator("output_path")
    @classmethod
    def _validate_output_path(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("output_path must not be empty.")
        return normalized

    @model_validator(mode="after")
    def _validate_export(self) -> MolecularExportCommand:
        if not self.records:
            raise ValueError("Molecular export requires at least one converted record.")
        expected = _EXPORT_SUFFIXES[self.format]
        if Path(self.output_path).suffix.casefold() != expected:
            raise ValueError(f"Export extension must match format '{self.format}' ({expected}).")
        return self


class MolecularExportOutcome(FrozenDomainModel):
    output_path: str
    format: MolecularExportFormat
    record_count: int


class ConformerSetupCommand(FrozenDomainModel):
    max_conformers: int = 500
    master_seed: int = DEFAULT_MASTER_SEED
    prune_rms_threshold: float | None = None
    minimization: MinimizationMode = "auto"
    energy_window_kcal: float | None = None
    worker_policy: WorkerPolicy = "auto"
    allow_multifragment: bool = False
    retain_unminimized_if_force_field_fails: bool = False

    @field_validator("worker_policy")
    @classmethod
    def _validate_workers(cls, value: WorkerPolicy) -> WorkerPolicy:
        if value == "auto":
            return value
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("worker_policy must be a positive integer or 'auto'.")
        return value


class ConformerSetupOutcome(FrozenDomainModel):
    batch_config: ConformerBatchConfig
    worker_policy: WorkerPolicy
    resolved_worker_count: int
    embedding_method: Literal["ETKDGv3"] = "ETKDGv3"
    enforce_chirality: bool = True
    ring_policy: Literal["RDKit ETKDGv3 defaults"] = "RDKit ETKDGv3 defaults"


class ConformerWorkloadCommand(FrozenDomainModel):
    molecule_count: int
    microspecies_per_molecule: int
    stereoisomers_per_microspecies: int
    max_conformers: int
    sampled_bytes_per_structure: int | None = None

    @field_validator(
        "molecule_count",
        "microspecies_per_molecule",
        "stereoisomers_per_microspecies",
        "max_conformers",
    )
    @classmethod
    def _validate_counts(cls, value: int, info: Any) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value

    @field_validator("sampled_bytes_per_structure")
    @classmethod
    def _validate_sample(cls, value: int | None) -> int | None:
        if value is not None and (isinstance(value, bool) or value <= 0):
            raise ValueError("sampled_bytes_per_structure must be positive when provided.")
        return value


class ConformerWorkloadEstimate(FrozenDomainModel):
    molecule_count: int
    microspecies_per_molecule: int
    stereoisomers_per_microspecies: int
    max_conformers: int
    structure_count: int
    bytes_per_structure: int
    estimated_storage_bytes: int
    estimated_storage_mib: float
    storage_basis: Literal["sample", "heuristic"]


class ConformerQcRecord(FrozenDomainModel):
    conformer_id: str
    parent_id: str
    microspecies_id: str
    stereoisomer_id: str
    energy_kcal_mol: float | None = None
    delta_energy_kcal_mol: float | None = None
    minimizer: str | None = None
    preview_kind: PreviewKind
    preview_text: str

    @field_validator(
        "conformer_id",
        "parent_id",
        "microspecies_id",
        "stereoisomer_id",
        "preview_text",
    )
    @classmethod
    def _validate_text(cls, value: str, info: Any) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized

    @field_validator("energy_kcal_mol", "delta_energy_kcal_mol")
    @classmethod
    def _validate_energy(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Conformer QC energy values must be finite.")
        return value


class MolecularWorkflowService:
    def convert(self, command: MolecularConversionCommand) -> MolecularConversionOutcome:
        batch = convert_file_to_smiles(
            Path(command.source_path),
            max_file_size_bytes=command.max_file_size_bytes,
            max_records=command.max_records,
        )
        return MolecularConversionOutcome.from_batch(batch)

    def export(self, command: MolecularExportCommand) -> MolecularExportOutcome:
        destination = _validated_export_destination(command)
        _export_no_replace(command, destination)
        return MolecularExportOutcome(
            output_path=str(destination),
            format=command.format,
            record_count=len(command.records),
        )

    def configure_conformers(self, command: ConformerSetupCommand) -> ConformerSetupOutcome:
        conformer_config = ConformerGenerationConfig(
            max_conformers=command.max_conformers,
            master_seed=command.master_seed,
            prune_rms_threshold=command.prune_rms_threshold,
            minimization=command.minimization,
            energy_window_kcal=command.energy_window_kcal,
            num_threads=1,
            allow_multifragment=command.allow_multifragment,
            retain_unminimized_if_force_field_fails=(
                command.retain_unminimized_if_force_field_fails
            ),
        )
        return ConformerSetupOutcome(
            batch_config=ConformerBatchConfig(conformer_config=conformer_config),
            worker_policy=command.worker_policy,
            resolved_worker_count=resolve_worker_count(command.worker_policy),
        )

    def estimate_conformer_workload(
        self,
        command: ConformerWorkloadCommand,
    ) -> ConformerWorkloadEstimate:
        structures = (
            command.molecule_count
            * command.microspecies_per_molecule
            * command.stereoisomers_per_microspecies
            * command.max_conformers
        )
        bytes_per_structure = command.sampled_bytes_per_structure or DEFAULT_BYTES_PER_STRUCTURE
        return ConformerWorkloadEstimate(
            molecule_count=command.molecule_count,
            microspecies_per_molecule=command.microspecies_per_molecule,
            stereoisomers_per_microspecies=command.stereoisomers_per_microspecies,
            max_conformers=command.max_conformers,
            structure_count=structures,
            bytes_per_structure=bytes_per_structure,
            estimated_storage_bytes=structures * bytes_per_structure,
            estimated_storage_mib=(structures * bytes_per_structure) / (1024 * 1024),
            storage_basis=("sample" if command.sampled_bytes_per_structure else "heuristic"),
        )


def run_conformer_job_command(
    cancellation_token: Any,
    emit_progress: Callable[..., None],
    command: ConformerBatchCommand,
) -> ConformerBatchOutcome:
    root = Path(command.project_root).resolve()
    output = _resolve_project_path(root, command.output_locator)
    checkpoint = _resolve_project_path(root, command.checkpoint_locator)
    result = run_conformer_batch_job(
        cancellation_token,
        emit_progress,
        command.records,
        command.config,
        output,
        checkpoint,
    )
    artifacts = expose_crossminer_artifacts(
        CrossMinerArtifactExposureCommand(
            batch_result=result,
            project_root=str(root),
            run_id=command.run_id,
        )
    )
    return ConformerBatchOutcome(result=result, artifacts=artifacts.artifacts)


def _resolve_project_path(root: Path, locator: str) -> Path:
    normalized = validate_relative_locator(locator)
    candidate = (root / Path(*normalized.split("/"))).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("Conformer output locator escapes the project root.")
    return candidate


def _smiles_svg(result: ConversionResult) -> str:
    rd_mol_draw = import_module("rdkit.Chem.Draw.rdMolDraw2D")
    molecule = Chem.MolFromSmiles(result.isomeric_smiles)
    if molecule is None:
        raise ValueError(f"Converted molecule '{result.record.user_id}' cannot be rendered.")
    drawer = rd_mol_draw.MolDraw2DSVG(360, 220)
    rd_mol_draw.PrepareAndDrawMolecule(drawer, molecule, legend=result.record.user_id)
    drawer.FinishDrawing()
    return str(drawer.GetDrawingText())


def _validated_export_destination(command: MolecularExportCommand) -> Path:
    requested = Path(command.output_path)
    if requested.name in {"", ".", ".."} or ".." in requested.parts:
        raise ValueError("Export destination must name a file without parent traversal.")
    _validate_filename(requested.name)
    parent = requested.parent if requested.parent != Path("") else Path(".")
    resolved_parent = _require_safe_directory(parent)
    destination = resolved_parent / requested.name
    if os.path.lexists(destination):
        raise FileExistsError(f"Export destination already exists: {destination}")
    return destination


def _validate_filename(name: str) -> None:
    if name != name.strip() or name.endswith((".", " ")):
        raise ValueError("Export destination filename is unsafe.")
    if any(ord(character) < 32 for character in name):
        raise ValueError("Export destination filename contains control characters.")
    if Path(name).stem.rstrip(". ").upper() in _RESERVED_WINDOWS_NAMES:
        raise ValueError("Export destination uses a reserved filename.")


def _require_safe_directory(directory: Path) -> Path:
    absolute = directory.absolute()
    try:
        for candidate in (absolute, *absolute.parents):
            metadata = candidate.stat(follow_symlinks=False)
            attributes = getattr(metadata, "st_file_attributes", 0)
            if candidate.is_symlink() or attributes & _REPARSE_POINT:
                raise ValueError("Export destination path contains a symlink or reparse point.")
            if not stat.S_ISDIR(metadata.st_mode):
                raise ValueError("Export destination path contains a non-directory parent.")
    except OSError as exc:
        raise ValueError("Export destination parent is unavailable.") from exc
    return absolute.resolve(strict=True)


def _export_no_replace(command: MolecularExportCommand, destination: Path) -> None:
    parent_identity = _path_identity(destination.parent)
    with tempfile.TemporaryDirectory(prefix="pharmvalidate-export-") as stage_root:
        staged = Path(stage_root) / f"molecules{_EXPORT_SUFFIXES[command.format]}"
        generated = export_smiles2docking_input(command.records, staged, command.format)
        if generated.resolve(strict=True) != staged.resolve(strict=True):
            raise ValueError("Molecular export adapter returned an unexpected path.")
        _publish_staged_file(staged, destination, parent_identity)


def _publish_staged_file(
    staged: Path,
    destination: Path,
    parent_identity: tuple[int, int],
) -> None:
    directory = _open_directory(destination.parent, parent_identity)
    temp_name, temp_path, descriptor = _create_owned_temp(destination, directory)
    identity = os.fstat(descriptor)
    try:
        _copy_to_descriptor(staged, descriptor, identity)
        _publish_no_replace(
            temp_name,
            temp_path,
            destination,
            directory,
            parent_identity,
            identity,
        )
        _sync_directory(destination.parent, directory)
    finally:
        os.close(descriptor)
        _remove_owned_entry(temp_name, temp_path, directory, identity)
        if directory is not None:
            os.close(directory)


def _open_directory(parent: Path, identity: tuple[int, int]) -> int | None:
    if not _descriptor_publication_supported():
        return None
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(parent, flags)
    observed = os.fstat(descriptor)
    if (observed.st_dev, observed.st_ino) != identity:
        os.close(descriptor)
        raise ValueError("Export destination parent changed identity.")
    return descriptor


def _descriptor_publication_supported() -> bool:
    operations = (os.open, os.link, os.stat, os.unlink)
    return all(operation in os.supports_dir_fd for operation in operations)


def _create_owned_temp(destination: Path, directory: int | None) -> tuple[str, Path, int]:
    if directory is None:
        descriptor, raw_path = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        return Path(raw_path).name, Path(raw_path), descriptor
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(10):
        name = f".{destination.name}.{secrets.token_hex(16)}.tmp"
        try:
            descriptor = os.open(name, flags, 0o600, dir_fd=directory)
            return name, destination.parent / name, descriptor
        except FileExistsError:
            continue
    raise ValueError("A unique molecular export temporary file could not be allocated.")


def _copy_to_descriptor(staged: Path, descriptor: int, identity: os.stat_result) -> None:
    with staged.open("rb") as source, os.fdopen(os.dup(descriptor), "wb") as target:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            target.write(chunk)
        target.flush()
        os.fsync(target.fileno())
    observed = os.fstat(descriptor)
    if not stat.S_ISREG(observed.st_mode) or not os.path.samestat(identity, observed):
        raise ValueError("Molecular export temporary file changed identity.")


def _publish_no_replace(
    source_name: str,
    source_path: Path,
    destination: Path,
    directory: int | None,
    parent_identity: tuple[int, int],
    source_identity: os.stat_result,
) -> None:
    _require_parent_identity(destination.parent, parent_identity)
    try:
        observed = _link_and_stat(source_name, source_path, destination, directory)
    except FileExistsError as exc:
        raise FileExistsError(f"Export destination already exists: {destination}") from exc
    except OSError as exc:
        _remove_owned_entry(destination.name, destination, directory, source_identity)
        raise ValueError("Atomic no-overwrite molecular export publication failed.") from exc
    if not os.path.samestat(source_identity, observed):
        _remove_owned_entry(destination.name, destination, directory, observed)
        raise ValueError("Published molecular export identity verification failed.")
    try:
        _require_parent_identity(destination.parent, parent_identity)
    except ValueError:
        _remove_owned_entry(destination.name, destination, directory, observed)
        raise


def _link_and_stat(
    source_name: str,
    source_path: Path,
    destination: Path,
    directory: int | None,
) -> os.stat_result:
    if directory is None:
        os.link(source_path, destination, follow_symlinks=False)
        return destination.stat(follow_symlinks=False)
    os.link(
        source_name,
        destination.name,
        src_dir_fd=directory,
        dst_dir_fd=directory,
        follow_symlinks=False,
    )
    return os.stat(destination.name, dir_fd=directory, follow_symlinks=False)


def _require_parent_identity(parent: Path, expected: tuple[int, int]) -> None:
    observed_parent = _require_safe_directory(parent)
    if _path_identity(observed_parent) != expected:
        raise ValueError("Export destination parent changed identity.")


def _path_identity(path: Path) -> tuple[int, int]:
    metadata = path.stat(follow_symlinks=False)
    return metadata.st_dev, metadata.st_ino


def _remove_owned_entry(
    name: str,
    path: Path,
    directory: int | None,
    identity: os.stat_result,
) -> None:
    try:
        if directory is None:
            observed = path.stat(follow_symlinks=False)
            if not path.is_symlink() and os.path.samestat(identity, observed):
                path.unlink()
            return
        observed = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if os.path.samestat(identity, observed):
            os.unlink(name, dir_fd=directory)
    except OSError:
        pass


def _sync_directory(parent: Path, directory: int | None) -> None:
    descriptor = directory
    owned = False
    if descriptor is None:
        try:
            descriptor = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            owned = True
        except OSError:
            return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        if owned:
            os.close(descriptor)


__all__ = [
    "ConformerQcRecord",
    "ConformerSetupCommand",
    "ConformerSetupOutcome",
    "ConformerWorkloadCommand",
    "ConformerWorkloadEstimate",
    "DEFAULT_BYTES_PER_STRUCTURE",
    "DEFAULT_MASTER_SEED",
    "MolecularConversionCommand",
    "MolecularConversionOutcome",
    "MolecularExportCommand",
    "MolecularExportFormat",
    "MolecularExportOutcome",
    "MolecularPreview",
    "MolecularWorkflowService",
    "run_conformer_job_command",
]
