"""Lazy construction and ownership of desktop tool pages."""

from importlib import import_module

from PySide6.QtWidgets import QScrollArea, QWidget

_TOOLS = {
    "molecular_conversion": ("modules.molecular_conversion", "MolecularConversionModule"),
    "conformers": ("modules.conformers", "ConformerGenerationModule"),
    "dataset": ("modules.datasets", "DatasetValidationModule"),
    "active_selection": ("modules.datasets", "DatasetValidationModule"),
    "decoy_audit": ("modules.decoys", "DecoyAuditModule"),
    "result_import": ("modules.pharmacophore_results", "PharmacophoreResultsModule"),
    "validation": ("modules.validation", "ValidationWorkspaceModule"),
    "plot_editor": ("plot_editor", "PlotEditor"),
    "scaffold_audit": ("scaffold_audit", "ScaffoldAuditModule"),
}


def create_tool_page(tool_id: str, parent: QWidget) -> QScrollArea:
    module_name, class_name = _TOOLS[tool_id]
    module = import_module(f"pharmvalidate.gui.{module_name}")
    widget = getattr(module, class_name)()
    page = QScrollArea(parent)
    page.setObjectName(f"toolPage_{tool_id}")
    page.setWidgetResizable(True)
    page.setWidget(widget)
    return page
