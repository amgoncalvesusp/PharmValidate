from __future__ import annotations

import ast
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QCheckBox, QLabel, QTableWidget

from pharmvalidate.application.project_lifecycle import (
    ProjectLifecycleError,
    ProjectLifecycleService,
    ReportExportCommand,
    ReportExportInputs,
    ReportExportService,
    SaveProjectStateCommand,
)
from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.domain.plots import ExportFormat, PlotType
from pharmvalidate.domain.validation import ValidationInput
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.main_window import MainWindow
from pharmvalidate.gui.modules.projects import ProjectManagerModule
from pharmvalidate.gui.modules.reports import ReportExportModule
from pharmvalidate.plotting import get_plot_preset
from pharmvalidate.projects import (
    ArtifactReference,
    ProjectManifest,
    ProjectMetadata,
    ProvenanceReference,
    WarningReference,
)
from pharmvalidate.reports import MethodsTextProject, RocMethods
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.roc import run_roc_analysis


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


def _manifest(*, run_id: str = "run-001") -> ProjectManifest:
    return ProjectManifest(
        metadata=ProjectMetadata(
            name="Project lifecycle",
            inventor="Adriano Marques Gonçalves",
            affiliation="UNIARA",
        ),
        settings={
            "selected_run_id": run_id,
            "run_configurations": {
                run_id: {"score_direction": "higher_is_better", "threshold": 0.42}
            },
        },
        run_ids=(run_id,),
    )


def _save_command(root: Path, manifest: ProjectManifest) -> SaveProjectStateCommand:
    return SaveProjectStateCommand(
        project_root=root,
        project_id=manifest.metadata.project_id,
        manifest=manifest,
    )


def test_create_open_save_are_project_bound_and_preserve_required_attribution(
    tmp_path: Path,
) -> None:
    service = ProjectLifecycleService()
    session = service.create_project(tmp_path / "project", name="  Validation study  ")

    assert session.manifest.metadata.name == "Validation study"
    assert session.manifest.metadata.inventor == "Adriano Marques Gonçalves"
    assert session.manifest.metadata.affiliation == "UNIARA"

    updated = session.manifest.model_copy(update={"settings": {"theme": "dark"}})
    saved = service.save_project(_save_command(session.root, updated))
    reopened = ProjectLifecycleService().open_project(session.root)
    assert saved.manifest == reopened.manifest == updated

    other = ProjectLifecycleService().create_project(tmp_path / "other", name="Other")
    with pytest.raises(ProjectLifecycleError, match="active project"):
        service.save_project(_save_command(other.root, other.manifest))

    changed_attribution = updated.model_copy(
        update={"metadata": updated.metadata.model_copy(update={"inventor": "Someone Else"})}
    )
    with pytest.raises(ProjectLifecycleError, match="attribution"):
        service.save_project(_save_command(session.root, changed_attribution))


def test_open_invalid_project_is_typed_and_does_not_replace_active_session(tmp_path: Path) -> None:
    service = ProjectLifecycleService()
    active = service.create_project(tmp_path / "active", name="Active")
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "project.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(ProjectLifecycleError, match="could not be opened"):
        service.open_project(broken)
    assert service.session == active


