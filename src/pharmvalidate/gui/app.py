from __future__ import annotations

import sys
from collections.abc import Sequence

from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from .main_window import MainWindow
from .workspace import ToolModuleId, WorkflowModulePlanningService


class _LazyWorkflowModulePlanningService:
    def plan_module(self, module_id: ToolModuleId) -> None:
        from pharmvalidate.application import WorkflowModuleCommand, WorkflowService

        WorkflowService().plan_module(WorkflowModuleCommand(module_id=module_id))


def ensure_application(arguments: Sequence[str] | None = None) -> QApplication:
    """Return the process QApplication, creating it exactly once when needed."""
    current = QCoreApplication.instance()
    if current is None:
        return QApplication(list(sys.argv if arguments is None else arguments))
    if not isinstance(current, QApplication):
        raise RuntimeError("A non-GUI QCoreApplication already owns the process.")
    return current


def create_main_window(
    *,
    service: WorkflowModulePlanningService | None = None,
) -> MainWindow:
    """Create a desktop shell backed only by an application-layer service."""
    ensure_application()
    application_service = _LazyWorkflowModulePlanningService() if service is None else service
    return MainWindow(service=application_service)


def run(
    arguments: Sequence[str] | None = None,
    *,
    service: WorkflowModulePlanningService | None = None,
) -> int:
    """Start the PharmValidate desktop event loop."""
    application = ensure_application(arguments)
    window = create_main_window(service=service)
    window.show()
    return application.exec()


__all__ = ["create_main_window", "ensure_application", "run"]
