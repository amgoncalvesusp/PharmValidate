import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QFileDialog, QLabel, QPushButton

from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.spreadsheet_mapper import SpreadsheetMapper


@pytest.fixture
def mapper(tmp_path: Path):
    app = ensure_application([])
    widget = SpreadsheetMapper()
    source = tmp_path / "molecules.csv"
    source.write_text("id,smiles\nA,CCO\nB,CCN\n", encoding="utf-8")
    assert widget.load_source(source)
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_no_class_assignment_by_default(mapper):
    combo = mapper.findChild(QComboBox, "datasetWholeClass")
    assert combo is not None and combo.currentData() is None
    confirm = mapper.findChild(QCheckBox, "datasetWholeClassConfirmed")
    assert confirm is not None and not confirm.isChecked()
    assert not mapper.assign_dataset_class("active")
    assert mapper.assign_dataset_class("active", confirmed=True)
    assert mapper.preview.source_rows[0]["pv_assigned_class"] == "active"
    assert not mapper.confirm_mapping()  # No score was fabricated.
    message = mapper.findChild(QLabel, "spreadsheetValidationMessage")
    assert "score" in message.text().lower()


def test_metadata_join_maps_fields_and_detects_later_change(mapper, tmp_path):
    metadata = tmp_path / "metadata.csv"
    metadata.write_text("id,class,score\nA,active,5\nB,decoy,1\n", encoding="utf-8")
    assert mapper.load_metadata(metadata, source_id_column="id", metadata_id_column="id")
    mapper.set_class_mapping_confirmed(True)
    assert mapper.confirm_mapping()
    assert mapper.mapping.score == "score"
    assert mapper.preview.source_rows[0]["pv_metadata_path"] == str(metadata.resolve())
    metadata.write_text("id,class,score\nA,active,6\nB,decoy,1\n", encoding="utf-8")
    assert not mapper.confirm_mapping()
    assert mapper.preview is None


def test_failed_join_preserves_snapshot_and_mapping(mapper, tmp_path):
    before = mapper.preview
    metadata = tmp_path / "wrong.csv"
    metadata.write_text("id,class\nA,active\nC,decoy\n", encoding="utf-8")
    assert not mapper.load_metadata(metadata, source_id_column="id", metadata_id_column="id")
    assert mapper.preview is before


def test_whole_class_assignment_survives_metadata_with_another_class(mapper, tmp_path):
    assert mapper.assign_dataset_class("active", confirmed=True)
    metadata = tmp_path / "classes.csv"
    metadata.write_text("id,class,score\nA,decoy,5\nB,decoy,1\n", encoding="utf-8")
    assert mapper.load_metadata(metadata, source_id_column="id", metadata_id_column="id")
    mapper.set_class_mapping_confirmed(True)
    assert mapper.confirm_mapping()
    assert mapper.mapping.experimental_class == "pv_assigned_class"
    assert mapper.preview.source_rows[0]["class"] == "decoy"
    assert mapper.preview.source_rows[0]["pv_assigned_class"] == "active"


def test_manual_roles_and_class_aliases_survive_new_inference(mapper, tmp_path):
    source = tmp_path / "manual.csv"
    source.write_text("id,smiles,group\nA,CCO,yes\nB,CCN,no\n", encoding="utf-8")
    assert mapper.load_source(source)
    # Explicitly mapped ID may use any source field; new inference must not claim it back.
    assert mapper.set_mapping("structure", None)
    assert mapper.set_mapping("molecule_id", "smiles")
    assert mapper.set_mapping("structure", "id")
    assert mapper.set_mapping("experimental_class", "group")
    mapper.set_class_aliases({"yes": "active", "no": "decoy"})
    metadata = tmp_path / "manual-metadata.csv"
    metadata.write_text("id,class,score\nA,active,5\nB,decoy,1\n", encoding="utf-8")
    assert mapper.load_metadata(metadata, source_id_column="id", metadata_id_column="id")
    mapper.set_class_mapping_confirmed(True)
    assert mapper.confirm_mapping()
    assert mapper.mapping.molecule_id == "smiles"
    assert mapper.mapping.structure == "id"
    assert mapper.mapping.experimental_class == "group"
    assert dict(mapper.mapping.class_aliases) == {"yes": "active", "no": "decoy"}


@pytest.mark.parametrize("accepted", [False, True])
def test_metadata_dialog_accept_or_cancel(mapper, tmp_path, monkeypatch, accepted):
    metadata = tmp_path / "dialog.csv"
    metadata.write_text("id,class,score\nA,active,5\nB,decoy,1\n", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(metadata), ""))
    monkeypatch.setattr(
        QDialog,
        "exec",
        lambda self: (QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected),
    )
    before = mapper.preview
    mapper.findChild(QPushButton, "datasetAttachMetadata").click()
    assert (mapper.preview is before) is (not accepted)


def test_class_controls_require_choice_and_confirmation(mapper):
    apply = mapper.findChild(QPushButton, "datasetApplyWholeClass")
    apply.click()
    assert "Choose" in mapper.findChild(QLabel, "spreadsheetValidationMessage").text()
    choice = mapper.findChild(QComboBox, "datasetWholeClass")
    choice.setCurrentIndex(1)
    apply.click()
    assert "confirm" in mapper.findChild(QLabel, "spreadsheetValidationMessage").text()
    mapper.findChild(QCheckBox, "datasetWholeClassConfirmed").setChecked(True)
    apply.click()
    assert mapper.preview.source_rows[0]["pv_assigned_class"] == "active"
    choice.setCurrentIndex(2)
    assert not mapper.findChild(QCheckBox, "datasetWholeClassConfirmed").isChecked()


def test_missing_source_and_deleted_metadata_are_actionable(mapper, tmp_path):
    metadata = tmp_path / "deleted.csv"
    metadata.write_text("id,class,score\nA,active,5\nB,decoy,1\n", encoding="utf-8")
    assert mapper.load_metadata(metadata, source_id_column="id", metadata_id_column="id")
    metadata.unlink()
    assert not mapper.confirm_mapping()
    assert mapper.preview is None
    assert not mapper.assign_dataset_class("active", confirmed=True)
    assert not mapper.load_metadata(metadata, source_id_column="id", metadata_id_column="id")
    mapper.findChild(QPushButton, "datasetAttachMetadata").click()
    assert "Load" in mapper.findChild(QLabel, "spreadsheetValidationMessage").text()
