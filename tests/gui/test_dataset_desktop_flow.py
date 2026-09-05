import os
from pathlib import Path
from time import monotonic, sleep

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QLabel,
    QPushButton,
    QTableWidget,
    QWidget,
)

from pharmvalidate.application.dataset_tools import DatasetToolCommand, execute_dataset_tool
from pharmvalidate.datasets.active_selection import ActiveSelectionConfig
from pharmvalidate.datasets.importers import preview_dataset
from pharmvalidate.domain.datasets import ColumnMapping
from pharmvalidate.gui.dataset_flow import DatasetFlow
from pharmvalidate.gui.modules.datasets import DatasetValidationModule
from pharmvalidate.gui.modules.decoys import DecoyAuditModule
from pharmvalidate.gui.spreadsheet_mapper import SpreadsheetMapper


@pytest.fixture
def dataset(tmp_path: Path):
    source = tmp_path / "dataset.csv"
    source.write_text(
        "id,class,smiles,score,activity_value,activity_unit,assay_type\n"
        "a1,active,CCO,4,10,nM,Ki\n"
        "a2,active,CCC,3,100,nM,Ki\n"
        "d1,decoy,CCN,2,,,\n"
        "d2,decoy,CCCC,1,,,\n",
        encoding="utf-8",
    )
    mapping = ColumnMapping(
        molecule_id="id",
        experimental_class="class",
        structure="smiles",
        score="score",
        class_mapping_confirmed=True,
    )
    return preview_dataset(source), mapping


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_dataset_tools_use_core_audit_selection_and_decoy_evidence(dataset):
    source, mapping = dataset
    audit = execute_dataset_tool(
        DatasetToolCommand(dataset=source, mapping=mapping, action="audit")
    )
    assert audit.audit.active_count == 2 and audit.audit.decoy_count == 2
    selection = execute_dataset_tool(
        DatasetToolCommand(
            dataset=source,
            mapping=mapping,
            action="select_actives",
            active_policy=ActiveSelectionConfig(potency_cutoff=7.5),
        )
    )
    assert selection.selection is not None
    assert selection.selection.included_molecule_ids == ("a1",)
    decoys = execute_dataset_tool(
        DatasetToolCommand(dataset=source, mapping=mapping, action="decoys")
    )
    assert decoys.decoys is not None
    assert decoys.decoys.active_count == 2 and decoys.decoys.decoy_count == 2


def test_unconfirmed_classes_are_not_accepted(dataset):
    source, mapping = dataset
    with pytest.raises(ValueError, match="confirm"):
        execute_dataset_tool(
            DatasetToolCommand(
                dataset=source,
                mapping=mapping.model_copy(update={"class_mapping_confirmed": False}),
                action="audit",
            )
        )


@pytest.mark.parametrize("tool_id", ["dataset", "active_selection", "decoy_audit"])
def test_tool_buttons_execute_and_present_imported_data(dataset, tool_id, app):
    page = DecoyAuditModule() if tool_id == "decoy_audit" else DatasetValidationModule()
    flow = DatasetFlow(page)
    try:
        panel = flow.attach(page, tool_id)
        assert not _child(panel, QPushButton, "datasetExecuteButton").isEnabled()
        panel.accept_dataset(*dataset)
        assert _child(panel, QPushButton, "datasetExecuteButton").isEnabled()
        _child(panel, QPushButton, "datasetExecuteButton").click()
        deadline = monotonic() + 15
        while panel.busy and monotonic() < deadline:
            app.processEvents()
            sleep(0.005)
        assert not panel.busy
        assert "completed" in _child(panel, QLabel, "datasetToolStatus").text().lower()
        if tool_id == "decoy_audit":
            assert "Actives: 2; decoys: 2" in _child(page, QLabel, "decoyAuditCounts").text()
        elif tool_id == "active_selection":
            assert "No selection loaded" != _child(page, QLabel, "activeSelectionFunnel").text()
        else:
            assert "2" in _child(page, QLabel, "datasetActiveCount").text()
    finally:
        flow.shutdown()
        page.close()
        page.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_import_button_accepts_only_confirmed_mapper_snapshot(dataset, app, monkeypatch):
    source, _ = dataset
    page = DatasetValidationModule()
    flow = DatasetFlow(page)
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *args, **kwargs: (source.source_path, "")
    )

    def confirm(dialog):
        mapper = dialog.findChild(SpreadsheetMapper)
        for role, column in (
            ("molecule_id", "id"),
            ("structure", "smiles"),
            ("experimental_class", "class"),
            ("score", "score"),
        ):
            assert mapper.set_mapping(role, column)
        mapper.set_class_mapping_confirmed(True)
        assert mapper.confirm_mapping()
        return 1

    monkeypatch.setattr(QDialog, "exec", confirm)
    try:
        panel = flow.attach(page, "dataset")
        _child(panel, QPushButton, "datasetImportButton").click()
        assert _child(panel, QPushButton, "datasetExecuteButton").isEnabled()
        assert "4 rows loaded" in _child(panel, QLabel, "datasetToolStatus").text()
    finally:
        flow.shutdown()
        page.close()
        page.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("action", ["select_actives", "decoys"])
def test_unknown_experimental_class_is_not_silently_excluded(dataset, action):
    source, mapping = dataset
    path = Path(source.source_path)
    path.write_text(path.read_text().replace("a1,active", "a1,unknown"), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown experimental class"):
        execute_dataset_tool(
            DatasetToolCommand(dataset=preview_dataset(path), mapping=mapping, action=action)
        )


def test_explicitly_unmapped_unit_does_not_read_source_column(dataset, app):
    page = DatasetValidationModule()
    flow = DatasetFlow(page)
    try:
        panel = flow.attach(page, "active_selection")
        panel.accept_dataset(*dataset)
        unit = _child(panel, QComboBox, "dataset_activity_unitColumn")
        unit.setCurrentIndex(0)
        result = execute_dataset_tool(panel._command())
        assert result.selection is not None
        assert result.selection.included_molecule_ids == ()
    finally:
        flow.shutdown()
        page.close()
        page.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_replacing_input_clears_previous_scientific_tables(dataset, app):
    page = DatasetValidationModule()
    flow = DatasetFlow(page)
    try:
        panel = flow.attach(page, "dataset")
        panel.accept_dataset(*dataset)
        assert page.show_dataset_audit(execute_dataset_tool(panel._command()).audit)
        table = _child(page, QTableWidget, "datasetAuditRows")
        assert table.rowCount() == 4
        panel.accept_dataset(*dataset)
        assert table.rowCount() == 0
    finally:
        flow.shutdown()
        page.close()
        page.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _child[T: QWidget](parent: QWidget, kind: type[T], name: str) -> T:
    child = parent.findChild(kind, name)
    assert child is not None
    return child
