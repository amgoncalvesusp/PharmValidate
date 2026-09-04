from __future__ import annotations

from typing import cast

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QKeySequence
from PySide6.QtWidgets import QLabel, QMainWindow, QMenu, QProgressBar, QStatusBar, QToolBar

from .workspace import NavigationDestination, WorkflowModulePlanningService, Workspace


class MainWindow(QMainWindow):
    navigation_requested = Signal(object)
    tool_launch_requested = Signal(object)

    def __init__(self, *, service: WorkflowModulePlanningService) -> None:
        super().__init__()
        self.setObjectName("mainWindow")
        self.setWindowTitle("PharmValidate")
        self.resize(960, 640)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        self.workspace = Workspace(service=service, parent=self)
        self.setCentralWidget(self.workspace)
        self._actions = self._create_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_status_area()
        self._connect_workspace()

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
        self.workspace.shutdown()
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
        project_menu.addAction(self._actions["exit"])

        tools_menu = self.menuBar().addMenu("&Tools")
        tools_menu.setObjectName("toolsMenu")
        tools_menu.addAction(self._actions["tool"])

        help_menu = self.menuBar().addMenu("&Help")
        help_menu.setObjectName("helpMenu")
        help_menu.addAction(self._actions["help"])

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("Navigation", self)
        toolbar.setObjectName("navigationToolBar")
        toolbar.setMovable(False)
        for name in ("new", "open", "tool", "import"):
            toolbar.addAction(self._actions[name])
        self.addToolBar(toolbar)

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
        self.workspace.tool_launch_requested.connect(self.tool_launch_requested.emit)
        self.workspace.status_changed.connect(self.set_status)
        self.workspace.application_error.connect(self.set_status)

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


__all__ = ["MainWindow"]
