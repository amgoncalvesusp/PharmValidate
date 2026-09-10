from __future__ import annotations

from importlib.resources import files
from pathlib import Path
from typing import Protocol, cast

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QDockWidget,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QProgressBar,
    QStatusBar,
    QToolBar,
)

from .modules.projects import ProjectLifecycleProtocol, ProjectManagerModule
from .modules.reports import ReportExportModule, ReportExportProtocol
from .workspace import NavigationDestination, WorkflowModulePlanningService, Workspace


class LifecycleDialogProvider(Protocol):
    def create_project(self) -> tuple[Path, str, str | None] | None: ...

    def open_project(self) -> Path | None: ...

    def portable_copy(self) -> Path | None: ...

    def report_destination(self, kind: str) -> Path | None: ...


class MainWindow(QMainWindow):
    navigation_requested = Signal(object)
    tool_launch_requested = Signal(object)

    def __init__(
        self,
        *,
        service: WorkflowModulePlanningService,
        project_service: ProjectLifecycleProtocol | None = None,
        report_service: ReportExportProtocol | None = None,
        dialog_provider: LifecycleDialogProvider | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("mainWindow")
        self.setWindowTitle("PharmValidate")
        self.setWindowIcon(
            QIcon(str(files("pharmvalidate").joinpath("resources/icons/pharmvalidate.svg")))
        )
        self.resize(960, 640)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self.workspace = Workspace(service=service, parent=self)
        self.setCentralWidget(self.workspace)
        from .validation_flow import ValidationFlow

        self.project_manager = ProjectManagerModule(self, application_service=project_service)
        self.report_exporter = ReportExportModule(
            self,
            application_service=report_service,
            context_provider=self.project_manager.active_context,
            session_provider=lambda: self.project_manager.session,
            evidence_source=lambda session, run_id: self.validation_flow.report_evidence(
                session, run_id
            ),
        )
        self.validation_flow = ValidationFlow(self)
        from .chemistry_flow import ChemistryFlow

        self.chemistry_flow = ChemistryFlow(self)
        from .dataset_flow import DatasetFlow

        self.dataset_flow = DatasetFlow(self)
        self._dialog_provider = dialog_provider or _QtLifecycleDialogs(self)
        self._build_lifecycle_docks()
        self._actions = self._create_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_status_area()
        self._connect_workspace()
        self._connect_guide()

    def set_job_progress(self, *, completed: int, total: int, message: str = "") -> None:
        if isinstance(completed, bool) or isinstance(total, bool):
            raise TypeError("Job progress values must be integers.")
        if total <= 0 or completed < 0 or completed > total:
            raise ValueError("Job progress requires 0 <= completed <= total and total > 0.")
        self._job_progress.setRange(0, total)
        self._job_progress.setValue(completed)
        self._job_progress.setToolTip(message)
        if message:
            self.set_status(message)

    def clear_job_progress(self) -> None:
        self._job_progress.setRange(0, 100)
        self._job_progress.setValue(0)
        self._job_progress.setToolTip("")

    def set_status(self, message: str) -> None:
        self._status_label.setText(message)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if not self.project_manager.shutdown():
            self.set_status("Close cancelled: pending project changes could not be saved.")
            event.ignore()
            return
        self.chemistry_flow.shutdown()
        self.dataset_flow.shutdown()
        self.workspace.shutdown()
        self.validation_flow.shutdown()
        super().closeEvent(event)

    def _create_actions(self) -> dict[str, QAction]:
        definitions = (
            ("new", "&New Validation Project", "newProjectAction", "Ctrl+N", "new_project"),
            ("open", "&Open Existing Project", "openProjectAction", "Ctrl+O", "open_project"),
            ("tool", "Run Individual &Tool", "runToolAction", "Ctrl+T", "run_tool"),
            (
                "import",
                "&Import Existing Results",
                "importResultsAction",
                "Ctrl+I",
                "import_results",
            ),
            ("help", "&Help Contents", "helpContentsAction", "F1", "help"),
        )
        actions: dict[str, QAction] = {}
        for key, text, object_name, shortcut, destination in definitions:
            action = QAction(text, self)
            action.setObjectName(object_name)
            action.setShortcut(QKeySequence(shortcut))
            action.triggered.connect(
                lambda checked=False, value=destination: self._request_navigation(value)
            )
            actions[key] = action
        exit_action = QAction("E&xit", self)
        exit_action.setObjectName("exitAction")
        exit_action.setShortcut(QKeySequence("Ctrl+Q"))
        exit_action.triggered.connect(self.close)
        actions["exit"] = exit_action
        actions.update(self._create_lifecycle_actions())
        return actions

    def _create_lifecycle_actions(self) -> dict[str, QAction]:
        actions = {
            "save": _action("&Save Project", "saveProjectAction", "Ctrl+S", self),
            "portable": _action(
                "Save &Portable Copy/Bundle",
                "savePortableCopyAction",
                "Ctrl+Shift+S",
                self,
            ),
            "duplicate": _action("&Duplicate analysis", "duplicateAnalysisAction", "Ctrl+D", self),
            "resume": _action(
                "&Resume interrupted job", "resumeInterruptedJobAction", "Ctrl+R", self
            ),
        }
        actions["save"].triggered.connect(lambda checked=False: self.project_manager.save_project())
        actions["portable"].triggered.connect(
            self.project_manager.portable_copy_destination_requested.emit
        )
        actions["duplicate"].triggered.connect(
            lambda checked=False: self.project_manager.duplicate_analysis()
        )
        actions["resume"].triggered.connect(
            lambda checked=False: self.project_manager.resume_interrupted_job()
        )
        for kind, text, name in (
            ("pdf", "Export &PDF Report", "exportPdfReportAction"),
            ("html", "Export Self-contained &HTML", "exportHtmlReportAction"),
            ("workbook", "Export Validation &Workbook", "exportWorkbookAction"),
            ("methods", "Export &Methods Text", "exportMethodsTextAction"),
            ("package", "Exportar análise completa (ZIP)", "exportValidationPackageAction"),
        ):
            action = _action(text, name, "", self)
            action.triggered.connect(
                lambda checked=False, value=kind: self.report_exporter.request_destination(value)
            )
            actions[f"report_{kind}"] = action
        return actions

    def _build_menus(self) -> None:
        project_menu = self.menuBar().addMenu("&Project")
        project_menu.setObjectName("projectMenu")
        _add_actions(
            project_menu,
            self._actions["new"],
            self._actions["open"],
            self._actions["import"],
        )
        project_menu.addSeparator()
        _add_actions(
            project_menu,
            self._actions["save"],
            self._actions["portable"],
            self._actions["duplicate"],
            self._actions["resume"],
        )
        project_menu.addSeparator()
        project_menu.addAction(self._actions["exit"])

        tools_menu = self.menuBar().addMenu("&Tools")
        tools_menu.setObjectName("toolsMenu")
        tools_menu.addAction(self._actions["tool"])
        planner = _action("Workflow &planner", "workflowPlannerAction", "", self)
        planner.triggered.connect(self._open_workflow_planner)
        tools_menu.addAction(planner)

        report_menu = self.menuBar().addMenu("&Report")
        report_menu.setObjectName("reportMenu")
        _add_actions(
            report_menu,
            self._actions["report_pdf"],
            self._actions["report_html"],
            self._actions["report_workbook"],
            self._actions["report_methods"],
            self._actions["report_package"],
        )

        help_menu = self.menuBar().addMenu("&Help")
        help_menu.setObjectName("helpMenu")
        help_menu.addAction(self._actions["help"])
        from .licenses import install_compliance_actions

        install_compliance_actions(help_menu, self)

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Navigation", self)
        toolbar.setObjectName("navigationToolBar")
        toolbar.setMovable(False)
        for name in ("save", "portable", "help"):
            toolbar.addAction(self._actions[name])
        self.addToolBar(toolbar)

    def _build_lifecycle_docks(self) -> None:
        project_dock = QDockWidget("Project", self)
        project_dock.setObjectName("projectManagerDock")
        project_dock.setWidget(self.project_manager)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, project_dock)
        report_dock = QDockWidget("Reports", self)
        report_dock.setObjectName("reportExportDock")
        report_dock.setWidget(self.report_exporter)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, report_dock)
        self.tabifyDockWidget(project_dock, report_dock)
        project_dock.hide()
        report_dock.hide()
        view_menu = self.menuBar().addMenu("&View")
        view_menu.addAction(project_dock.toggleViewAction())
        view_menu.addAction(report_dock.toggleViewAction())

    def _build_status_area(self) -> None:
        status_bar = QStatusBar(self)
        status_bar.setObjectName("statusArea")
        self.setStatusBar(status_bar)
        self._status_label = QLabel("Ready", status_bar)
        self._status_label.setObjectName("statusMessage")
        status_bar.addWidget(self._status_label, 1)
        self._job_progress = QProgressBar(status_bar)
        self._job_progress.setObjectName("jobProgressBar")
        self._job_progress.setAccessibleName("Job progress")
        self._job_progress.setRange(0, 100)
        self._job_progress.setValue(0)
        status_bar.addPermanentWidget(self._job_progress)

    def _connect_workspace(self) -> None:
        self.workspace.navigation_requested.connect(self.navigation_requested.emit)
        self.workspace.navigation_requested.connect(self._project_navigation_requested)
        self.workspace.tool_launch_requested.connect(self.tool_launch_requested.emit)
        self.workspace.tool_launch_requested.connect(self._open_tool)
        self.workspace.status_changed.connect(self.set_status)
        self.workspace.application_error.connect(self.set_status)
        self.project_manager.operation_failed.connect(self.set_status)
        self.report_exporter.operation_failed.connect(self.set_status)
        self.project_manager.project_changed.connect(self.validation_flow.project_changed)
        self.project_manager.run_selection_changed.connect(self.validation_flow.select_run)
        self.project_manager.create_destination_requested.connect(self._create_from_dialog)
        self.project_manager.open_destination_requested.connect(self._open_from_dialog)
        self.project_manager.portable_copy_destination_requested.connect(self._portable_from_dialog)
        self.report_exporter.export_destination_requested.connect(self._report_from_dialog)

    def _project_navigation_requested(self, intent: object) -> None:
        destination = getattr(intent, "destination", None)
        if destination == "new_project":
            self.project_manager.create_destination_requested.emit()
        elif destination == "open_project":
            self.project_manager.open_destination_requested.emit()
        elif destination == "import_results":
            self._open_result_import()
        elif destination == "help":
            from .support_dialogs import open_help

            open_help(self)

    def _open_workflow_planner(self) -> None:
        from .support_dialogs import open_workflow_builder

        open_workflow_builder(self)

    def _open_tool(self, intent: object) -> None:
        tool_id = getattr(intent, "tool_id", "")
        if tool_id == "report_generator":
            dock = self.findChild(QDockWidget, "reportExportDock")
            if dock is not None:
                dock.show()
                dock.raise_()
            return
        try:
            self.workspace.open_tool_page(tool_id)
            if tool_id == "result_import":
                self._attach_result_import()
            elif tool_id in ("molecular_conversion", "conformers"):
                self.chemistry_flow.attach(tool_id, self.workspace.tool_widget(tool_id))
            elif tool_id in ("dataset", "active_selection", "decoy_audit"):
                self.dataset_flow.attach(self.workspace.tool_widget(tool_id), tool_id)
        except Exception as error:
            self.set_status(f"Could not open tool: {error}")

    def _connect_guide(self) -> None:
        guide = self.workspace.guide
        self.workspace.guided_requested.connect(self._begin_guided)
        self.workspace.demo_requested.connect(self._start_demo)
        guide.import_requested.connect(self._open_result_import)
        guide.configure_requested.connect(self._configure_validation)
        guide.validate_requested.connect(self.validation_flow.run)
        guide.plot_requested.connect(lambda: self.workspace.open_tool_page("plot_editor"))
        guide.export_requested.connect(self._show_reports)
        self.project_manager.project_changed.connect(lambda _session: self._sync_guide())
        self.validation_flow.readiness_changed.connect(lambda _ready: self._sync_guide())

    def _begin_guided(self) -> None:
        if self.project_manager.session is None:
            self._create_from_dialog()
        if self.project_manager.session is not None:
            if self.validation_flow._ready_binding is not None:
                self.workspace.open_tool_page("validation")
            else:
                self._open_result_import()
        self._sync_guide()

    def _start_demo(self) -> None:
        request = self._dialog_provider.create_project()
        if request is None:
            return
        root, name, description = request
        session = self.project_manager.create_project(root, name=name, description=description)
        if session is None:
            return
        self.workspace.begin_guided()
        page = self.workspace.tool_widget("result_import")
        source = files("pharmvalidate").joinpath("resources/demo_results.csv")
        if page.import_crossminer(Path(str(source)), "Fit"):
            self.workspace.guide.status.setText(
                "Exemplo sintético: 2 ativos e 2 decoys. Confira dados e clique Validar. "
                "Não representa evidência experimental."
            )

    def _open_result_import(self) -> None:
        self.workspace.open_tool_page("result_import")
        self._attach_result_import()

    def _attach_result_import(self) -> None:
        page = self.workspace.tool_widget("result_import")
        self.validation_flow.attach(page)
        if not page.property("guideAttached"):
            page.import_completed.connect(lambda _outcome: self._sync_guide())
            page.setProperty("guideAttached", True)

    def _sync_guide(self) -> None:
        flow = self.validation_flow
        session = self.project_manager.session
        button = flow._button
        self.workspace.guide.update_state(
            project=session is not None,
            can_validate=button is not None and button.isEnabled(),
            ready=flow._ready_binding is not None and not flow._busy and not flow._restoring,
            has_roc=(
                "plot_editor" in self.workspace._tool_pages
                and self.workspace.tool_widget("plot_editor").has_source
            ),
        )
        self.setWindowTitle(
            "PharmValidate"
            if session is None
            else f"PharmValidate — {session.manifest.metadata.name}"
        )

    def _configure_validation(self) -> None:
        from .guided_workflow import configure_validation

        policy = configure_validation(self, self.validation_flow.scoring_policy)
        if policy is not None:
            self.validation_flow.scoring_policy = policy
            self.set_status("Configuração salva para a próxima validação.")

    def _show_reports(self) -> None:
        dock = self.findChild(QDockWidget, "reportExportDock")
        if dock is not None:
            dock.show()
            dock.raise_()

    def _create_from_dialog(self) -> None:
        request = self._dialog_provider.create_project()
        if request is None:
            return
        root, name, description = request
        self.project_manager.create_project(root, name=name, description=description)

    def _open_from_dialog(self) -> None:
        root = self._dialog_provider.open_project()
        if root is not None:
            session = self.project_manager.open_project(root)
            if session is not None:
                self.validation_flow.restore(session)

    def _portable_from_dialog(self) -> None:
        destination = self._dialog_provider.portable_copy()
        session = self.project_manager.session
        if destination is None or session is None:
            return
        artifact_ids = tuple(item.artifact_id for item in session.manifest.artifacts)
        self.project_manager.save_portable_copy(destination, input_artifact_ids=artifact_ids)

    def _report_from_dialog(self, kind: str) -> None:
        destination = self._dialog_provider.report_destination(kind)
        if destination is not None:
            if kind == "package":
                self.export_validation_package(destination)
            else:
                self.report_exporter.export_report(kind, destination)

    def export_validation_package(self, destination: Path) -> Path | None:
        from pharmvalidate.application.validation_package import export_validation_package

        try:
            session = self.project_manager.session
            context = self.project_manager.active_context()
            if session is None or context is None:
                raise ValueError("Selecione uma validação concluída para exportar.")
            binding = self.validation_flow.report_evidence(session, context[1])
            if binding is None:
                raise ValueError("Aguarde a conclusão da validação selecionada.")
            editor = (
                self.workspace.tool_widget("plot_editor")
                if "plot_editor" in self.workspace._tool_pages
                else None
            )
            document = (
                None if editor is None or not editor.has_source else editor.current_document()
            )
            result = export_validation_package(binding, destination, document)
        except Exception as error:
            self.set_status(f"Não foi possível exportar: {str(error)[:240]}")
            return None
        self.set_status(f"Análise exportada: {result}")
        return result

    def _request_navigation(self, destination: str) -> None:
        self.workspace.request_navigation(_as_destination(destination))


