from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
)
from rdkit import Chem

from pharmvalidate.application.commands import ConformerBatchCommand
from pharmvalidate.application.molecular import (
    ConformerQcRecord,
    ConformerSetupCommand,
    ConformerWorkloadCommand,
    MolecularConversionCommand,
    MolecularConversionOutcome,
    MolecularExportCommand,
    MolecularWorkflowService,
)
from pharmvalidate.chemistry.conversion import (
    ConversionBatchResult,
    ConversionConfidence,
    ConversionOutcome,
    ConversionResult,
)
from pharmvalidate.chemistry.io import ParseFailure, ParseFailureCode, SourceFormat, SourceLocator
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.domain.warnings import ScientificWarning, WarningCode
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.modules.conformers import ConformerGenerationModule
from pharmvalidate.gui.modules.molecular_conversion import MolecularConversionModule
from pharmvalidate.jobs.models import (
    ConformerBatchParent,
    DispatchMode,
    JobProgressEvent,
    JobSnapshot,
    JobStatus,
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


def _conversion(
    *,
    user_id: str = "MOL01",
    source_format: SourceFormat = SourceFormat.SDF,
    confidence: ConversionConfidence = ConversionConfidence.HIGH,
    warnings: tuple[ScientificWarning, ...] = (),
) -> ConversionResult:
    locator = SourceLocator(source_path=f"input.{source_format.value}", record_index=1)
    return ConversionResult(
        record=MoleculeRecord(
            uuid=UUID("00000000-0000-4000-8000-000000000001"),
            user_id=user_id,
            canonical_smiles="CCO",
            original_smiles="CCO",
            isomeric_smiles="CCO",
        ),
        source_format=source_format,
        source_locator=locator,
        canonical_smiles="CCO",
        isomeric_smiles="CCO",
        confidence=confidence,
        warnings=warnings,
        atom_count=3,
        heavy_atom_count=3,
        formal_charge=0,
        defined_stereocenter_count=0,
    )


def _conversion_outcome(
    result: ConversionResult,
    *,
    failure: ParseFailure | None = None,
) -> MolecularConversionOutcome:
    outcomes = [ConversionOutcome(source_locator=result.source_locator, result=result)]
    if failure is not None:
        outcomes.append(ConversionOutcome(source_locator=failure.source_locator, failure=failure))
    return MolecularConversionOutcome.from_batch(
        ConversionBatchResult(
            source_path=result.source_locator.source_path,
            source_format=result.source_format,
            outcomes=tuple(outcomes),
        )
    )


class _MolecularServiceFake:
    def __init__(self, outcome: MolecularConversionOutcome) -> None:
        self.outcome = outcome
        self.conversion_commands: list[MolecularConversionCommand] = []
        self.export_commands: list[MolecularExportCommand] = []
        self.conversion_error: Exception | None = None

    def convert(self, command: MolecularConversionCommand) -> MolecularConversionOutcome:
        self.conversion_commands.append(command)
        if self.conversion_error is not None:
            raise self.conversion_error
        return self.outcome

    def export(self, command: MolecularExportCommand) -> SimpleNamespace:
        self.export_commands.append(command)
        return SimpleNamespace(output_path=command.output_path, record_count=len(command.records))


@pytest.mark.parametrize("suffix", (".sdf", ".mol2", ".pdb"))
def test_molecular_gui_selects_supported_sources_and_renders_typed_qc(
    qapp: QApplication,
    tmp_path: Path,
    suffix: str,
) -> None:
    warning = ScientificWarning(
        code=WarningCode.AMBIGUOUS_BOND_ORDER,
        message="PDB bond orders require a curated template.",
        subject_id="MOL01",
    )
    source_format = SourceFormat(suffix.removeprefix("."))
    result = _conversion(
        source_format=source_format,
        confidence=(
            ConversionConfidence.WARNING
            if source_format is SourceFormat.PDB
            else ConversionConfidence.HIGH
        ),
        warnings=(warning,) if source_format is SourceFormat.PDB else (),
    )
    failure_locator = SourceLocator(source_path=f"input{suffix}", record_index=2)
    failure = ParseFailure(
        code=ParseFailureCode.RECORD_PARSE_FAILED,
        message="Record 2 could not be parsed.",
        source_locator=failure_locator,
    )
    service = _MolecularServiceFake(_conversion_outcome(result, failure=failure))
    widget = MolecularConversionModule(service=service)
    widget.show()
    source = tmp_path / f"input{suffix}"

    assert widget.load_source(source)
    qapp.processEvents()

    assert service.conversion_commands == [MolecularConversionCommand(source_path=str(source))]
    _assert_molecular_metadata(widget)
    assert _label(widget, "molecularFailureSummary").text() == "1 conversion failure(s)"
    assert widget.findChild(QSvgWidget, "molecularStructurePreview") is not None
    confidence = _label(widget, "molecularConfidenceWarning")
    if suffix == ".pdb":
        assert confidence.isVisible()
        assert "curated template" in confidence.text()
    else:
        assert not confidence.isVisible()
    _dispose(widget, qapp)


def test_molecular_gui_exposes_all_exports_through_typed_service(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    result = _conversion()
    service = _MolecularServiceFake(_conversion_outcome(result))
    widget = MolecularConversionModule(service=service)
    widget.load_source(tmp_path / "molecules.sdf")

    for export_format in ("smi", "csv", "xlsx"):
        destination = tmp_path / f"molecules.{export_format}"
        assert widget.export_records(destination, export_format)

    assert [(item.format, Path(item.output_path).suffix) for item in service.export_commands] == [
        ("smi", ".smi"),
        ("csv", ".csv"),
        ("xlsx", ".xlsx"),
    ]
    assert all(item.records == (result,) for item in service.export_commands)
    assert {
        _button(widget, f"molecularExport{item.upper()}Button").text()
        for item in ("smi", "csv", "xlsx")
    } == {"Export SMI", "Export CSV", "Export XLSX"}
    _dispose(widget, qapp)


def test_new_or_failed_conversion_clears_stale_preview_and_export_state(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    result = _conversion()
    service = _MolecularServiceFake(_conversion_outcome(result))
    widget = MolecularConversionModule(service=service)
    assert widget.load_source(tmp_path / "first.sdf")
    failure = ParseFailure(
        code=ParseFailureCode.RECORD_PARSE_FAILED,
        message="No valid molecule.",
        source_locator=SourceLocator(source_path="failed.sdf", record_index=1),
    )
    service.outcome = MolecularConversionOutcome.from_batch(
        ConversionBatchResult(
            source_path="failed.sdf",
            source_format=SourceFormat.SDF,
            outcomes=(ConversionOutcome(source_locator=failure.source_locator, failure=failure),),
        )
    )

    assert widget.load_source(tmp_path / "failed.sdf")
    assert _label(widget, "molecularIdValue").text() == "—"
    assert not _label(widget, "molecularConfidenceWarning").isVisible()
    assert not widget.export_records(tmp_path / "stale.csv", "csv")

    service.conversion_error = RuntimeError("private parser details")
    assert not widget.load_source(tmp_path / "error.sdf")
    assert widget.conversion_outcome is None
    assert _label(widget, "molecularStatusMessage").text() == (
        "The molecular source could not be converted."
    )
    _dispose(widget, qapp)


class _ConformerApplicationFake:
    def __init__(self) -> None:
        self.setup_commands: list[ConformerSetupCommand] = []
        self.workload_commands: list[ConformerWorkloadCommand] = []

    def configure_conformers(self, command: ConformerSetupCommand):
        self.setup_commands.append(command)
        return MolecularWorkflowService().configure_conformers(command)

    def estimate_conformer_workload(self, command: ConformerWorkloadCommand):
        self.workload_commands.append(command)
        return MolecularWorkflowService().estimate_conformer_workload(command)


class _JobServiceFake:
    def __init__(self) -> None:
        self.submitted: list[ConformerBatchCommand] = []
        self.resumed: list[ConformerBatchCommand] = []
        self.cancelled: list[str] = []
        self.snapshot: JobSnapshot | None = None

    def submit(self, command: ConformerBatchCommand) -> str:
        self.submitted.append(command)
        return "job-001"

    def resume(self, command: ConformerBatchCommand) -> str:
        self.resumed.append(command)
        return "job-002"

    def cancel(self, job_id: str) -> JobSnapshot:
        self.cancelled.append(job_id)
        return _snapshot(job_id, JobStatus.CANCELLED, completed=1, total=2)

    def status(self, job_id: str) -> JobSnapshot:
        assert self.snapshot is not None
        return self.snapshot


def _snapshot(
    job_id: str,
    status: JobStatus,
    *,
    completed: int,
    total: int,
) -> JobSnapshot:
    event = JobProgressEvent(
        timestamp=datetime(2026, 9, 4, tzinfo=UTC),
        job_id=job_id,
        completed_units=completed,
        total_units=total,
        message=f"Completed {completed} of {total} parents.",
        current_entity_id="MOL01",
    )
    return JobSnapshot(
        job_id=job_id,
        job_type="conformer.batch",
        status=status,
        dispatch_mode=DispatchMode.PROCESS,
        worker_count=3,
        submitted_at=datetime(2026, 9, 4, tzinfo=UTC),
        completed_units=completed,
        total_units=total,
        message=event.message,
        current_entity_id=event.current_entity_id,
        progress_events=(event,),
        result_payload={
            "cancelled": status is JobStatus.CANCELLED,
            "completed_parent_count": completed,
        },
    )


@pytest.fixture
def conformer_widget(
    qapp: QApplication,
) -> Iterator[tuple[ConformerGenerationModule, _JobServiceFake]]:
    job_service = _JobServiceFake()
    widget = ConformerGenerationModule(
        application_service=_ConformerApplicationFake(),
        job_service=job_service,
        confirmation_callback=lambda _estimate: True,
        large_job_threshold=1_000_000,
    )
    widget.set_batch_context(
        records=(_batch_parent(),),
        project_root="project",
        output_locator="artifacts/conformers",
        checkpoint_locator="checkpoints/conformers.json",
        run_id="run-001",
    )
    widget.show()
    qapp.processEvents()
    yield widget, job_service
    _dispose(widget, qapp)


def test_conformer_standard_and_advanced_expose_only_real_core_options(
    conformer_widget: tuple[ConformerGenerationModule, _JobServiceFake],
) -> None:
    widget, _ = conformer_widget

    assert _spin(widget, "conformerMaxCount").value() == 500
    assert _spin(widget, "conformerSeed").value() == 20240517
    assert _combo(widget, "conformerMinimization").currentData() == "auto"
    assert _spin(widget, "conformerWorkers").specialValueText() == "Auto (CPU - 1)"
    assert not _check(widget, "conformerAllowMultifragment").isChecked()
    assert not _check(widget, "conformerRetainUnminimized").isChecked()
    assert "ETKDGv3" in _label(widget, "conformerEmbeddingPolicy").text()
    assert "chirality" in _label(widget, "conformerEmbeddingPolicy").text().lower()
    assert "ring" in _label(widget, "conformerEmbeddingPolicy").text().lower()
    assert widget.findChild(QCheckBox, "conformerEditableRingOption") is None

    setup = widget.current_setup()

    assert setup.batch_config.conformer_config.max_conformers == 500
    assert setup.batch_config.conformer_config.master_seed == 20240517
    assert setup.batch_config.conformer_config.num_threads == 1
    assert setup.worker_policy == "auto"
    assert setup.embedding_method == "ETKDGv3"
    assert setup.enforce_chirality is True


def test_workload_estimate_uses_explicit_typed_inputs_and_units(
    conformer_widget: tuple[ConformerGenerationModule, _JobServiceFake],
) -> None:
    widget, _ = conformer_widget
    widget.set_workload_inputs(
        molecule_count=10,
        microspecies_per_molecule=2,
        stereoisomers_per_microspecies=3,
        sampled_bytes_per_structure=4096,
    )

    estimate = widget.refresh_estimate()

    assert estimate is not None
    assert estimate.structure_count == 10 * 2 * 3 * 500
    assert estimate.estimated_storage_bytes == estimate.structure_count * 4096
    assert estimate.storage_basis == "sample"
    text = _label(widget, "conformerWorkloadEstimate").text()
    assert "30,000 structures" in text
    assert "MiB" in text
    assert "10 molecules × 2 microspecies × 3 stereoisomers × 500 conformers" in text


def test_large_workload_cannot_submit_without_explicit_confirmation(
    qapp: QApplication,
) -> None:
    job_service = _JobServiceFake()
    widget = ConformerGenerationModule(
        application_service=_ConformerApplicationFake(),
        job_service=job_service,
        confirmation_callback=None,
        large_job_threshold=10,
    )
    widget.set_batch_context(
        records=(_batch_parent(),),
        project_root="project",
        output_locator="artifacts/conformers",
        checkpoint_locator="checkpoints/conformers.json",
        run_id="run-001",
    )
    widget.set_workload_inputs(
        molecule_count=1,
        microspecies_per_molecule=1,
        stereoisomers_per_microspecies=1,
    )

    assert widget.submit() is None
    assert job_service.submitted == []
    assert "confirmation" in _label(widget, "conformerStatusMessage").text().lower()
    _dispose(widget, qapp)


def test_confirmed_submit_builds_canonical_command_and_prevents_parallel_resubmit(
    conformer_widget: tuple[ConformerGenerationModule, _JobServiceFake],
) -> None:
    widget, job_service = conformer_widget

    assert widget.submit() == "job-001"
    assert isinstance(job_service.submitted[0], ConformerBatchCommand)
    assert job_service.submitted[0].config.conformer_config.max_conformers == 500
    assert job_service.submitted[0].checkpoint_locator == "checkpoints/conformers.json"
    assert widget.submit() is None
    assert len(job_service.submitted) == 1


def test_lazy_owned_job_service_rebuilds_when_worker_policy_changes(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pharmvalidate.application import services as services_module

    created: list[_OwnedJobServiceFake] = []

    def _factory(*, max_workers):
        service = _OwnedJobServiceFake(max_workers=max_workers, serial=len(created) + 1)
        created.append(service)
        return service

    monkeypatch.setattr(services_module, "ConformerJobService", _factory)
    widget = ConformerGenerationModule(
        application_service=_ConformerApplicationFake(),
        large_job_threshold=1_000_000,
    )
    widget.set_batch_context(
        records=(_batch_parent(),),
        project_root=str(tmp_path),
        output_locator="artifacts/conformers",
        checkpoint_locator="checkpoints/conformers.json",
        run_id="run-001",
    )

    assert widget.submit() == "job-1"
    assert widget.cancel() is not None
    _spin(widget, "conformerWorkers").setValue(4)
    assert widget.submit() == "job-2"

    assert [item.max_workers for item in created] == ["auto", 4]
    assert created[0].shutdown_wait is False
    _dispose(widget, qapp)


def test_new_job_clears_previous_progress_partials_and_qc(
    conformer_widget: tuple[ConformerGenerationModule, _JobServiceFake],
) -> None:
    widget, job_service = conformer_widget
    widget.submit()
    job_service.snapshot = _snapshot("job-001", JobStatus.RUNNING, completed=1, total=2)
    widget.refresh_status()
    widget.set_qc_records((_qc_record("conf-1", -1.5),), job_id="job-001")
    widget.cancel()

    assert widget.resume() == "job-002"

    assert _label(widget, "conformerProgressMessage").text() == ""
    assert _label(widget, "conformerPartialResults").text() == ""
    assert _label(widget, "conformerQcPosition").text() == "0 / 0"
    preview = widget.findChild(QPlainTextEdit, "conformerQcPreview")
    table = widget.findChild(QTableWidget, "conformerQcMetadata")
    assert preview is not None and preview.toPlainText() == ""
    assert table is not None and table.item(0, 1) is None


def test_cancel_status_and_resume_use_job_manager_checkpoint_protocol(
    conformer_widget: tuple[ConformerGenerationModule, _JobServiceFake],
) -> None:
    widget, job_service = conformer_widget
    assert widget.submit() == "job-001"
    job_service.snapshot = _snapshot("job-001", JobStatus.RUNNING, completed=1, total=2)

    refreshed = widget.refresh_status()
    assert refreshed is not None and refreshed.status is JobStatus.RUNNING
    assert _label(widget, "conformerProgressMessage").text() == (
        "Completed 1 of 2 parents. — MOL01"
    )
    assert _label(widget, "conformerPartialResults").text() == "Completed parents: 1 / 2"

    cancelled = widget.cancel()
    assert cancelled is not None and cancelled.status is JobStatus.CANCELLED
    assert job_service.cancelled == ["job-001"]
    assert widget.resume() == "job-002"
    assert job_service.resumed == job_service.submitted


def test_stale_job_status_and_qc_records_are_rejected(
    conformer_widget: tuple[ConformerGenerationModule, _JobServiceFake],
) -> None:
    widget, job_service = conformer_widget
    widget.submit()
    job_service.snapshot = _snapshot("stale-job", JobStatus.COMPLETED, completed=2, total=2)

    assert widget.refresh_status() is None
    assert "stale" in _label(widget, "conformerStatusMessage").text().lower()
    assert not widget.set_qc_records((_qc_record("conf-1", -1.5),), job_id="stale-job")


def test_qc_viewer_navigates_typed_conformer_metadata_and_preview(
    conformer_widget: tuple[ConformerGenerationModule, _JobServiceFake],
) -> None:
    widget, _ = conformer_widget
    widget.submit()
    records = (_qc_record("conf-1", -1.5), _qc_record("conf-2", -0.5))

    assert widget.set_qc_records(records, job_id="job-001")
    table = widget.findChild(QTableWidget, "conformerQcMetadata")
    preview = widget.findChild(QPlainTextEdit, "conformerQcPreview")
    assert table is not None and preview is not None
    first_id = table.item(0, 1)
    first_energy = table.item(4, 1)
    assert first_id is not None and first_id.text() == "conf-1"
    assert first_energy is not None and first_energy.text() == "-1.500 kcal/mol"
    assert "3D coordinate summary" in preview.toPlainText()

    _button(widget, "conformerQcNextButton").click()

    second_id = table.item(0, 1)
    second_energy = table.item(4, 1)
    assert second_id is not None and second_id.text() == "conf-2"
    assert second_energy is not None and second_energy.text() == "-0.500 kcal/mol"
    assert _label(widget, "conformerQcPosition").text() == "2 / 2"


def test_gui_modules_defer_application_and_never_import_scientific_or_job_layers() -> None:
    root = Path(__file__).parents[2] / "src" / "pharmvalidate" / "gui" / "modules"
    forbidden = (
        "pharmvalidate.chemistry",
        "pharmvalidate.adapters",
        "pharmvalidate.jobs",
        "pharmvalidate.projects",
    )
    for module_name in ("molecular_conversion.py", "conformers.py"):
        tree = ast.parse((root / module_name).read_text(encoding="utf-8"))
        imports = tuple(
            node.module
            for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module is not None
        )
        assert not any(name.startswith(forbidden) for name in imports)
        assert not any(name.startswith("pharmvalidate.application") for name in imports)


def _qc_record(conformer_id: str, energy: float) -> ConformerQcRecord:
    return ConformerQcRecord(
        conformer_id=conformer_id,
        parent_id="MOL01",
        microspecies_id="MOL01__ms01",
        stereoisomer_id="MOL01__ms01__st01",
        energy_kcal_mol=energy,
        delta_energy_kcal_mol=energy + 1.5,
        minimizer="mmff94s",
        preview_kind="3d_coordinates",
        preview_text="3D coordinate summary: 3 atoms; bounding box 2.1 × 1.4 × 0.8 Å",
    )


class _OwnedJobServiceFake(_JobServiceFake):
    def __init__(self, *, max_workers: int | str, serial: int) -> None:
        super().__init__()
        self.max_workers = max_workers
        self.serial = serial
        self.shutdown_wait: bool | None = None

    def submit(self, command: ConformerBatchCommand) -> str:
        self.submitted.append(command)
        return f"job-{self.serial}"

    def cancel(self, job_id: str) -> JobSnapshot:
        self.cancelled.append(job_id)
        return _snapshot(job_id, JobStatus.CANCELLED, completed=0, total=1)

    def shutdown(self, *, wait: bool) -> None:
        self.shutdown_wait = wait


def _assert_molecular_metadata(widget: MolecularConversionModule) -> None:
    expected = {
        "molecularIdValue": "MOL01",
        "molecularCanonicalSmilesValue": "CCO",
        "molecularIsomericSmilesValue": "CCO",
        "molecularAtomCountValue": "3",
        "molecularHeavyAtomCountValue": "3",
        "molecularFormalChargeValue": "0",
        "molecularStereoCountValue": "0",
    }
    assert {name: _label(widget, name).text() for name in expected} == expected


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


def _label(widget, object_name: str) -> QLabel:
    item = widget.findChild(QLabel, object_name)
    assert item is not None
    return item


def _spin(widget, object_name: str) -> QSpinBox:
    item = widget.findChild(QSpinBox, object_name)
    assert item is not None
    return item


def _combo(widget, object_name: str) -> QComboBox:
    item = widget.findChild(QComboBox, object_name)
    assert item is not None
    return item


def _check(widget, object_name: str) -> QCheckBox:
    item = widget.findChild(QCheckBox, object_name)
    assert item is not None
    return item


def _button(widget, object_name: str) -> QPushButton:
    item = widget.findChild(QPushButton, object_name)
    assert item is not None
    return item


def _dispose(widget, qapp: QApplication) -> None:
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
