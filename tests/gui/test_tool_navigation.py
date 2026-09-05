import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QWidget

from pharmvalidate.gui.app import create_main_window


@pytest.mark.parametrize(
    "action_name,dialog_name",
    [
        ("helpContentsAction", "helpContentsDialog"),
        ("workflowPlannerAction", "workflowBuilderDialog"),
    ],
)
def test_support_actions_open_real_dialogs(action_name, dialog_name):
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QDialog

    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        action = window.findChild(QAction, action_name)
        assert action is not None
        action.trigger()
        app.processEvents()
        dialog = window.findChild(QDialog, dialog_name)
        assert dialog is not None and dialog.isVisible()
    finally:
        window.close()


@pytest.mark.parametrize(
    "tool_id,object_name",
    [
        ("molecular_conversion", "molecularConversionModule"),
        ("conformers", "conformerGenerationModule"),
        ("dataset", "datasetValidationModule"),
        ("result_import", "pharmacophoreResultsModule"),
        ("validation", "validationWorkspaceModule"),
        ("plot_editor", "plotEditor"),
    ],
)
def test_launcher_opens_and_reuses_real_module(tool_id, object_name):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        window.workspace.launch_tool(tool_id)
        app.processEvents()
        module = window.findChild(QWidget, object_name)
        assert module is not None
        window.workspace.launch_tool(tool_id)
        assert window.findChild(QWidget, object_name) is module
    finally:
        window.close()