def test_duplicate_analysis_copies_only_scientific_configuration_into_unique_new_runs(
    tmp_path: Path,
) -> None:
    service = ProjectLifecycleService()
    created = service.create_project(tmp_path / "project", name="Duplicate")
    source = _manifest()
    source = source.model_copy(update={"metadata": created.manifest.metadata})
    source = source.model_copy(
        update={
            "artifacts": (
                ArtifactReference(
                    artifact_id="roc",
                    kind="plot",
                    locator="artifacts/roc.tiff",
                    run_id="run-001",
                ),
            ),
            "warnings": (
                WarningReference(
                    warning_id="warning-1",
                    code="CHECK_DATA",
                    message="Review data.",
                    run_id="run-001",
                ),
            ),
            "provenance_references": (
                ProvenanceReference(
                    provenance_id="prov-1",
                    locator="provenance/run-001.json",
                    run_id="run-001",
                ),
            ),
        }
    )
    (created.root / "artifacts").mkdir()
    (created.root / "provenance").mkdir()
    (created.root / "artifacts" / "roc.tiff").write_bytes(b"scientific artifact")
    (created.root / "provenance" / "run-001.json").write_text("{}", encoding="utf-8")
    service.save_project(_save_command(created.root, source))

    first = service.duplicate_analysis("run-001")
    second = service.duplicate_analysis("run-001")
    new_ids = first.manifest.run_ids[-1], second.manifest.run_ids[-1]

    assert new_ids[0] != new_ids[1]
    assert all(UUID(value) for value in new_ids)
    configs = second.manifest.settings["run_configurations"]
    assert isinstance(configs, Mapping)
    assert configs[new_ids[0]] == configs[new_ids[1]] == configs["run-001"]
    assert second.manifest.artifacts == source.artifacts
    assert second.manifest.warnings == source.warnings
    assert second.manifest.provenance_references == source.provenance_references
    assert all(item.run_id not in new_ids for item in second.manifest.artifacts)


def test_portable_copy_is_complete_and_refuses_overwrite(tmp_path: Path) -> None:
    service = ProjectLifecycleService()
    session = service.create_project(tmp_path / "project", name="Portable")
    artifact_path = session.root / "artifacts" / "input.csv"
    artifact_path.parent.mkdir()
    artifact_path.write_text("id,class\nA,active\n", encoding="utf-8")
    manifest = session.manifest.model_copy(
        update={
            "run_ids": ("run-001",),
            "artifacts": (
                ArtifactReference(
                    artifact_id="input",
                    kind="dataset_csv",
                    locator="artifacts/input.csv",
                    run_id="run-001",
                ),
            ),
        }
    )
    service.save_project(_save_command(session.root, manifest))
    destination = tmp_path / "copy.pharmvalidate.zip"

    bundle = service.save_portable_copy(destination, input_artifact_ids=("input",))
    digest = sha256(destination.read_bytes()).hexdigest()
    with pytest.raises(ProjectLifecycleError, match="already exists"):
        service.save_portable_copy(destination, input_artifact_ids=("input",))
    assert bundle.path == destination.resolve()
    assert sha256(destination.read_bytes()).hexdigest() == digest
    with pytest.raises(ProjectLifecycleError, match="not portable"):
        service.save_portable_copy(tmp_path / "CON.zip", input_artifact_ids=("input",))


class _Resumer:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, str]] = []

    def resume(self, project_root: Path, run_id: str) -> str:
        self.calls.append((project_root, run_id))
        return "job-resumed"


def test_resume_rejects_cross_project_or_unknown_run_and_routes_known_run(tmp_path: Path) -> None:
    resumer = _Resumer()
    service = ProjectLifecycleService(job_resumer=resumer)
    session = service.create_project(tmp_path / "project", name="Resume")
    manifest = session.manifest.model_copy(update={"run_ids": ("run-001",)})
    service.save_project(_save_command(session.root, manifest))

    assert service.resume_interrupted_job("run-001") == "job-resumed"
    assert resumer.calls == [(session.root, "run-001")]
    with pytest.raises(ProjectLifecycleError, match="Unknown run"):
        service.resume_interrupted_job("run-other")


def test_gui_autosave_changes_only_manifest_and_keeps_exported_tiff_hash(
    qapp: QApplication, tmp_path: Path
) -> None:
    service = ProjectLifecycleService()
    session = service.create_project(tmp_path / "project", name="Autosave")
    tiff = session.root / "exports" / "roc.tiff"
    tiff.parent.mkdir()
    from pharmvalidate.application.plot_editor import (
        PlotApplicationService,
        PlotExportCommand,
        PlotSource,
    )

    plot_service = PlotApplicationService()
    source = PlotSource(plot_type=PlotType.ROC, payload=run_roc_analysis(_validation_input()))
    spec = get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={"export_format": ExportFormat.TIFF, "dpi": 300}
    )
    plot_service.export_plot(PlotExportCommand(source=source, specification=spec, destination=tiff))
    before = sha256(tiff.read_bytes()).hexdigest()

    widget = ProjectManagerModule(application_service=service, autosave_delay_ms=10)
    changed = session.manifest.model_copy(update={"settings": {"note": "changed"}})
    widget.schedule_autosave(changed)
    _wait_until(qapp, lambda: service.session is not None and service.session.manifest == changed)

    assert sha256(tiff.read_bytes()).hexdigest() == before
    assert tuple(tiff.parent.iterdir()) == (tiff,)
    widget.shutdown()


