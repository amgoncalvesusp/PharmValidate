from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QLabel, QMenu, QProgressBar

from pharmvalidate.gui.app import create_main_window, ensure_application
from pharmvalidate.gui.main_window import MainWindow
from pharmvalidate.gui.workspace import NavigationIntent, ToolLaunchIntent, ToolModuleId

NAVIGATION_ENTRIES = (
    "New Validation Project",
    "Open Existing Project",
    "Run Individual Tool",
    "Import Existing Results",
)
TOOL_ENTRIES = (
    "Molecular Conversion",
    "Conformer Generation",
    "Dataset",
    "Active Selection",
    "Decoy Audit",
    "Result Import",
    "Validation",
    "Plot Editor",
    "Report Generator",
    "Scaffold Audit",
)


class RecordingWorkflowService:
    def __init__(self) -> None:
        self.module_ids: list[ToolModuleId] = []

    def plan_module(self, module_id: ToolModuleId) -> None:
        self.module_ids.append(module_id)


def _action(window: MainWindow, object_name: str) -> QAction:
    action = window.findChild(QAction, object_name)
    assert action is not None
    return action


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    application = ensure_application([])
    assert ensure_application(["ignored"]) is application
    return application


@pytest.fixture
def service() -> RecordingWorkflowService:
    return RecordingWorkflowService()


@pytest.fixture
def window(
    qapp: QApplication,
    service: RecordingWorkflowService,
) -> Iterator[MainWindow]:
    main_window = create_main_window(service=service)
    main_window.show()
    qapp.processEvents()
    yield main_window
    main_window.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def test_smoke_exposes_exact_navigation_entries(window: MainWindow) -> None:
    assert window.workspace.navigation_entries() == NAVIGATION_ENTRIES
    assert window.centralWidget() is window.workspace
    assert window.objectName() == "mainWindow"


def test_shell_has_keyboard_actions_help_status_and_progress(window: MainWindow) -> None:
    action_names = {
        action.objectName() for action in window.findChildren(QAction) if action.objectName()
    }
    assert {
        "newProjectAction",
        "openProjectAction",
        "runToolAction",
        "importResultsAction",
        "helpContentsAction",
    } <= action_names

    help_menu = window.findChild(QMenu, "helpMenu")
    progress = window.findChild(QProgressBar, "jobProgressBar")
    assert help_menu is not None and help_menu.title() == "&Help"
    assert progress is not None and progress.maximum() == 100
    assert _action(window, "newProjectAction").shortcut().toString() == "Ctrl+N"

    window.set_job_progress(completed=3, total=8, message="Preparing molecules")
    assert progress.maximum() == 8
    assert progress.value() == 3
    assert progress.toolTip() == "Preparing molecules"

    window.clear_job_progress()
    assert progress.maximum() == 100
    assert progress.value() == 0


def test_actions_emit_typed_navigation_intents(window: MainWindow) -> None:
    intents: list[NavigationIntent] = []
    window.navigation_requested.connect(intents.append)

    _action(window, "newProjectAction").trigger()
    _action(window, "openProjectAction").trigger()
    _action(window, "importResultsAction").trigger()
    _action(window, "helpContentsAction").trigger()

    assert [intent.destination for intent in intents] == [
        "new_project",
        "open_project",
        "import_results",
        "help",
    ]
    assert all(isinstance(intent, NavigationIntent) for intent in intents)


def test_individual_tool_launcher_emits_commands_through_service(
    window: MainWindow,
    service: RecordingWorkflowService,
) -> None:
    intents: list[ToolLaunchIntent] = []
    window.tool_launch_requested.connect(intents.append)

    window.workspace.show_tool_launcher()
    assert window.workspace.tool_entries() == TOOL_ENTRIES

    window.workspace.launch_tool("molecular_conversion")
    assert intents[-1].tool_id == "molecular_conversion"
    assert intents[-1].module_id == "chemistry.convert"
    assert service.module_ids == ["chemistry.convert"]

    window.workspace.launch_tool("active_selection")
    assert intents[-1].tool_id == "active_selection"
    assert intents[-1].module_id is None
    assert service.module_ids == ["chemistry.convert"]


def test_run_tool_navigation_preserves_launcher_guidance(window: MainWindow) -> None:
    _action(window, "runToolAction").trigger()

    status = window.findChild(QLabel, "statusMessage")
    assert status is not None
    assert status.text() == "Choose an individual tool"


def test_default_application_service_adapter_plans_existing_module(
    qapp: QApplication,
) -> None:
    main_window = create_main_window()
    errors: list[str] = []
    main_window.workspace.application_error.connect(errors.append)

    main_window.workspace.launch_tool("report_generator")

    status = main_window.findChild(QLabel, "statusMessage")
    assert status is not None
    assert status.text() == "Ready to open: Report Generator"
    assert errors == []
    main_window.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def test_gui_sources_import_only_application_boundary() -> None:
    gui_root = Path(__file__).parents[2] / "src" / "pharmvalidate" / "gui"
    forbidden = {
        "pharmvalidate.chemistry",
        "pharmvalidate.datasets",
        "pharmvalidate.projects",
        "pharmvalidate.validation",
    }

    imported: set[str] = set()
    for source_path in gui_root.glob("*.py"):
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        imported.update(
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module is not None
        )

    assert not forbidden.intersection(imported)


def test_gui_module_loading_defers_application_imports() -> None:
    gui_root = Path(__file__).parents[2] / "src" / "pharmvalidate" / "gui"

    for source_path in gui_root.glob("*.py"):
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        top_level_application_imports = [
            node
            for node in tree.body
            if isinstance(node, ast.ImportFrom)
            and node.module is not None
            and node.module.startswith("pharmvalidate.application")
        ]
        assert not top_level_application_imports, source_path


def test_close_requests_workspace_shutdown(qapp: QApplication) -> None:
    main_window = create_main_window(service=RecordingWorkflowService())
    main_window.show()
    qapp.processEvents()
    workspace = main_window.workspace

    assert main_window.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    main_window.close()
    assert workspace.is_shutdown
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
