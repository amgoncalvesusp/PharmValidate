"""Desktop presentation package for PharmValidate.

Importing :mod:`pharmvalidate` does not import this optional PySide6 package.
"""

from .app import create_main_window, ensure_application, run
from .main_window import MainWindow
from .workflow_builder import WorkflowBuilder, WorkflowPlanBuilder
from .workspace import (
    NavigationIntent,
    ToolId,
    ToolLaunchIntent,
    ToolModuleId,
    WorkflowModulePlanningService,
    Workspace,
)

__all__ = [
    "MainWindow",
    "NavigationIntent",
    "ToolId",
    "ToolLaunchIntent",
    "ToolModuleId",
    "WorkflowModulePlanningService",
    "WorkflowBuilder",
    "WorkflowPlanBuilder",
    "Workspace",
    "create_main_window",
    "ensure_application",
    "run",
]
