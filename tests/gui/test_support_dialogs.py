from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog, QLabel, QPushButton, QWidget

from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.support_dialogs import open_help, open_workflow_builder


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


def test_help_dialog_reuses_instance_and_downloads_selected_real_template(
    qapp, tmp_path, monkeypatch
):
    from openpyxl import load_workbook

    parent = QWidget()
    dialog = open_help(parent)
    assert open_help(parent) is dialog and not dialog.isModal()
    selector = dialog.findChild(QComboBox, "helpModuleSelector")
    assert selector is not None
    selector.setCurrentIndex(selector.findData("validation.roc"))
    download = dialog.findChild(QPushButton, "moduleHelpDownloadTemplateButton")
    assert download is not None and download.isEnabled()
    destination = tmp_path / "roc-template.xlsx"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(destination), ""))
    download.click()
    workbook = load_workbook(destination)
    assert "ROC_Input" in workbook.sheetnames
    workbook.close()
    assert destination.is_file()
    dialog.close()
    assert open_help(parent) is dialog
    parent.close()
    parent.deleteLater()
    qapp.processEvents()


def test_help_failed_download_reports_error_without_overwriting(qapp, tmp_path, monkeypatch):
    parent = QWidget()
    dialog = open_help(parent)
    selector = dialog.findChild(QComboBox, "helpModuleSelector")
    assert selector is not None
    selector.setCurrentIndex(selector.findData("datasets.import"))
    destination = tmp_path / "existing.xlsx"
    destination.write_bytes(b"original user data")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(destination), ""))
    download = dialog.findChild(QPushButton, "moduleHelpDownloadTemplateButton")
    assert download is not None
    download.click()
    assert destination.read_bytes() == b"original user data"
    status = dialog.findChild(QLabel, "helpDownloadStatus")
    assert status is not None and "already exists" in status.text()
    parent.close()
    parent.deleteLater()
    qapp.processEvents()


def test_workflow_dialog_uses_existing_real_planner_without_execution(qapp):
    from pharmvalidate.gui.workflow_builder import WorkflowBuilder

    parent = QWidget()
    dialog = open_workflow_builder(parent)
    assert open_workflow_builder(parent) is dialog and not dialog.isModal()
    builder = dialog.findChild(WorkflowBuilder)
    assert builder is not None
    assert builder.set_contracts("pharmacophore_results_table", "report_artifact")
    assert builder.set_node_state("pharmacophore_results_import", "imported")
    state = builder.findChild(QComboBox, "workflowNodeState__pharmacophore_results_import")
    assert state is not None and state.currentData() == "imported"
    notice = dialog.findChild(QLabel, "workflowPlanningNotice")
    assert notice is not None and "does not execute" in notice.text()
    dialog.close()
    assert open_workflow_builder(parent) is dialog
    parent.close()
    parent.deleteLater()
    qapp.processEvents()


def test_support_module_import_preserves_lazy_gui_startup():
    code = """
import sys
from PySide6 import QtWidgets
import pharmvalidate.gui
before = set(sys.modules)
from pharmvalidate.gui.support_dialogs import open_help, open_workflow_builder
added = set(sys.modules) - before
assert 'pharmvalidate.application.project_lifecycle' not in added
assert 'pharmvalidate.gui.workflow_builder' not in added
assert 'pharmvalidate.reports.pdf' not in added
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
