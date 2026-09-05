"""Reusable modeless hosts for existing help and workflow planning widgets."""

from __future__ import annotations

import logging
from importlib import import_module
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)

_HELP_LABELS = {
    "chemistry.convert": "Molecular conversion",
    "chemistry.conformers": "Conformer generation",
    "datasets.import": "Spreadsheet import",
    "datasets.active_selection": "Active selection",
    "datasets.audit": "Dataset and decoy audit",
    "pharmacophore.import": "Pharmacophore result import",
    "validation.roc": "Validation metrics",
    "reporting.figures": "Scientific figures",
    "reporting.report": "Reports",
}


class _HelpDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("helpContentsDialog")
        self.setWindowTitle("Help Contents — PharmValidate")
        self.resize(720, 650)
        self._help = import_module("pharmvalidate.gui.help_panels")
        layout = QVBoxLayout(self)
        self._selector = QComboBox(self)
        self._selector.setObjectName("helpModuleSelector")
        self._selector.setAccessibleName("Choose a module for help")
        for raw_module_id in self._help.MODULE_HELP:
            module_id = str(raw_module_id)
            self._selector.addItem(_HELP_LABELS.get(module_id, module_id), module_id)
        layout.addWidget(self._selector)
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        layout.addWidget(self._scroll, 1)
        self._status = QLabel(self)
        self._status.setObjectName("helpDownloadStatus")
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._status)
        _close_button(layout, self)
        self._selector.currentIndexChanged.connect(self._select_module)
        self._select_module()

    def _select_module(self, _index: int = 0) -> None:
        previous = self._scroll.takeWidget()
        if previous is not None:
            previous.setParent(None)
            previous.deleteLater()
        panel = self._help.HelpPanel(
            self._help.module_help(self._selector.currentData()), self._scroll
        )
        panel.template_download_requested.connect(self._download)
        self._scroll.setWidget(panel)
        self._status.clear()

    def _download(self, kind: Any) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Save input template",
            f"{kind.value}_template.xlsx",
            "Excel workbook (*.xlsx)",
        )
        if not filename:
            return
        try:
            templates = import_module("pharmvalidate.datasets.templates")
            destination = self._help.write_template_no_replace(
                kind, Path(filename), templates.generate_dataset_template
            )
        except Exception as error:
            logger.warning("Template download failed: %s", error, exc_info=True)
            detail = (
                " ".join(str(error).split())[:200]
                if isinstance(error, ValueError | OSError)
                else ""
            )
            self._status.setText(f"Template could not be saved. {detail}".strip())
            return
        self._status.setText(f"Template saved: {destination}")


class _WorkflowDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("workflowBuilderDialog")
        self.setWindowTitle("Workflow planner — PharmValidate")
        self.resize(1000, 700)
        layout = QVBoxLayout(self)
        notice = QLabel(
            "Plan the start, end and Run / Imported / Skip states. "
            "This planner checks data dependencies; it does not execute analyses. "
            "Use the individual tools to load inputs and run supported operations.",
            self,
        )
        notice.setObjectName("workflowPlanningNotice")
        notice.setWordWrap(True)
        layout.addWidget(notice)
        module = import_module("pharmvalidate.gui.workflow_builder")
        layout.addWidget(module.WorkflowBuilder(parent=self), 1)
        _close_button(layout, self)


def _close_button(layout: QVBoxLayout, dialog: QDialog) -> None:
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dialog)
    buttons.rejected.connect(dialog.close)
    layout.addWidget(buttons)


def _present(dialog: QDialog) -> QDialog:
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog


def open_help(parent: QWidget) -> QDialog:
    """Show one persistent Help dialog per application window."""
    existing = parent.findChild(_HelpDialog, "helpContentsDialog")
    return _present(existing if existing is not None else _HelpDialog(parent))


def open_workflow_builder(parent: QWidget) -> QDialog:
    """Show the existing canonical workflow planner without starting execution."""
    existing = parent.findChild(_WorkflowDialog, "workflowBuilderDialog")
    return _present(existing if existing is not None else _WorkflowDialog(parent))
