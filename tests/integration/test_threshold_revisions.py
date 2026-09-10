import json
from collections.abc import Mapping

import pytest
from openpyxl import load_workbook

from pharmvalidate.application import validation_run
from pharmvalidate.application.project_lifecycle import (
    ProjectLifecycleService,
    ReportExportCommand,
    ReportExportKind,
)
from pharmvalidate.application.report_session import ReportSessionService
from pharmvalidate.domain.validation import ThresholdMode
from pharmvalidate.validation.thresholds import select_threshold
from tests.integration.test_validation_run import _import


def _run(tmp_path):
    session = ProjectLifecycleService().create_project(tmp_path / "project", name="Threshold")
    return validation_run.execute_validation_run(
        session.root,
        _import(tmp_path),
        aggregation_policy=validation_run.AggregationPolicy(),
        scoring_policy=validation_run.ValidationRunPolicy(bootstrap_replicates=10),
    )


def test_threshold_revision_is_immutable_reopens_and_exports_exact_selection(tmp_path, monkeypatch):
    original = _run(tmp_path)
    path = original.session.root / f"validation-runs/{original.run_id}/evidence.json"
    before = path.read_bytes()
    assert original.workspace_command.roc_result is not None
    threshold = select_threshold(
        original.workspace_command.roc_result, ThresholdMode.USER_DEFINED, user_threshold=3.5
    )
    monkeypatch.setattr(
        validation_run, "run_roc_analysis", lambda *a: pytest.fail("Recomputed ROC")
    )
    revised = validation_run.revise_validation_threshold(
        original.session, original.run_id, threshold
    )
    assert revised.run_id != original.run_id
    assert path.read_bytes() == before
    assert revised.workspace_command.input_data == original.workspace_command.input_data
    assert revised.workspace_command.roc_result == original.workspace_command.roc_result
    assert revised.workspace_command.classification_result == threshold.metrics
    assert revised.workbook.thresholds == (threshold,)
    restored = validation_run.reopen_validation_run(original.session.root)
    assert restored.workspace_command == revised.workspace_command
    assert restored.workbook == revised.workbook
    configurations = restored.session.manifest.settings["run_configurations"]
    assert isinstance(configurations, Mapping)
    configuration = configurations[revised.run_id]
    assert isinstance(configuration, Mapping)
    assert configuration["parent_run_id"] == original.run_id
    exporter = ReportSessionService(
        context_provider=lambda: (revised.report_binding.project_id, revised.run_id)
    )
    exporter.bind_evidence(restored.report_binding)
    formats: tuple[tuple[ReportExportKind, str], ...] = (
        ("workbook", "xlsx"),
        ("html", "html"),
        ("methods", "md"),
    )
    for kind, suffix in formats:
        exporter.export(
            ReportExportCommand(
                project_id=revised.report_binding.project_id,
                run_id=revised.run_id,
                kind=kind,
                destination=tmp_path / f"revised.{suffix}",
            )
        )
    workbook = load_workbook(tmp_path / "revised.xlsx")
    row = tuple(workbook["Thresholds"].values)[1]
    assert row[0:2] == ("user_defined", 3.5)
    assert row[4:8] == (1, 0, 2, 1)
    columns = dict(zip(next(workbook["Thresholds"].values), row, strict=True))
    assert columns["Balanced accuracy [fraction]"] == threshold.metrics.balanced_accuracy
    assert columns["F1 [fraction]"] == threshold.metrics.f1
    assert columns["MCC [coefficient]"] == threshold.metrics.matthews_correlation_coefficient
    workbook.close()
    assert "3.5" in (tmp_path / "revised.html").read_text(encoding="utf-8")
    assert "True positives" in (tmp_path / "revised.html").read_text(encoding="utf-8")
    assert "3\\.5" in (tmp_path / "revised.md").read_text(encoding="utf-8")
    artifact = revised.session.root / f"validation-runs/{revised.run_id}/evidence.json"
    payload = json.loads(artifact.read_text(encoding="utf-8"))
    for item in payload["report"]["provenance_summary"]:
        if item["provenance_id"] == "classification-threshold":
            item["value"] = "999"
    with pytest.raises(ValueError, match="report classification"):
        validation_run._RunEvidence.model_validate(payload)


def test_stale_snapshot_and_foreign_threshold_are_rejected(tmp_path):
    original = _run(tmp_path)
    assert original.workspace_command.roc_result is not None
    threshold = select_threshold(original.workspace_command.roc_result, ThresholdMode.YOUDEN_J)
    revised = validation_run.revise_validation_threshold(
        original.session, original.run_id, threshold
    )
    with pytest.raises(ValueError, match="changed"):
        validation_run.revise_validation_threshold(original.session, original.run_id, threshold)
    assert len(revised.session.manifest.run_ids) == 2
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = _run(other_dir)
    with pytest.raises(ValueError, match="ROC"):
        validation_run.revise_validation_threshold(other.session, other.run_id, threshold)