class _ProjectServiceFake:
    def __init__(self, root: Path, manifest: ProjectManifest) -> None:
        self.session = SimpleNamespace(root=root.resolve(), manifest=manifest)
        self.saved: list[SaveProjectStateCommand] = []
        self.opened: list[Path] = []
        self.created: list[tuple[Path, str, str | None]] = []
        self.bundles: list[tuple[Path, tuple[str, ...]]] = []
        self.duplicated: list[str] = []
        self.resumed: list[str] = []
        self.fail_save = False

    def save_project(self, command: SaveProjectStateCommand):
        if self.fail_save:
            raise ProjectLifecycleError("save failed")
        self.saved.append(command)
        self.session = SimpleNamespace(
            root=command.project_root.resolve(), manifest=command.manifest
        )
        return self.session

    def open_project(self, root: Path):
        self.opened.append(root)
        return self.session

    def create_project(self, root: Path, *, name: str, description: str | None = None):
        self.created.append((root, name, description))
        return self.session

    def save_portable_copy(self, destination: Path, *, input_artifact_ids: tuple[str, ...]):
        self.bundles.append((destination, input_artifact_ids))
        return SimpleNamespace(path=destination)

    def duplicate_analysis(self, source_run_id: str):
        self.duplicated.append(source_run_id)
        return self.session

    def resume_interrupted_job(self, run_id: str) -> str:
        self.resumed.append(run_id)
        return "resumed"


def test_project_manager_routes_lifecycle_and_selected_run_actions(
    qapp: QApplication, tmp_path: Path
) -> None:
    manifest = _manifest()
    fake = _ProjectServiceFake(tmp_path, manifest)
    widget = ProjectManagerModule(application_service=fake)
    resumed: list[str] = []
    widget.job_resumed.connect(resumed.append)

    assert widget.create_project(tmp_path / "new", name="New", description="Study")
    assert widget.open_project(tmp_path / "open")
    assert widget.save_portable_copy(tmp_path / "bundle.zip", input_artifact_ids=("input",))
    history = widget.findChild(QTableWidget, "runHistoryTable")
    assert history is not None
    history.selectRow(0)
    assert widget.duplicate_analysis()
    assert widget.resume_interrupted_job() == "resumed"

    assert fake.created == [(tmp_path / "new", "New", "Study")]
    assert fake.opened == [tmp_path / "open"]
    assert fake.bundles == [(tmp_path / "bundle.zip", ("input",))]
    assert fake.duplicated == fake.resumed == ["run-001"]
    assert resumed == ["resumed"]
    assert widget.shutdown() is True


def test_stale_autosave_is_discarded_after_external_project_switch(
    qapp: QApplication, tmp_path: Path
) -> None:
    manifest = _manifest()
    fake = _ProjectServiceFake(tmp_path / "first", manifest)
    widget = ProjectManagerModule(application_service=fake, autosave_delay_ms=10)
    errors: list[str] = []
    widget.operation_failed.connect(errors.append)
    widget.schedule_autosave(manifest.model_copy(update={"settings": {"revision": 2}}))
    fake.session = SimpleNamespace(root=(tmp_path / "second").resolve(), manifest=manifest)

    _wait_until(qapp, lambda: bool(errors))
    assert fake.saved == []
    assert "Stale autosave" in errors[-1]
    assert widget.shutdown() is True


