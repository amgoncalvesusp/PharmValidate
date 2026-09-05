from __future__ import annotations

import os
from base64 import b64encode
from dataclasses import FrozenInstanceError, replace
from io import BytesIO
from pathlib import Path
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from openpyxl import load_workbook
from PIL import Image
from PySide6.QtWidgets import QApplication, QLabel

from pharmvalidate.application.project_lifecycle import ProjectSession, ReportExportCommand
from pharmvalidate.application.report_session import (
    EvidenceEnvelope,
    ReportEvidenceBinding,
    ReportSessionService,
)
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.modules.reports import ReportExportModule
from pharmvalidate.projects import ProjectManifest, ProjectMetadata
from pharmvalidate.reports import (
    ClassCountEvidence,
    IntervalEvidence,
    MethodsTextProject,
    ReportImage,
    ReportModel,
    ReportProvenanceItem,
    RocMethods,
)


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


@pytest.fixture
def session(tmp_path: Path) -> ProjectSession:
    return ProjectSession(
        tmp_path,
        ProjectManifest(metadata=ProjectMetadata(name="Bound study"), run_ids=("run-1",)),
    )


def _binding(session: ProjectSession) -> ReportEvidenceBinding:
    project_id = session.manifest.metadata.project_id
    image = BytesIO()
    Image.new("RGB", (16, 16), color="blue").save(image, format="PNG")
    report = ReportModel(
        report_id="validated-report",
        title="Bound evidence report",
        project_name="Bound study",
        author_name="Adriano Marques Gonçalves",
        affiliation="UNIARA",
        software_version="0.1.0",
        methodological_reference="Batista et al. (2022)",
        class_counts=ClassCountEvidence(
            evidence_id="class-counts",
            active_count=2,
            decoy_count=2,
            total_count=4,
            active_fraction=0.5,
        ),
        roc_auc_ci=IntervalEvidence(
            evidence_id="auc-ci",
            metric_id="pharmvalidate.metric.roc_auc_ci95.v1",
            display_label="ROC-AUC 95% CI",
            point_estimate=0.75,
            lower=0.5,
            upper=1.0,
        ),
        provenance_summary=(
            ReportProvenanceItem(provenance_id="source", label="Source", value="validated"),
        ),
        plots=(
            ReportImage(
                image_id="roc",
                media_type="image/png",
                base64_data=b64encode(image.getvalue()).decode("ascii"),
                alt_text="ROC fixture",
                caption="Validated ROC figure fixture.",
            ),
        ),
    )
    return ReportEvidenceBinding(
        project_id=project_id,
        run_id="run-1",
        report=EvidenceEnvelope(project_id, "run-1", report),
        methods=EvidenceEnvelope(
            project_id,
            "run-1",
            MethodsTextProject(
                title="Bound study methods", roc=RocMethods(delong_confidence_level=0.95)
            ),
        ),
    )


def test_default_gui_exports_current_manifest_and_bound_scientific_evidence(
    qapp: QApplication,
    session: ProjectSession,
    tmp_path: Path,
) -> None:
    widget = ReportExportModule(
        context_provider=lambda: (session.manifest.metadata.project_id, "run-1"),
        session_provider=lambda: session,
    )
    workbook_path = tmp_path / "full.xlsx"
    assert widget.export_report("workbook", workbook_path) == workbook_path
    workbook = load_workbook(workbook_path, read_only=True)
    assert "Bound study" in str(tuple(workbook["Project_Info"].values))
    workbook.close()

    widget.bind_evidence(_binding(session))
    for kind, suffix in (("methods", "md"), ("pdf", "pdf"), ("html", "html")):
        destination = tmp_path / f"report.{suffix}"
        assert widget.export_report(kind, destination) == destination
    assert "DeLong" in (tmp_path / "report.md").read_text(encoding="utf-8")
    assert "Bound evidence report" in (tmp_path / "report.html").read_text(encoding="utf-8")
    assert (tmp_path / "report.pdf").read_bytes().startswith(b"%PDF-")


def test_project_or_run_switch_refuses_bound_evidence(
    qapp: QApplication,
    session: ProjectSession,
    tmp_path: Path,
) -> None:
    context = [(session.manifest.metadata.project_id, "run-1")]
    widget = ReportExportModule(context_provider=lambda: context[0])
    widget.bind_evidence(_binding(session))
    for changed in ((uuid4(), "run-1"), (session.manifest.metadata.project_id, "run-2")):
        context[0] = changed
        destination = tmp_path / "stale.html"
        assert widget.export_report("html", destination) is None
        assert not destination.exists()


def test_absent_or_cleared_evidence_explains_required_action(
    qapp: QApplication,
    session: ProjectSession,
    tmp_path: Path,
) -> None:
    widget = ReportExportModule(
        context_provider=lambda: (session.manifest.metadata.project_id, "run-1"),
        session_provider=lambda: session,
    )
    for kind in ("pdf", "html", "methods"):
        assert widget.export_report(kind, tmp_path / f"missing.{kind}") is None
        status = widget.findChild(QLabel, "reportStatusMessage")
        assert status is not None and "Bind validated" in status.text()
    widget.bind_evidence(_binding(session))
    widget.clear_evidence()
    assert widget.export_report("html", tmp_path / "cleared.html") is None


