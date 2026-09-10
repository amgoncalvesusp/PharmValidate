import json
from dataclasses import replace
from hashlib import sha256
from typing import Any, cast
from zipfile import ZipFile

import pytest

from pharmvalidate.adapters import CrossMinerAdapter
from pharmvalidate.application.plot_documents import PlotDocument
from pharmvalidate.application.project_lifecycle import ProjectLifecycleService, ReportExportService
from pharmvalidate.application.validation_package import export_validation_package
from pharmvalidate.application.validation_run import ValidationRunPolicy, execute_validation_run
from pharmvalidate.domain import ColumnMapping, ScoreDirection
from pharmvalidate.validation.collapse import AggregationPolicy


def make_run(tmp_path, name="scores", first_score=4):
    path = tmp_path / f"{name}.csv"
    path.write_text(
        "Molecule_ID,Class,Fit,Result_State\n"
        f"A1,active,{first_score},valid_score\nA2,active,2,valid_score\n"
        "D1,decoy,3,valid_score\nD2,decoy,1,valid_score\n",
        encoding="utf-8",
    )
    imported = CrossMinerAdapter(
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        mapping=ColumnMapping(
            molecule_id="Molecule_ID",
            experimental_class="Class",
            score="Fit",
            result_state="Result_State",
        ),
    ).read(path)
    project = ProjectLifecycleService().create_project(tmp_path / name, name=name)
    return execute_validation_run(
        project.root,
        imported,
        aggregation_policy=AggregationPolicy(),
        scoring_policy=ValidationRunPolicy(bootstrap_replicates=20),
    )


@pytest.mark.parametrize("edited", [False, True])
def test_package_contains_current_evidence_reports_and_editable_roc(tmp_path, edited):
    run = make_run(tmp_path)
    assert run.plot_source is not None and run.plot_specification is not None
    assert run.workbook.roc is not None
    document = None
    if edited:
        document = PlotDocument(
            run.plot_source,
            run.plot_specification.model_copy(
                update={"font_size": 17, "dpi": 72, "preset_id": None}
            ),
        )
    destination = tmp_path / "validation.zip"
    assert export_validation_package(run.report_binding, destination, document) == destination
    with ZipFile(destination) as archive:
        assert set(archive.namelist()) == {
            "report.pdf",
            "report.html",
            "validation.xlsx",
            "methods.md",
            "evidence.json",
            "roc.png",
            "roc.svg",
            "roc.csv",
            "roc.plot.json",
            "manifest.json",
        }
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["project_id"] == str(run.report_binding.project_id)
        assert manifest["run_id"] == run.run_id
        assert not manifest["unavailable"]
        for name, metadata in manifest["files"].items():
            content = archive.read(name)
            assert metadata["sha256"] == sha256(content).hexdigest()
            assert metadata["bytes"] == len(content)
        evidence = json.loads(archive.read("evidence.json"))
        assert evidence["workbook"]["validation_input"]["sample_count"] == 4
        assert archive.read("report.pdf").startswith(b"%PDF")
        assert archive.read("roc.png").startswith(b"\x89PNG")
        plot = json.loads(archive.read("roc.plot.json"))
        assert plot["source"] == run.workbook.roc.model_dump(mode="json")
        if edited:
            assert plot["specification"]["font_size"] == 17
    assert not list(tmp_path.glob(".validation-package-*"))


def test_foreign_plot_rejected_even_when_auc_matches(tmp_path):
    current = make_run(tmp_path)
    other = make_run(tmp_path, "other", first_score=5)
    assert current.workbook.roc is not None and other.workbook.roc is not None
    assert other.plot_source is not None and other.plot_specification is not None
    assert (
        current.workbook.roc.requested_direction_auc == other.workbook.roc.requested_direction_auc
    )
    destination = tmp_path / "foreign.zip"
    with pytest.raises(ValueError, match="ROC.*match"):
        export_validation_package(
            current.report_binding,
            destination,
            PlotDocument(other.plot_source, other.plot_specification),
        )
    assert not destination.exists()


def test_package_never_overwrites_and_failure_leaves_no_partial_zip(tmp_path, monkeypatch):
    run = make_run(tmp_path)
    destination = tmp_path / "existing.zip"
    destination.write_bytes(b"preserve")
    with pytest.raises(FileExistsError):
        export_validation_package(run.report_binding, destination)
    assert destination.read_bytes() == b"preserve"

    def fail(self, command):
        raise RuntimeError("report writer failed")

    monkeypatch.setattr(ReportExportService, "export", fail)
    destination = tmp_path / "failed.zip"
    with pytest.raises(RuntimeError, match="report writer failed"):
        export_validation_package(run.report_binding, destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".validation-package-*"))


def test_missing_report_is_explicit_in_manifest_not_fabricated(tmp_path):
    run = make_run(tmp_path)
    binding = replace(run.report_binding, report=None)
    destination = tmp_path / "partial.zip"
    export_validation_package(binding, destination)
    with ZipFile(destination) as archive:
        assert "report.pdf" not in archive.namelist()
        assert "report.html" not in archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
        assert set(manifest["unavailable"]) == {"pdf", "html"}


def test_missing_roc_export_and_input_guards(tmp_path):
    run = make_run(tmp_path)
    assert run.plot_source is not None and run.plot_specification is not None
    document = PlotDocument(run.plot_source, run.plot_specification)
    methods_only = replace(run.report_binding, report=None, workbook=None)
    destination = tmp_path / "methods-only.zip"
    export_validation_package(methods_only, destination)
    with ZipFile(destination) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["roc_style"] == "unavailable"
        assert "roc" in manifest["unavailable"]
        assert "roc.png" not in archive.namelist()
    with pytest.raises(ValueError, match="ROC.*match"):
        export_validation_package(methods_only, tmp_path / "missing-roc.zip", document)
    with pytest.raises(TypeError, match="PlotDocument"):
        export_validation_package(
            run.report_binding, tmp_path / "bad-plot.zip", cast(Any, object())
        )
    with pytest.raises(TypeError, match="provenance-bound"):
        export_validation_package(cast(Any, object()), tmp_path / "bad-binding.zip")
    with pytest.raises(ValueError, match="No validated evidence"):
        export_validation_package(replace(methods_only, methods=None), tmp_path / "empty.zip")
