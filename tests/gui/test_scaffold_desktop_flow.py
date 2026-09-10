import json
import os
from time import monotonic, sleep
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLabel, QPushButton, QTableWidget

from pharmvalidate.gui.scaffold_audit import ScaffoldAuditModule


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dataset(tmp_path):
    from pharmvalidate.datasets.importers import preview_dataset
    from pharmvalidate.domain.datasets import ColumnMapping

    path = tmp_path / "scaffolds.csv"
    path.write_text(
        "id,class,smiles\na,active,c1ccccc1O\nd,decoy,c1ccccc1\nx,active,CCO\n", encoding="utf-8"
    )
    return preview_dataset(path), ColumnMapping(
        molecule_id="id",
        experimental_class="class",
        structure="smiles",
        class_mapping_confirmed=True,
    )


def wait_for_result(app, widget):
    deadline = monotonic() + 10
    while widget.busy and monotonic() < deadline:
        app.processEvents()
        sleep(0.005)
    assert not widget.busy


def child(widget, kind, name) -> Any:
    result = widget.findChild(kind, name)
    assert result is not None
    return result


def dispose(widget, app):
    widget.close()
    widget.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_scaffold_gui_executes_real_audit_exports_and_clears_stale_results(app, dataset, tmp_path):
    widget = ScaffoldAuditModule()
    try:
        run = child(widget, QPushButton, "scaffoldRunButton")
        export = child(widget, QPushButton, "scaffoldExportButton")
        assert not run.isEnabled() and not export.isEnabled()
        widget.accept_dataset(*dataset)
        run.click()
        wait_for_result(app, widget)
        assert child(widget, QTableWidget, "scaffoldParentsTable").rowCount() == 3
        assert child(widget, QTableWidget, "scaffoldGroupsTable").rowCount() == 1
        assert "shared" in child(widget, QLabel, "scaffoldStatus").text().lower()
        assert export.isEnabled()
        destination = tmp_path / "audit.json"
        assert widget.export_result(destination) == destination
        assert "c1ccccc1" in json.dumps(json.loads(destination.read_text()))
        widget.accept_dataset(*dataset)
        assert not export.isEnabled()
        assert child(widget, QTableWidget, "scaffoldParentsTable").rowCount() == 0
    finally:
        dispose(widget, app)


def test_scaffold_gui_handles_worker_failure_without_exporting_previous_result(
    app, dataset, monkeypatch
):
    import pharmvalidate.gui.scaffold_audit as gui

    def fail(command):
        raise ValueError("Rejected test input")

    monkeypatch.setattr(gui, "_execute", fail)
    widget = ScaffoldAuditModule()
    try:
        widget.accept_dataset(*dataset)
        widget.run()
        wait_for_result(app, widget)
        assert "Rejected test input" in child(widget, QLabel, "scaffoldStatus").text()
        assert not child(widget, QPushButton, "scaffoldExportButton").isEnabled()
    finally:
        dispose(widget, app)


@pytest.mark.parametrize("extension", ["json", "xlsx", "zip"])
def test_mapping_to_export_dialog_flow(app, dataset, tmp_path, monkeypatch, extension):
    from pharmvalidate.gui.spreadsheet_mapper import SpreadsheetMapper

    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *args, **kwargs: (dataset[0].source_path, "")
    )
    destination = tmp_path / f"audit.{extension}"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(destination), "")
    )

    def confirm(dialog):
        mapper = child(dialog, SpreadsheetMapper, "spreadsheetMapper")
        for role, column in (
            ("molecule_id", "id"),
            ("experimental_class", "class"),
            ("structure", "smiles"),
        ):
            assert mapper.set_mapping(role, column)
        mapper.set_class_mapping_confirmed(True)
        assert mapper.confirm_mapping()
        return 1

    monkeypatch.setattr(QDialog, "exec", confirm)
    widget = ScaffoldAuditModule()
    try:
        child(widget, QPushButton, "scaffoldImportButton").click()
        child(widget, QPushButton, "scaffoldRunButton").click()
        wait_for_result(app, widget)
        child(widget, QPushButton, "scaffoldExportButton").click()
        assert destination.stat().st_size > 0
        existing = destination.read_bytes()
        assert widget.export_result(destination) is None
        assert destination.read_bytes() == existing
    finally:
        dispose(widget, app)


def test_rejects_export_without_data_and_cancelled_or_invalid_import(app, tmp_path, monkeypatch):
    widget = ScaffoldAuditModule()
    try:
        assert widget.export_result(tmp_path / "none.json") is None
        widget.run()
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args, **kwargs: ("", ""))
        child(widget, QPushButton, "scaffoldImportButton").click()
        assert not child(widget, QPushButton, "scaffoldRunButton").isEnabled()
        monkeypatch.setattr(
            QFileDialog,
            "getOpenFileName",
            lambda *args, **kwargs: (str(tmp_path / "absent.csv"), ""),
        )
        child(widget, QPushButton, "scaffoldImportButton").click()
        assert "Cannot import" in child(widget, QLabel, "scaffoldStatus").text()
    finally:
        dispose(widget, app)


def test_closed_page_ignores_result_and_rejects_new_input(app, dataset):
    widget = ScaffoldAuditModule()
    try:
        widget.close()
        widget._complete(ValueError("late result"))
        with pytest.raises(RuntimeError, match="Wait"):
            widget.accept_dataset(*dataset)
        assert not child(widget, QPushButton, "scaffoldExportButton").isEnabled()
    finally:
        dispose(widget, app)
