from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Literal, Protocol

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

NavigationDestination = Literal[
    "new_project",
    "open_project",
    "run_tool",
    "import_results",
    "help",
]
ToolId = Literal[
    "molecular_conversion",
    "conformers",
    "dataset",
    "active_selection",
    "decoy_audit",
    "result_import",
    "validation",
    "plot_editor",
    "report_generator",
    "scaffold_audit",
]
ToolModuleId = Literal[
    "chemistry.convert",
    "chemistry.conformers",
    "datasets.import",
    "datasets.audit",
    "pharmacophore.import",
    "validation.roc",
    "reporting.figures",
    "reporting.report",
]


class WorkflowModulePlanningService(Protocol):
    def plan_module(self, module_id: ToolModuleId) -> None: ...


@dataclass(frozen=True, slots=True)
class NavigationIntent:
    destination: NavigationDestination
    label: str


@dataclass(frozen=True, slots=True)
class ToolLaunchIntent:
    tool_id: ToolId
    label: str
    module_id: ToolModuleId | None


@dataclass(frozen=True, slots=True)
class _NavigationSpec:
    destination: NavigationDestination
    label: str
    object_name: str


@dataclass(frozen=True, slots=True)
class _ToolSpec:
    tool_id: ToolId
    label: str
    object_name: str
    module_id: ToolModuleId | None


_NAVIGATION_SPECS = (
    _NavigationSpec("new_project", "New Validation Project", "newProjectButton"),
    _NavigationSpec("open_project", "Open Existing Project", "openProjectButton"),
    _NavigationSpec("run_tool", "Run Individual Tool", "runToolButton"),
    _NavigationSpec("import_results", "Import Existing Results", "importResultsButton"),
)
_HELP_SPEC = _NavigationSpec("help", "Help Contents", "helpContentsAction")

_TOOL_SPECS = (
    _ToolSpec(
        "molecular_conversion",
        "Molecular Conversion",
        "molecularConversionButton",
        "chemistry.convert",
    ),
    _ToolSpec("conformers", "Conformer Generation", "conformersButton", "chemistry.conformers"),
    _ToolSpec("dataset", "Dataset", "datasetButton", "datasets.import"),
    _ToolSpec("active_selection", "Active Selection", "activeSelectionButton", None),
    _ToolSpec("decoy_audit", "Decoy Audit", "decoyAuditButton", "datasets.audit"),
    _ToolSpec("result_import", "Result Import", "resultImportButton", "pharmacophore.import"),
    _ToolSpec("validation", "Validation", "validationButton", "validation.roc"),
    _ToolSpec("plot_editor", "Plot Editor", "plotEditorButton", "reporting.figures"),
    _ToolSpec("report_generator", "Report Generator", "reportGeneratorButton", "reporting.report"),
    _ToolSpec("scaffold_audit", "Scaffold Audit", "scaffoldAuditButton", None),
)


