from __future__ import annotations

import csv
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from openpyxl import load_workbook
from rdkit import Chem
from rdkit.Chem import rdDistGeom

from pharmvalidate.application.commands import ConformerBatchCommand
from pharmvalidate.application.molecular import (
    ConformerSetupCommand,
    ConformerWorkloadCommand,
    MolecularConversionCommand,
    MolecularExportCommand,
    MolecularExportFormat,
    MolecularWorkflowService,
    run_conformer_job_command,
)
from pharmvalidate.application.services import ConformerJobService
from pharmvalidate.chemistry.conversion import (
    ConversionBatchResult,
    ConversionConfidence,
    ConversionOutcome,
    ConversionResult,
)
from pharmvalidate.chemistry.io import SourceFormat, SourceLocator
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.domain.warnings import WarningCode
from pharmvalidate.jobs.models import (
    ConformerBatchParent,
    ConformerBatchResult,
    DispatchMode,
    JobStatus,
)


def test_application_conversion_uses_converter_and_builds_real_svg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _conversion()
    batch = ConversionBatchResult(
        source_path="molecules.sdf",
        source_format=SourceFormat.SDF,
        outcomes=(ConversionOutcome(source_locator=result.source_locator, result=result),),
    )
    calls: list[tuple[Path, int, int]] = []

    def _convert(path: Path, *, max_file_size_bytes: int, max_records: int):
        calls.append((path, max_file_size_bytes, max_records))
        return batch

    monkeypatch.setattr("pharmvalidate.application.molecular.convert_file_to_smiles", _convert)
    outcome = MolecularWorkflowService().convert(
        MolecularConversionCommand(
            source_path="molecules.sdf",
            max_file_size_bytes=1234,
            max_records=12,
        )
    )

    assert calls == [(Path("molecules.sdf"), 1234, 12)]
    assert outcome.result == batch
    assert outcome.previews[0].result is result
    assert outcome.previews[0].structure_svg.lstrip().startswith("<?xml")
    assert "<svg" in outcome.previews[0].structure_svg


def test_real_pdb_conversion_surfaces_low_confidence_warning(tmp_path: Path) -> None:
    molecule = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert molecule is not None
    assert rdDistGeom.EmbedMolecule(molecule, randomSeed=7) == 0
    source = tmp_path / "ethanol.pdb"
    source.write_text(Chem.MolToPDBBlock(molecule), encoding="utf-8")

    outcome = MolecularWorkflowService().convert(
        MolecularConversionCommand(source_path=str(source))
    )

    converted = outcome.result.results[0]
    assert converted.confidence is ConversionConfidence.WARNING
    assert converted.warnings[0].code is WarningCode.AMBIGUOUS_BOND_ORDER
    assert "high-confidence" in converted.warnings[0].message


