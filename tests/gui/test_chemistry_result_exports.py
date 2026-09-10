import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from PySide6.QtWidgets import QFileDialog, QPushButton

from pharmvalidate.application.chemistry_exports import export_conformer_results
from pharmvalidate.application.commands import ConformerBatchOutcome
from pharmvalidate.gui.modules.molecular_conversion import MolecularConversionModule
from pharmvalidate.jobs.models import ConformerBatchResult, JobStatus
from tests.gui import test_chemistry_desktop_flow as fixtures
from tests.gui.test_molecular_modules import (
    _batch_parent,
    _conversion,
    _conversion_outcome,
    _MolecularServiceFake,
)

desktop = fixtures.desktop
qapp = fixtures.qapp


def completed(desktop):
    host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))
    page.submit()
    command = jobs.submitted[-1]
    output = Path(command.project_root) / command.output_locator
    output.mkdir(parents=True)
    for name in ("ensemble.sdf", "manifest.parquet", "qc.json"):
        (output / name).write_text(name, encoding="utf-8")
    checkpoint = Path(command.project_root) / command.checkpoint_locator
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.write_text("{}", encoding="utf-8")
    result = ConformerBatchOutcome(
        result=ConformerBatchResult(
            output_dir=str(output),
            checkpoint_path=str(checkpoint),
            ensemble_sdf_path=str(output / "ensemble.sdf"),
            manifest_parquet_path=str(output / "manifest.parquet"),
            completed_parent_count=1,
            generated_parent_count=1,
            total_conformer_count=1,
        ),
        artifacts=(),
    )
    jobs.current = JobStatus.COMPLETED
    snapshot = jobs.status(page.active_job_id).model_copy(
        update={"result_payload": result.model_dump(mode="json")}
    )
    page._accept_snapshot(snapshot)
    return host, flow, page, command, result, snapshot


def test_conformer_export_copies_structures_qc_and_complete_executed_evidence(desktop, tmp_path):
    host, flow, page, command, result, snapshot = completed(desktop)
    destination = tmp_path / "conformers.zip"
    export_conformer_results(command, result, snapshot, destination)
    with ZipFile(destination) as archive:
        assert archive.read("outputs/qc.json") == b"qc.json"
        assert archive.read("outputs/ensemble.sdf") == b"ensemble.sdf"
        evidence = json.loads(archive.read("result.json"))
        assert evidence["command"]["run_id"] == command.run_id
        assert evidence["files"]["outputs/qc.json"]["sha256"]
    with pytest.raises(FileExistsError):
        export_conformer_results(command, result, snapshot, destination)


def test_conformer_export_rejects_outside_result_and_active_job(desktop, tmp_path):
    host, flow, page, command, result, snapshot = completed(desktop)
    unsafe = result.model_copy(
        update={
            "result": result.result.model_copy(
                update={"ensemble_sdf_path": str(tmp_path / "outside.sdf")}
            )
        }
    )
    with pytest.raises(ValueError, match="escapes"):
        export_conformer_results(
            command,
            unsafe,
            snapshot.model_copy(update={"result_payload": unsafe.model_dump(mode="json")}),
            tmp_path / "bad.zip",
        )
    with pytest.raises(ValueError):
        export_conformer_results(
            command,
            result,
            snapshot.model_copy(update={"status": JobStatus.RUNNING}),
            tmp_path / "active.zip",
        )


def test_export_button_only_current_terminal_job(desktop, tmp_path, monkeypatch):
    host, flow, page, command, result, snapshot = completed(desktop)
    button = page.findChild(QPushButton, "conformerExportResultsButton")
    assert button is not None and button.isEnabled()
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *args, **kwargs: (str(tmp_path / "from-gui.zip"), "ZIP (*.zip)"),
    )
    button.click()
    assert (tmp_path / "from-gui.zip").is_file()
    page.submit()
    assert not button.isEnabled()


def test_new_input_invalidates_completed_export(desktop, tmp_path):
    host, flow, page, command, result, snapshot = completed(desktop)
    assert not flow.load_smiles(tmp_path / "missing.smi")
    assert not page.findChild(QPushButton, "conformerExportResultsButton").isEnabled()


def test_conformer_publication_failure_removes_owned_staging(desktop, tmp_path, monkeypatch):
    import os

    host, flow, page, command, result, snapshot = completed(desktop)

    def fail(*args, **kwargs):
        raise OSError("link failed")

    monkeypatch.setattr(os, "link", fail)
    with pytest.raises(OSError, match="link failed"):
        export_conformer_results(command, result, snapshot, tmp_path / "failed.zip")
    assert not (tmp_path / "failed.zip").exists()
    assert not list(tmp_path.glob(".conformer-export-*"))


def test_conversion_qc_export_preserves_complete_outcome(desktop, tmp_path, monkeypatch):
    host, flow, page, jobs = desktop
    service = _MolecularServiceFake(_conversion_outcome(_conversion()))
    conversion = MolecularConversionModule(host, service=service)
    flow.attach("molecular_conversion", conversion)
    conversion.load_source(tmp_path / "source.sdf")
    destination = tmp_path / "qc.json"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args, **kwargs: (str(destination), "")
    )
    export_button = conversion.findChild(QPushButton, "molecularExportQcButton")
    assert export_button is not None
    export_button.click()
    assert json.loads(destination.read_text())["result"] == service.outcome.model_dump(mode="json")
