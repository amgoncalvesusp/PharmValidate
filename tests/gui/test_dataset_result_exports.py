import csv
import io
import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QCheckBox, QFileDialog, QPushButton, QSpinBox

from pharmvalidate.application.dataset_tools import (
    DatasetToolCommand,
    dataset_result_snapshot,
    execute_dataset_tool,
)
from pharmvalidate.application.result_exports import ResultExportSnapshot, export_result
from pharmvalidate.datasets.importers import preview_dataset
from pharmvalidate.domain.datasets import ColumnMapping
from pharmvalidate.gui.dataset_flow import DatasetFlow
from pharmvalidate.gui.modules.datasets import DatasetValidationModule


@pytest.fixture
def command(tmp_path):
    path = tmp_path / "input.csv"
    path.write_text(
        "id,class,smiles,score,activity_value,activity_unit,assay_type\n"
        + "\n".join(f"a{i},active,CCO,{i},10,nM,Ki" for i in range(35))
        + "\nd,decoy,CCC,0,,,\n",
        encoding="utf-8",
    )
    return DatasetToolCommand(
        dataset=preview_dataset(path),
        mapping=ColumnMapping(
            molecule_id="id",
            structure="smiles",
            score="score",
            experimental_class="class",
            class_mapping_confirmed=True,
        ),
        action="select_actives",
    )


def test_all_rows_and_provenance_export_without_reopening_source(command, tmp_path):
    result = execute_dataset_tool(command)
    snapshot = dataset_result_snapshot(command, result)
    Path(command.dataset.source_path).unlink()
    target = tmp_path / "result.json"
    export_result(snapshot, target)
    document = json.loads(target.read_text(encoding="utf-8"))
    assert len(document["result"]["audit"]["rows"]) == 36
    assert len(document["result"]["selection"]["trace"]) == 36
    assert document["metadata"]["source_sha256"] == command.dataset.source_sha256
    assert document["metadata"]["configuration"]["active_policy"]["diversity_count"] is None
    assert document["software_version"]


@pytest.mark.parametrize("suffix", [".json", ".xlsx", ".zip"])
def test_export_never_replaces_existing_output(command, tmp_path, suffix):
    target = tmp_path / ("existing" + suffix)
    target.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        export_result(dataset_result_snapshot(command, execute_dataset_tool(command)), target)
    assert target.read_bytes() == b"original"


def test_workbook_and_csv_bundle_include_rejections_and_literal_formula(command, tmp_path):
    snapshot = ResultExportSnapshot.from_payload(
        kind="test",
        payload={"value": "=1+1"},
        metadata={"source": "test"},
        tables={"trace": ({"id": "=1+1", "outcome": "EXCLUDED", "value": None},)},
    )
    from openpyxl import load_workbook

    export_result(snapshot, tmp_path / "out.xlsx")
    workbook = load_workbook(tmp_path / "out.xlsx")
    assert workbook["trace"]["A2"].value == "=1+1"
    assert workbook["trace"]["A2"].data_type == "s"
    fragments: list[str] = []
    for row in workbook["result_json"].iter_rows(min_row=2, values_only=True):
        assert isinstance(row[1], str)
        fragments.append(row[1])
    recovered = "".join(fragments)
    assert json.loads(recovered)["result"]["value"] == "=1+1"
    export_result(snapshot, tmp_path / "out.zip")
    with ZipFile(tmp_path / "out.zip") as archive:
        row = next(csv.DictReader(io.StringIO(archive.read("trace.csv").decode("utf-8-sig"))))
        assert row["id"] == "'=1+1"
        assert json.loads(archive.read("result.json"))["result"]["value"] == "=1+1"


def test_failed_workbook_leaves_no_output_or_temporary_file(tmp_path):
    snapshot = ResultExportSnapshot.from_payload(
        kind="test",
        payload={},
        metadata={},
        tables={"rows": ({"bad": "\x01"},)},
    )
    with pytest.raises(Exception):
        export_result(snapshot, tmp_path / "out.xlsx")
    assert list(tmp_path.iterdir()) == []


def test_dataset_controls_enable_exports_only_for_current_configuration(
    command, tmp_path, monkeypatch
):
    app = QApplication.instance() or QApplication([])
    page = DatasetValidationModule()
    flow = DatasetFlow(page)
    try:
        panel = flow.attach(page, "active_selection")
        panel.accept_dataset(command.dataset, command.mapping)
        button = panel.findChild(QPushButton, "datasetExportButton")
        assert button is not None and not button.isEnabled()
        panel.run()
        import time

        deadline = time.monotonic() + 10
        while panel.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.005)
        assert button.isEnabled()
        target = tmp_path / "gui-export"
        monkeypatch.setattr(
            QFileDialog,
            "getSaveFileName",
            lambda *args, **kwargs: (str(target), "Complete JSON (*.json)"),
        )
        button.click()
        assert (
            len(json.loads(target.with_suffix(".json").read_text())["result"]["audit"]["rows"])
            == 36
        )
        button.click()
        assert "Export failed" in panel._status.text()
        diversity = panel.findChild(QCheckBox, "datasetUseDiversity")
        assert diversity is not None
        diversity.setChecked(True)
        assert not button.isEnabled()
        with pytest.raises(ValueError, match="descriptor"):
            panel._command()
        descriptor = panel.findChild(QCheckBox, "datasetDescriptor_molecular_weight")
        count = panel.findChild(QSpinBox, "datasetDiversityCount")
        scale = panel.findChild(QCheckBox, "datasetStandardScale")
        assert descriptor is not None and count is not None and scale is not None
        descriptor.setChecked(True)
        count.setValue(4)
        scale.setChecked(True)
        policy = panel._command().active_policy
        assert policy.diversity_count == 4 and policy.standard_scale
        assert policy.descriptor_subset == ("molecular_weight",)
    finally:
        flow.shutdown()
        page.close()


def test_potency_modes_are_mutually_exclusive(command):
    app = QApplication.instance() or QApplication([])
    page = DatasetValidationModule()
    flow = DatasetFlow(page)
    try:
        panel = flow.attach(page, "active_selection")
        panel.accept_dataset(command.dataset, command.mapping)
        panel._use_cutoff.setChecked(True)
        panel._use_fraction.setChecked(True)
        assert not panel._use_cutoff.isChecked()
        assert panel._command().active_policy.top_fraction == 1
        app.processEvents()
    finally:
        flow.shutdown()
        page.close()