@pytest.mark.parametrize(
    "payload",
    (
        {"source_path": "molecules.xyz"},
        {"source_path": "molecules.sdf", "max_records": 0},
        {"source_path": "molecules.sdf", "max_file_size_bytes": False},
    ),
)
def test_molecular_conversion_command_rejects_unsupported_or_unsafe_limits(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        MolecularConversionCommand.model_validate(payload)


def test_application_export_matches_extension_is_formula_safe_and_never_overwrites(
    tmp_path: Path,
) -> None:
    service = MolecularWorkflowService()
    result = _conversion(user_id="=DANGEROUS")
    export_cases: tuple[tuple[MolecularExportFormat, Path], ...] = (
        ("csv", tmp_path / "molecules.csv"),
        ("smi", tmp_path / "molecules.smi"),
        ("xlsx", tmp_path / "molecules.xlsx"),
    )
    for export_format, destination in export_cases:
        exported = service.export(
            MolecularExportCommand(
                records=(result,),
                output_path=str(destination),
                format=export_format,
            )
        )
        assert exported.output_path == str(destination.resolve())

    with export_cases[0][1].open(encoding="utf-8", newline="") as handle:
        assert next(csv.DictReader(handle))["Molecule_ID"] == "'=DANGEROUS"
    with export_cases[1][1].open(encoding="utf-8", newline="") as handle:
        assert next(csv.DictReader(handle, delimiter="\t"))["Molecule_ID"] == "'=DANGEROUS"
    workbook = load_workbook(export_cases[2][1], read_only=True, data_only=False)
    assert workbook["Molecules"]["A2"].value == "'=DANGEROUS"
    workbook.close()

    with pytest.raises(FileExistsError, match="already exists"):
        service.export(
            MolecularExportCommand(
                records=(result,), output_path=str(export_cases[0][1]), format="csv"
            )
        )
    with pytest.raises(ValueError, match="extension"):
        MolecularExportCommand(
            records=(result,), output_path=str(tmp_path / "wrong.xlsx"), format="csv"
        )


def test_application_export_rejects_symlink_and_parent_identity_swap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = MolecularWorkflowService()
    result = _conversion()
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.mkdir()
    original_is_symlink = Path.is_symlink
    monkeypatch.setattr(
        Path, "is_symlink", lambda path: path == linked or original_is_symlink(path)
    )

    with pytest.raises(ValueError, match="symlink or reparse"):
        service.export(
            MolecularExportCommand(
                records=(result,), output_path=str(linked / "molecules.csv"), format="csv"
            )
        )

    destination = real / "swap.csv"
    module = __import__(
        "pharmvalidate.application.molecular", fromlist=["_require_parent_identity"]
    )
    original = module._require_parent_identity
    calls = 0

    def _swap_guard(parent: Path, expected: tuple[int, int]) -> None:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise ValueError("Export destination parent changed identity.")
        original(parent, expected)

    monkeypatch.setattr("pharmvalidate.application.molecular._require_parent_identity", _swap_guard)
    with pytest.raises(ValueError, match="changed identity"):
        service.export(
            MolecularExportCommand(records=(result,), output_path=str(destination), format="csv")
        )
    assert not destination.exists()


def test_export_removes_only_its_owned_link_if_post_link_verification_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    destination = tmp_path / "molecules.csv"

    def _link_then_fail(
        _source_name: str,
        source_path: Path,
        target: Path,
        _directory: int | None,
    ):
        os.link(source_path, target)
        raise OSError("simulated post-link failure")

    monkeypatch.setattr(
        "pharmvalidate.application.molecular._link_and_stat",
        _link_then_fail,
    )

    with pytest.raises(ValueError, match="no-overwrite"):
        MolecularWorkflowService().export(
            MolecularExportCommand(
                records=(_conversion(),),
                output_path=str(destination),
                format="csv",
            )
        )
    assert not destination.exists()


def test_export_command_rejects_empty_records_reserved_names_and_missing_parent(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="at least one"):
        MolecularExportCommand(records=(), output_path=str(tmp_path / "empty.csv"), format="csv")
    for destination, match in (
        (tmp_path / "CON.csv", "reserved"),
        (tmp_path / "missing" / "molecules.csv", "unavailable"),
    ):
        with pytest.raises(ValueError, match=match):
            MolecularWorkflowService().export(
                MolecularExportCommand(
                    records=(_conversion(),), output_path=str(destination), format="csv"
                )
            )


def test_application_builds_supported_advanced_config_and_rejects_fake_knobs() -> None:
    service = MolecularWorkflowService()
    command = ConformerSetupCommand(
        max_conformers=12,
        master_seed=91,
        prune_rms_threshold=0.5,
        minimization="uff",
        energy_window_kcal=10.0,
        worker_policy=2,
        allow_multifragment=True,
        retain_unminimized_if_force_field_fails=True,
    )

    setup = service.configure_conformers(command)

    assert setup.batch_config.conformer_config.model_dump() == {
        "max_conformers": 12,
        "master_seed": 91,
        "prune_rms_threshold": 0.5,
        "minimization": "uff",
        "energy_window_kcal": 10.0,
        "num_threads": 1,
        "allow_multifragment": True,
        "retain_unminimized_if_force_field_fails": True,
    }
    assert setup.resolved_worker_count == 2
    with pytest.raises(ValueError, match="energy_window"):
        service.configure_conformers(
            ConformerSetupCommand(minimization="none", energy_window_kcal=1.0)
        )
    with pytest.raises(ValueError, match="worker_policy"):
        ConformerSetupCommand(worker_policy=0)


def test_workload_heuristic_is_explicit_and_invalid_counts_fail_fast() -> None:
    service = MolecularWorkflowService()
    estimate = service.estimate_conformer_workload(
        ConformerWorkloadCommand(
            molecule_count=2,
            microspecies_per_molecule=1,
            stereoisomers_per_microspecies=2,
            max_conformers=10,
        )
    )

    assert estimate.structure_count == 40
    assert estimate.bytes_per_structure == 4096
    assert estimate.storage_basis == "heuristic"
    assert estimate.estimated_storage_mib == pytest.approx(40 * 4096 / 1024**2)
    with pytest.raises(ValueError, match="molecule_count"):
        ConformerWorkloadCommand(
            molecule_count=0,
            microspecies_per_molecule=1,
            stereoisomers_per_microspecies=1,
            max_conformers=1,
        )


def test_real_job_service_submits_picklable_runner_and_delegates_lifecycle(tmp_path: Path) -> None:
    manager = _RecordingManager()
    service = ConformerJobService(manager=manager)  # type: ignore[arg-type]
    command = _batch_command(tmp_path)

    assert service.submit(command) == "job-recorded"
    assert service.resume(command) == "job-recorded"
    assert manager.submissions[0][0] == "conformer.batch"
    assert manager.submissions[0][1] is run_conformer_job_command
    assert manager.submissions[0][2]["args"] == (command,)
    assert manager.submissions[0][2]["dispatch"] is DispatchMode.AUTO
    assert manager.submissions[0][2]["total_units"] == 1
    snapshot = SimpleNamespace(job_id="job-recorded", status=JobStatus.RUNNING)
    manager.snapshot = snapshot
    assert service.cancel("job-recorded") is snapshot
    assert service.status("job-recorded") is snapshot
    service.shutdown(wait=False)
    assert manager.shutdown_wait is False


def test_conformer_job_runner_resolves_project_locators_and_returns_typed_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    command = _batch_command(tmp_path)
    result = ConformerBatchResult(
        output_dir=str(tmp_path / "artifacts" / "conformers"),
        checkpoint_path=str(tmp_path / "checkpoints" / "conformers.json"),
        ensemble_sdf_path=str(tmp_path / "artifacts" / "conformers" / "conformers.sdf"),
        manifest_parquet_path=str(
            tmp_path / "artifacts" / "conformers" / "conformers_manifest.parquet"
        ),
        completed_parent_count=1,
        generated_parent_count=1,
        total_conformer_count=1,
    )
    calls: list[tuple[Path, Path]] = []

    def _run(_token, _emit, _records, _config, output: Path, checkpoint: Path):
        calls.append((output, checkpoint))
        return result

    monkeypatch.setattr("pharmvalidate.application.molecular.run_conformer_batch_job", _run)
    monkeypatch.setattr(
        "pharmvalidate.application.molecular.expose_crossminer_artifacts",
        lambda _command: SimpleNamespace(artifacts=()),
    )

    outcome = run_conformer_job_command(object(), lambda **_payload: None, command)

    assert calls == [
        (
            (tmp_path / "artifacts" / "conformers").resolve(),
            (tmp_path / "checkpoints" / "conformers.json").resolve(),
        )
    ]
    assert outcome.result is result
    assert outcome.artifacts == ()


class _RecordingManager:
    def __init__(self) -> None:
        self.submissions: list[tuple[str, object, dict[str, object]]] = []
        self.snapshot: object | None = None
        self.shutdown_wait: bool | None = None

    def submit(self, job_type: str, runner: object, **kwargs: object) -> str:
        self.submissions.append((job_type, runner, kwargs))
        return "job-recorded"

    def cancel(self, job_id: str) -> object:
        assert job_id == "job-recorded" and self.snapshot is not None
        return self.snapshot

    def status(self, job_id: str) -> object:
        assert job_id == "job-recorded" and self.snapshot is not None
        return self.snapshot

    def shutdown(self, *, wait: bool, cancel_futures: bool = True) -> None:
        self.shutdown_wait = wait


def _batch_command(root: Path) -> ConformerBatchCommand:
    setup = MolecularWorkflowService().configure_conformers(ConformerSetupCommand())
    return ConformerBatchCommand(
        records=(_batch_parent(),),
        config=setup.batch_config,
        project_root=str(root),
        output_locator="artifacts/conformers",
        checkpoint_locator="checkpoints/conformers.json",
        run_id="run-001",
    )


def _conversion(*, user_id: str = "MOL01") -> ConversionResult:
    locator = SourceLocator(source_path="input.sdf", record_index=1)
    return ConversionResult(
        record=MoleculeRecord(
            uuid=UUID("00000000-0000-4000-8000-000000000001"),
            user_id=user_id,
            canonical_smiles="CCO",
            original_smiles="CCO",
            isomeric_smiles="CCO",
        ),
        source_format=SourceFormat.SDF,
        source_locator=locator,
        canonical_smiles="CCO",
        isomeric_smiles="CCO",
        confidence=ConversionConfidence.HIGH,
        atom_count=3,
        heavy_atom_count=3,
        formal_charge=0,
        defined_stereocenter_count=0,
    )


def _batch_parent() -> ConformerBatchParent:
    parent = MoleculeRecord(
        uuid=UUID("40000000-0000-4000-8000-000000000001"),
        user_id="MOL01",
        canonical_smiles="CCO",
        original_smiles="CCO",
        isomeric_smiles="CCO",
    )
    molecule = Chem.AddHs(Chem.MolFromSmiles("CCO"))
    assert molecule is not None
    return ConformerBatchParent.from_structure(
        parent_record=parent,
        microspecies_uuid=UUID("50000000-0000-4000-8000-000000000001"),
        microspecies_id="MOL01__ms01",
        microspecies_index=1,
        formal_charge=0,
        stereoisomer_uuid=UUID("60000000-0000-4000-8000-000000000001"),
        stereoisomer_id="MOL01__ms01__st01",
        stereoisomer_index=1,
        molecule=molecule,
    )