def test_binding_rejects_relabelled_and_untyped_scientific_evidence(
    session: ProjectSession,
) -> None:
    binding = _binding(session)
    with pytest.raises(ValueError, match="context"):
        replace(binding, project_id=uuid4())
    with pytest.raises(ValueError, match="context"):
        replace(binding, run_id="another-run")
    assert binding.report is not None
    with pytest.raises(TypeError, match="envelope"):
        replace(binding, report=binding.report.payload)
    with pytest.raises(FrozenInstanceError):
        binding.run_id = "changed"  # type: ignore[misc]


def test_binding_does_not_replace_previous_evidence_on_context_failure(
    qapp: QApplication,
    session: ProjectSession,
    tmp_path: Path,
) -> None:
    widget = ReportExportModule(
        context_provider=lambda: (session.manifest.metadata.project_id, "run-1"),
    )
    widget.bind_evidence(_binding(session))
    other = ProjectSession(tmp_path, ProjectManifest(metadata=ProjectMetadata(name="Other")))
    with pytest.raises(RuntimeError, match="context"):
        widget.bind_evidence(_binding(other))
    assert widget.export_report("html", tmp_path / "original.html") is not None


@pytest.mark.parametrize("run_id", ["", " ", " run-1"])
def test_evidence_envelope_requires_canonical_origin(run_id: str) -> None:
    with pytest.raises(ValueError, match="canonical"):
        EvidenceEnvelope(uuid4(), run_id, None)


def test_evidence_envelope_requires_uuid_and_correct_payload(session: ProjectSession) -> None:
    with pytest.raises(TypeError, match="UUID"):
        EvidenceEnvelope("not-a-uuid", "run-1", None)  # type: ignore[arg-type]
    binding = _binding(session)
    with pytest.raises(TypeError, match="payload type"):
        replace(binding, report=binding.methods)
    other_manifest = ProjectManifest(metadata=ProjectMetadata(name="Other"), run_ids=("run-1",))
    with pytest.raises(ValueError, match="context"):
        replace(binding, workbook=EvidenceEnvelope(binding.project_id, "run-1", other_manifest))


def test_session_source_reloads_matching_evidence_and_checks_context_after_load(
    session: ProjectSession,
    tmp_path: Path,
) -> None:
    context = [(session.manifest.metadata.project_id, "run-1")]
    binding = _binding(session)
    loads: list[str] = []

    def source(active: ProjectSession, run_id: str) -> ReportEvidenceBinding:
        assert active == session
        loads.append(run_id)
        return binding

    service = ReportSessionService(
        context_provider=lambda: context[0],
        session_provider=lambda: session,
        evidence_source=source,
    )
    command = ReportExportCommand(
        project_id=binding.project_id,
        run_id="run-1",
        kind="methods",
        destination=tmp_path / "loaded.md",
    )
    assert service.export(command).is_file()
    assert loads == ["run-1"]

    def switching_source(active: ProjectSession, run_id: str) -> ReportEvidenceBinding:
        context[0] = (uuid4(), "run-1")
        return binding

    switched_service = ReportSessionService(
        context_provider=lambda: context[0],
        session_provider=lambda: session,
        evidence_source=switching_source,
    )
    with pytest.raises(RuntimeError, match="context"):
        switched_service.export(command.model_copy(update={"destination": tmp_path / "stale.md"}))
    assert not (tmp_path / "stale.md").exists()


def test_default_workbook_uses_latest_manifest_at_each_export(
    qapp: QApplication,
    session: ProjectSession,
    tmp_path: Path,
) -> None:
    active = [session]
    widget = ReportExportModule(
        context_provider=lambda: (session.manifest.metadata.project_id, "run-1"),
        session_provider=lambda: active[0],
    )
    widget.export_report("workbook", tmp_path / "first.xlsx")
    manifest = session.manifest.model_copy(
        update={
            "metadata": session.manifest.metadata.model_copy(update={"name": "Updated study"}),
        }
    )
    active[0] = ProjectSession(session.root, manifest)
    destination = tmp_path / "latest.xlsx"
    assert widget.export_report("workbook", destination) == destination
    workbook = load_workbook(destination, read_only=True)
    assert "Updated study" in str(tuple(workbook["Project_Info"].values))
    workbook.close()


def test_missing_context_or_session_mismatch_refuses_export(
    qapp: QApplication,
    session: ProjectSession,
    tmp_path: Path,
) -> None:
    widget = ReportExportModule()
    assert widget.export_report("workbook", tmp_path / "none.xlsx") is None
    widget.clear_evidence()
    service = ReportSessionService(context_provider=None)
    with pytest.raises(RuntimeError, match="No active"):
        service.bind_evidence(_binding(session))
    with pytest.raises(TypeError, match="ReportEvidenceBinding"):
        service.bind_evidence(None)  # type: ignore[arg-type]
    widget = ReportExportModule(
        context_provider=lambda: (uuid4(), "run-1"),
        session_provider=lambda: session,
    )
    assert widget.export_report("workbook", tmp_path / "mismatch.xlsx") is None
    assert not tuple(tmp_path.glob("*.xlsx"))