class Workspace(QWidget):
    demo_requested = Signal()
    guided_requested = Signal()
    navigation_requested = Signal(object)
    tool_launch_requested = Signal(object)
    status_changed = Signal(str)
    application_error = Signal(str)

    def __init__(
        self,
        *,
        service: WorkflowModulePlanningService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("centralWorkspace")
        self._service = service
        self._is_shutdown = False
        self._tool_pages: dict[str, QWidget] = {}
        self._pages = QStackedWidget(self)
        self._pages.setObjectName("workspacePages")
        self._pages.addWidget(self._build_home_page())
        self._pages.addWidget(self._build_tool_launcher())
        from .about import about_widget
        from .guided_workflow import GuidedWorkflow

        self._about_page = about_widget(self._pages)
        self._pages.addWidget(self._about_page)
        self.tabs = QTabBar(self)
        self.tabs.setObjectName("workspaceNavigationTabs")
        for title in ("Início", "Análise guiada", "Ferramentas", "Sobre"):
            self.tabs.addTab(title)
        self.tabs.currentChanged.connect(self._navigate_tab)
        self.guide = GuidedWorkflow(self)
        self.guide.hide()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.addWidget(self.tabs)
        layout.addWidget(self.guide)
        layout.addWidget(self._pages)

    def _select_tab(self, index: int) -> None:
        with QSignalBlocker(self.tabs):
            self.tabs.setCurrentIndex(index)
        self.guide.setVisible(index == 1)

    def _navigate_tab(self, index: int) -> None:
        if index == 0:
            self.show_home()
        elif index == 1:
            self.begin_guided()
        elif index == 2:
            self.show_tool_launcher()
        else:
            self._select_tab(3)
            self._pages.setCurrentWidget(self._about_page)

    def begin_guided(self) -> None:
        self._select_tab(1)
        self.guided_requested.emit()

    @property
    def is_shutdown(self) -> bool:
        return self._is_shutdown

    def navigation_entries(self) -> tuple[str, ...]:
        return tuple(item.label for item in _NAVIGATION_SPECS)

    def tool_entries(self) -> tuple[str, ...]:
        return tuple(item.label for item in _TOOL_SPECS)

    def request_navigation(self, destination: NavigationDestination) -> None:
        spec = _navigation_spec(destination)
        self.navigation_requested.emit(NavigationIntent(destination, spec.label))
        if destination == "run_tool":
            self.show_tool_launcher()
        else:
            self.status_changed.emit(f"Selected: {spec.label}")

    def show_tool_launcher(self) -> None:
        self._select_tab(2)
        self._pages.setCurrentIndex(1)
        self.status_changed.emit("Choose an individual tool")

    def show_home(self) -> None:
        self._select_tab(0)
        self._pages.setCurrentIndex(0)
        self.status_changed.emit("Ready")

    def open_tool_page(self, tool_id: str) -> None:
        from .tool_pages import create_tool_page

        if tool_id not in self._tool_pages:
            page = create_tool_page(tool_id, self._pages)
            self._pages.addWidget(page)
            self._tool_pages[tool_id] = page
        self._pages.setCurrentWidget(self._tool_pages[tool_id])

    def tool_widget(self, tool_id: str):
        return getattr(self._tool_pages[tool_id], "widget")()

    def discard_tool_page(self, tool_id: str) -> None:
        page = self._tool_pages.pop(tool_id, None)
        if page is not None:
            widget = getattr(page, "widget")()
            widget.close()
            self._pages.removeWidget(page)
            page.deleteLater()

    def launch_tool(self, tool_id: str) -> None:
        spec = _tool_spec(tool_id)
        intent = ToolLaunchIntent(spec.tool_id, spec.label, spec.module_id)
        self.tool_launch_requested.emit(intent)
        if spec.module_id is not None:
            self._plan_tool(spec, spec.module_id)
        else:
            self.status_changed.emit(f"Selected: {spec.label}")

    def shutdown(self) -> None:
        if self._is_shutdown:
            return
        self._is_shutdown = True
        for page in self._tool_pages.values():
            widget = getattr(page, "widget", lambda: None)()
            if widget is not None:
                widget.close()
        self._service = _ClosedService()

    def _plan_tool(self, spec: _ToolSpec, module_id: ToolModuleId) -> None:
        try:
            self._service.plan_module(module_id)
        except Exception as error:
            message = f"Could not prepare {spec.label}: {error}"
            self.application_error.emit(message)
            self.status_changed.emit(message)
        else:
            self.status_changed.emit(f"Ready to open: {spec.label}")

    def _build_home_page(self) -> QWidget:
        page = QWidget(self._pages)
        page.setObjectName("homePage")
        layout = QVBoxLayout(page)
        title = QLabel("PharmValidate", page)
        title.setObjectName("homeTitle")
        layout.addWidget(title)
        guidance = QLabel(
            "Valide resultados farmacofóricos, entenda limitações e exporte evidências.\n"
            "Primeira vez? Comece pela análise guiada; "
            "use ferramentas individuais quando precisar.",
            page,
        )
        guidance.setWordWrap(True)
        layout.addWidget(guidance)
        guided = QPushButton("Nova análise guiada", page)
        guided.setObjectName("guidedStartButton")
        guided.clicked.connect(self.begin_guided)
        layout.addWidget(guided)
        demo = QPushButton("Explorar exemplo sintético", page)
        demo.setObjectName("guidedDemoButton")
        demo.clicked.connect(self.demo_requested.emit)
        layout.addWidget(demo)
        for spec in _NAVIGATION_SPECS:
            if spec.destination not in ("open_project", "run_tool"):
                continue
            button = QPushButton(spec.label, page)
            button.setObjectName(spec.object_name)
            button.clicked.connect(partial(self.request_navigation, spec.destination))
            layout.addWidget(button)
        layout.addStretch(1)
        return page

    def _build_tool_launcher(self) -> QWidget:
        page = QWidget(self._pages)
        page.setObjectName("toolLauncherPage")
        layout = QGridLayout(page)
        title = QLabel("Run Individual Tool", page)
        title.setObjectName("toolLauncherTitle")
        layout.addWidget(title, 0, 0, 1, 3)
        for index, spec in enumerate(_TOOL_SPECS):
            button = QPushButton(spec.label, page)
            button.setObjectName(spec.object_name)
            button.clicked.connect(partial(self.launch_tool, spec.tool_id))
            layout.addWidget(button, 1 + index // 3, index % 3)
        back_button = QPushButton("Back", page)
        back_button.setObjectName("toolLauncherBackButton")
        back_button.clicked.connect(self.show_home)
        layout.addWidget(back_button, 1 + (len(_TOOL_SPECS) + 2) // 3, 0, 1, 3)
        return page


class _ClosedService:
    def plan_module(self, module_id: ToolModuleId) -> None:
        del module_id
        raise RuntimeError("The desktop workspace is closed.")


def _navigation_spec(destination: NavigationDestination) -> _NavigationSpec:
    for spec in (*_NAVIGATION_SPECS, _HELP_SPEC):
        if spec.destination == destination:
            return spec
    raise ValueError(f"Unknown navigation destination: {destination!r}.")


def _tool_spec(tool_id: str) -> _ToolSpec:
    for spec in _TOOL_SPECS:
        if spec.tool_id == tool_id:
            return spec
    raise ValueError(f"Unknown individual tool: {tool_id!r}.")


__all__ = [
    "NavigationDestination",
    "NavigationIntent",
    "ToolId",
    "ToolLaunchIntent",
    "ToolModuleId",
    "WorkflowModulePlanningService",
    "Workspace",
]
