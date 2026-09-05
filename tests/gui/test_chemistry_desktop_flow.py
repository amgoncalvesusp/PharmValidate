from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow

from pharmvalidate.application.project_lifecycle import ProjectLifecycleService
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.chemistry_flow import ChemistryFlow
from pharmvalidate.gui.modules.conformers import ConformerGenerationModule
from pharmvalidate.gui.modules.molecular_conversion import MolecularConversionModule
from pharmvalidate.gui.modules.projects import ProjectManagerModule
from pharmvalidate.jobs.models import DispatchMode, JobSnapshot, JobStatus
from pharmvalidate.projects import ProjectStore
from tests.gui.test_molecular_modules import (
    _batch_parent,
    _conversion,
    _conversion_outcome,
    _MolecularServiceFake,
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


class Jobs:
    def __init__(self):
        self.submitted = []
        self.cancelled = []
        self.current = JobStatus.RUNNING

    def submit(self, command):
        manifest = ProjectStore.open(Path(command.project_root)).manifest
        assert command.run_id in manifest.run_ids
        self.submitted.append(command)
        return f"job-{len(self.submitted)}"

    def resume(self, command):
        return self.submit(command)

    def cancel(self, job_id):
        self.cancelled.append(job_id)
        self.current = JobStatus.CANCELLED
        return self.status(job_id)

    def status(self, job_id):
        return JobSnapshot(
            job_id=job_id,
            job_type="conformer.batch",
            status=self.current,
            dispatch_mode=DispatchMode.PROCESS,
            worker_count=1,
            submitted_at=datetime.now(UTC),
            completed_units=0,
            total_units=1,
        )


class Host(QMainWindow):
    def __init__(self, root):
        super().__init__()
        self.project_manager = ProjectManagerModule(
            self, application_service=ProjectLifecycleService()
        )
        self.project_manager.create_project(root, name="Chemistry")
        self.messages = []
        self.discarded = []
        self.workspace = SimpleNamespace(discard_tool_page=self.discarded.append)

    def set_status(self, message):
        self.messages.append(message)


@pytest.fixture
def desktop(qapp, tmp_path):
    host = Host(tmp_path / "project")
    jobs = Jobs()
    page = ConformerGenerationModule(host, job_service=jobs)
    flow = ChemistryFlow(host)
    flow.attach("conformers", page)
    yield host, flow, page, jobs
    flow.shutdown()
    page.close()
    host.project_manager.shutdown()
    host.close()
    qapp.processEvents()


def test_run_registers_unique_persisted_context_before_dispatch(desktop):
    host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))
    assert page.submit() == "job-1"
    first = jobs.submitted[0]
    assert first.output_locator == f"artifacts/conformers/{first.run_id}"
    assert first.checkpoint_locator == f"checkpoints/{first.run_id}.json"
    assert flow.poll_timer.isActive()
    jobs.current = JobStatus.COMPLETED
    flow.poll()
    assert not flow.poll_timer.isActive()
    assert page.submit() == "job-2"
    assert jobs.submitted[1].run_id != first.run_id
    assert len(host.project_manager.session.manifest.run_ids) == 2


def test_project_switch_cancels_job_and_rejects_old_page(desktop, tmp_path):
    host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))
    assert page.submit()
    host.project_manager.create_project(tmp_path / "other", name="Other")
    assert jobs.cancelled == ["job-1"]
    assert not flow.poll_timer.isActive()
    assert page.submit() is None
    assert page.resume() is None
    assert len(jobs.submitted) == 1
    assert host.project_manager.session.manifest.run_ids == ()


def test_save_failure_prevents_dispatch(desktop, monkeypatch):
    host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))
    monkeypatch.setattr(host.project_manager, "save_project", lambda manifest: None)
    assert page.submit() is None
    assert not jobs.submitted


def test_project_switch_during_registration_prevents_dispatch(desktop, monkeypatch, tmp_path):
    host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))
    save = host.project_manager.save_project

    def save_and_switch(manifest):
        saved = save(manifest)
        host.project_manager.create_project(tmp_path / "switched", name="Switched")
        return saved

    monkeypatch.setattr(host.project_manager, "save_project", save_and_switch)
    assert page.submit() is None
    assert not jobs.submitted


def test_large_job_rejection_does_not_register_run(desktop, monkeypatch):
    host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))
    page._large_job_threshold = 1
    monkeypatch.setattr(flow, "confirm_large", lambda estimate: False)
    assert page.submit() is None
    assert not jobs.submitted
    assert host.project_manager.session.manifest.run_ids == ()


def test_cancel_button_remains_functional_and_stops_polling(desktop):
    _host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))
    assert page.submit()
    assert page.cancel() is not None
    assert jobs.cancelled == ["job-1"]
    assert not flow.poll_timer.isActive()


def test_rejected_import_clears_previous_batch(desktop, monkeypatch, tmp_path):
    _host, flow, page, jobs = desktop
    flow.set_records((_batch_parent(),))

    def reject(path):
        raise ValueError("Invalid SMILES row")

    monkeypatch.setattr(flow, "smiles_loader", reject)
    assert not flow.load_smiles(tmp_path / "broken.smi")
    assert page.submit() is None
    assert not jobs.submitted


@pytest.mark.parametrize("export_format", ("smi", "csv", "xlsx"))
def test_file_dialogs_connect_conversion_export_and_typed_batch(
    desktop, monkeypatch, tmp_path, export_format
):
    host, flow, conformers, jobs = desktop
    service = _MolecularServiceFake(_conversion_outcome(_conversion()))
    conversion = MolecularConversionModule(host, service=service)
    flow.attach("molecular_conversion", conversion)
    source = tmp_path / "input.sdf"
    destination = tmp_path / f"output.{export_format}"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: (str(source), ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(destination), ""))
    conversion.source_selection_requested.emit()
    assert service.conversion_commands[0].source_path == str(source)
    conversion.export_requested.emit(export_format)
    assert service.export_commands[0].output_path == str(destination)
    assert service.export_commands[0].format == export_format
    assert conformers.submit()
    assert (
        jobs.submitted[0].records[0].parent_record.uuid
        == service.outcome.result.results[0].record.uuid
    )
    conversion.close()


def test_smiles_picker_loads_real_typed_application_records(desktop, monkeypatch, tmp_path):
    _host, flow, conformers, jobs = desktop
    source = tmp_path / "molecules.smi"
    source.write_text("C[C@H](O)F chiral_molecule\n", encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **kw: (str(source), ""))
    flow.select_smiles()
    assert conformers.submit()
    parent = jobs.submitted[0].records[0].parent_record
    assert parent.user_id == "chiral_molecule"
    assert "@" in parent.isomeric_smiles
