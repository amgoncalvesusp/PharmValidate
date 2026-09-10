import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QPushButton, QScrollArea

from pharmvalidate.gui.app import create_main_window
from pharmvalidate.gui.spreadsheet_mapper import SpreadsheetMapper


def _sdf(path: Path) -> None:
    from rdkit import Chem

    with Chem.SDWriter(str(path)) as writer:
        for identifier, smiles, label, score in (
            ("A", "c1ccccc1", "active", "0.9"),
            ("D", "c1ccncc1", "decoy", "0.1"),
        ):
            molecule = Chem.MolFromSmiles(smiles)
            assert molecule is not None
            for key, value in (
                ("_Name", identifier),
                ("Class", label),
                ("Score", score),
                ("State", "valid_score"),
            ):
                molecule.SetProp(key, value)
            writer.write(molecule)


@pytest.mark.parametrize(
    "tool_id,import_button,run_button",
    [
        ("dataset", "datasetImportButton", "datasetExecuteButton"),
        ("active_selection", "datasetImportButton", "datasetExecuteButton"),
        ("decoy_audit", "datasetImportButton", "datasetExecuteButton"),
        ("scaffold_audit", "scaffoldImportButton", "scaffoldRunButton"),
        ("result_import", "pharmacophoreImportGenericButton", "runImportedValidationButton"),
    ],
)
def test_standalone_module_imports_sdf_without_conversion_module(
    tmp_path, monkeypatch, tool_id, import_button, run_button
):
    app = QApplication.instance() or QApplication([])
    source = tmp_path / "structures.sdf"
    _sdf(source)
    window = create_main_window()
    filters = []

    def choose(*args, **kwargs):
        filters.append(kwargs["filter"])
        return str(source), ""

    def confirm(dialog):
        mapper = dialog.findChild(SpreadsheetMapper)
        assert mapper is not None and mapper.preview is not None
        assert mapper.preview.source_format.value == "sdf"
        assert mapper.preview.row_count == 2
        assert dialog.findChild(QScrollArea) is not None
        help_toggle = mapper.findChild(QPushButton, "spreadsheetToggleHelp")
        assert help_toggle is not None and not help_toggle.isChecked()
        for role, column in (
            ("molecule_id", "molecule_id"),
            ("structure", "smiles"),
            ("experimental_class", "Class"),
            ("score", "Score"),
            ("result_state", "State"),
        ):
            assert mapper.set_mapping(role, column)
        mapper.set_class_mapping_confirmed(True)
        assert mapper.confirm_mapping()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QFileDialog, "getOpenFileName", choose)
    monkeypatch.setattr(QDialog, "exec", confirm)
    try:
        if tool_id == "result_import":
            window.project_manager.create_project(tmp_path / "project", name="Independent ROC")
        window.workspace.launch_tool(tool_id)
        button = window.findChild(QPushButton, import_button)
        assert button is not None
        button.click()
        run = window.findChild(QPushButton, run_button)
        assert run is not None and run.isEnabled()
        assert filters and "*.sdf" in filters[0] and "*.mol2" in filters[0]
        assert "molecular_conversion" not in window.workspace._tool_pages
    finally:
        window.close()
        app.processEvents()