def _as_destination(value: str) -> NavigationDestination:
    allowed: tuple[NavigationDestination, ...] = (
        "new_project",
        "open_project",
        "run_tool",
        "import_results",
        "help",
    )
    if value not in allowed:
        raise ValueError(f"Unknown navigation destination: {value!r}.")
    return cast(NavigationDestination, value)


def _add_actions(menu: QMenu, *actions: QAction) -> None:
    for action in actions:
        menu.addAction(action)


def _action(
    text: str,
    object_name: str,
    shortcut: str,
    parent: QMainWindow,
) -> QAction:
    action = QAction(text, parent)
    action.setObjectName(object_name)
    if shortcut:
        action.setShortcut(QKeySequence(shortcut))
    return action


class _QtLifecycleDialogs:
    def __init__(self, parent: QMainWindow) -> None:
        self._parent = parent

    def create_project(self) -> tuple[Path, str, str | None] | None:
        if _headless_platform():
            return None
        selected = QFileDialog.getExistingDirectory(
            self._parent, "Choose a new PharmValidate project directory"
        )
        if not selected:
            return None
        name, accepted = QInputDialog.getText(self._parent, "Project name", "Name")
        if not accepted or not name.strip():
            return None
        return Path(selected), name, None

    def open_project(self) -> Path | None:
        if _headless_platform():
            return None
        selected = QFileDialog.getExistingDirectory(self._parent, "Open a PharmValidate project")
        return Path(selected) if selected else None

    def portable_copy(self) -> Path | None:
        if _headless_platform():
            return None
        selected, _filter = QFileDialog.getSaveFileName(
            self._parent,
            "Save Portable Copy/Bundle",
            filter="PharmValidate bundles (*.zip)",
        )
        return Path(selected) if selected else None

    def report_destination(self, kind: str) -> Path | None:
        if _headless_platform():
            return None
        filters = {
            "pdf": "PDF reports (*.pdf)",
            "html": "HTML reports (*.html)",
            "workbook": "Excel workbooks (*.xlsx)",
            "methods": "Methods text (*.md *.txt)",
            "package": "Validation package (*.zip)",
        }
        selected, _filter = QFileDialog.getSaveFileName(
            self._parent, "Export report", filter=filters[kind]
        )
        return Path(selected) if selected else None


def _headless_platform() -> bool:
    return QGuiApplication.platformName().casefold() == "offscreen"


__all__ = ["LifecycleDialogProvider", "MainWindow"]