def test_autosave_is_debounced_flushed_on_shutdown_and_never_writes_after_close(
    qapp: QApplication, tmp_path: Path
) -> None:
    manifest = _manifest()
    fake = _ProjectServiceFake(tmp_path, manifest)
    widget = ProjectManagerModule(application_service=fake, autosave_delay_ms=20)
    first = manifest.model_copy(update={"settings": {"revision": 1}})
    latest = manifest.model_copy(update={"settings": {"revision": 2}})

    widget.schedule_autosave(first)
    widget.schedule_autosave(latest)
    _wait_until(qapp, lambda: len(fake.saved) == 1)
    assert fake.saved[0].manifest == latest

    final = latest.model_copy(update={"settings": {"revision": 3}})
    widget.schedule_autosave(final)
    widget.shutdown()
    assert [item.manifest for item in fake.saved] == [latest, final]
    widget.schedule_autosave(first)
    _wait(qapp, 40)
    assert len(fake.saved) == 2


def test_autosave_failure_is_visible_and_blocks_project_switch(
    qapp: QApplication, tmp_path: Path
) -> None:
    manifest = _manifest()
    fake = _ProjectServiceFake(tmp_path, manifest)
    fake.fail_save = True
    widget = ProjectManagerModule(application_service=fake, autosave_delay_ms=100)
    messages: list[str] = []
    widget.operation_failed.connect(messages.append)
    widget.schedule_autosave(manifest.model_copy(update={"settings": {"dirty": True}}))

    assert widget.open_project(tmp_path / "other") is None
    assert fake.opened == []
    assert messages and "could not be saved" in messages[-1]
    status = widget.findChild(QLabel, "projectStatusMessage")
    assert status is not None and "could not be saved" in status.text()
    assert widget.shutdown() is False


class _ReportServiceFake:
    def __init__(self) -> None:
        self.commands: list[ReportExportCommand] = []

    def export(self, command: ReportExportCommand) -> Path:
        self.commands.append(command)
        return command.destination


@pytest.mark.parametrize(
    ("kind", "suffix"),
    [("pdf", ".pdf"), ("html", ".html"), ("workbook", ".xlsx"), ("methods", ".md")],
)
def test_report_controls_route_all_formats_and_provenance_toggle(
    qapp: QApplication, tmp_path: Path, kind: str, suffix: str
) -> None:
    service = _ReportServiceFake()
    widget = ReportExportModule(application_service=service)
    provenance = widget.findChild(QCheckBox, "includeProvenanceCheckBox")
    assert provenance is not None
    provenance.setChecked(False)

    result = widget.export_report(kind, tmp_path / f"report{suffix}")

    assert result == tmp_path / f"report{suffix}"
    assert service.commands[-1].kind == kind
    assert service.commands[-1].include_full_provenance is False


def test_real_report_service_writes_workbook_and_methods_without_replacement(
    tmp_path: Path,
) -> None:
    manifest = _manifest()
    inputs = ReportExportInputs(
        report=None,
        workbook=manifest,
        methods=MethodsTextProject(
            title="Validation", roc=RocMethods(delong_confidence_level=0.95)
        ),
    )
    service = ReportExportService(inputs)
    workbook = tmp_path / "analysis.xlsx"
    methods = tmp_path / "methods.md"

    assert service.export(ReportExportCommand(kind="workbook", destination=workbook)).is_file()
    assert service.export(ReportExportCommand(kind="methods", destination=methods)).is_file()
    original = methods.read_bytes()
    with pytest.raises(ProjectLifecycleError, match="already exists"):
        service.export(ReportExportCommand(kind="methods", destination=methods))
    assert methods.read_bytes() == original


def test_report_service_requires_validated_report_evidence_for_pdf_and_html(
    tmp_path: Path,
) -> None:
    service = ReportExportService(
        ReportExportInputs(report=None, workbook=_manifest(), methods=None)
    )
    commands = (
        ReportExportCommand(kind="pdf", destination=tmp_path / "x.pdf"),
        ReportExportCommand(kind="html", destination=tmp_path / "x.html"),
    )
    for command in commands:
        with pytest.raises(ProjectLifecycleError, match="No validated evidence"):
            service.export(command)


class _WorkflowService:
    def plan_module(self, module_id) -> None:
        del module_id


