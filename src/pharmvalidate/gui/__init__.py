"""Desktop presentation package for PharmValidate.

Importing :mod:`pharmvalidate` does not import this optional PySide6 package.
"""

from .app import create_main_window, ensure_application, run
from .help_panels import HelpPanel, ModuleHelpContent, module_help
from .main_window import MainWindow
from .modules import ConformerGenerationModule, MolecularConversionModule
from .spreadsheet_mapper import PreviewLimits, SpreadsheetMapper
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
    "ConformerGenerationModule",
    "HelpPanel",
    "ModuleHelpContent",
    "MolecularConversionModule",
    "NavigationIntent",
    "ToolId",
    "ToolLaunchIntent",
    "ToolModuleId",
    "WorkflowModulePlanningService",
    "WorkflowBuilder",
    "WorkflowPlanBuilder",
    "Workspace",
    "PreviewLimits",
    "SpreadsheetMapper",
    "create_main_window",
    "ensure_application",
    "module_help",
    "run",
]