def test_main_window_integrates_project_and_report_actions_and_flushes_autosave(
    qapp: QApplication, tmp_path: Path
) -> None:
    manifest = _manifest()
    project = _ProjectServiceFake(tmp_path, manifest)
    report = _ReportServiceFake()
    window = MainWindow(service=_WorkflowService(), project_service=project, report_service=report)
    action_names = {item.objectName() for item in window.findChildren(QAction)}
    portable_requests: list[bool] = []
    report_requests: list[str] = []
    create_requests: list[bool] = []
    open_requests: list[bool] = []
    window.project_manager.create_destination_requested.connect(
        lambda: create_requests.append(True)
    )
    window.project_manager.open_destination_requested.connect(lambda: open_requests.append(True))
    window.project_manager.portable_copy_destination_requested.connect(
        lambda: portable_requests.append(True)
    )
    window.report_exporter.export_destination_requested.connect(report_requests.append)

    assert {
        "saveProjectAction",
        "savePortableCopyAction",
        "duplicateAnalysisAction",
        "resumeInterruptedJobAction",
        "exportPdfReportAction",
        "exportHtmlReportAction",
        "exportWorkbookAction",
        "exportMethodsTextAction",
    } <= action_names
    window.findChild(QAction, "savePortableCopyAction").trigger()  # type: ignore[union-attr]
    window.findChild(QAction, "newProjectAction").trigger()  # type: ignore[union-attr]
    window.findChild(QAction, "openProjectAction").trigger()  # type: ignore[union-attr]
    window.findChild(QAction, "exportPdfReportAction").trigger()  # type: ignore[union-attr]
    window.findChild(QAction, "exportHtmlReportAction").trigger()  # type: ignore[union-attr]
    assert portable_requests == [True]
    assert create_requests == [True]
    assert open_requests == [True]
    assert report_requests == ["pdf", "html"]
    assert window.findChild(QTableWidget, "runHistoryTable") is not None
    window.findChild(QAction, "saveProjectAction").trigger()  # type: ignore[union-attr]
    assert fake_saved_manifest(project.saved[-1]) == manifest
    project.saved.clear()
    window.project_manager.schedule_autosave(manifest)
    window.close()
    assert len(project.saved) == 1
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def fake_saved_manifest(command: SaveProjectStateCommand) -> ProjectManifest:
    return command.manifest


def test_project_gui_modules_keep_project_report_and_scientific_layers_behind_application() -> None:
    gui_root = Path(__file__).parents[2] / "src" / "pharmvalidate" / "gui"
    for name in ("modules/projects.py", "modules/reports.py"):
        tree = ast.parse((gui_root / name).read_text(encoding="utf-8"))
        imports = {
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        }
        assert not {
            "pharmvalidate.projects",
            "pharmvalidate.reports",
            "pharmvalidate.plotting",
            "pharmvalidate.validation",
        }.intersection(imports)


def _validation_input() -> ValidationInput:
    parents = []
    for index, (active, score) in enumerate(((True, 0.9), (False, 0.1))):
        observation = PharmacophoreObservation(
            parent_molecule_id=f"parent-{index}",
            experimental_class=DatasetClass.ACTIVE if active else DatasetClass.DECOY,
            score=score,
            hit_status=HitStatus.HIT,
            result_state=ResultState.VALID_SCORE,
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="results.csv",
                source_sha256=f"{index + 1:064x}",
                source_format=DatasetSourceFormat.CSV,
                header_row=1,
                source_row_number=index + 2,
                adapter_name="project-lifecycle-test",
                adapter_version="1.0.0",
                adapter_schema_version="1",
                score_direction=ScoreDirection.HIGHER_IS_BETTER,
                column_mapping=ColumnMapping(
                    molecule_id="Molecule",
                    experimental_class="Class",
                    score="Score",
                    result_state="State",
                ),
            ),
        )
        parents.append(collapse_to_parent([observation], AggregationPolicy())[0])
    return ValidationInput.from_parent_results(parents)


def _wait(qapp: QApplication, milliseconds: int) -> None:
    from PySide6.QtTest import QTest

    QTest.qWait(milliseconds)
    qapp.processEvents()


def _wait_until(qapp: QApplication, predicate, timeout_ms: int = 2_000) -> None:
    elapsed = 0
    while not predicate():
        assert elapsed < timeout_ms
        _wait(qapp, 10)
        elapsed += 10
