from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from openpyxl import load_workbook

from pharmvalidate.domain import (
    ColumnMapping,
    DatasetAuditResult,
    DatasetClass,
    DatasetIssue,
    DatasetIssueCode,
    DatasetIssueSeverity,
    DatasetRow,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ProvenanceRecord,
    ResultState,
    ScientificWarning,
    ScoreDirection,
    WarningCode,
)
from pharmvalidate.domain.validation import ThresholdMode, ValidationInput, ValidationWarning
from pharmvalidate.projects import AuditLog
from pharmvalidate.projects.schema import (
    ProjectManifest,
    ProjectMetadata,
    ProvenanceReference,
    WarningReference,
)
from pharmvalidate.reports.workbook import (
    WorkbookAnalysis,
    WorkbookExportError,
    export_full_analysis_workbook,
)
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.bootstrap import bootstrap_metrics
from pharmvalidate.validation.enrichment import calculate_enrichment
from pharmvalidate.validation.pr import run_pr_analysis
from pharmvalidate.validation.roc import run_roc_analysis
from pharmvalidate.validation.thresholds import select_threshold


def _validation_input() -> ValidationInput:
    parent_ids = ("=1+1", "active-2", "decoy-1", "decoy-2")
    labels = (1, 1, 0, 0)
    scores = (0.95, 0.80, 0.30, 0.10)
    collapsed = []
    for index, (parent_id, label, score) in enumerate(
        zip(parent_ids, labels, scores, strict=True), start=2
    ):
        observation = PharmacophoreObservation(
            parent_molecule_id=parent_id,
            experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
            score=score,
            hit_status=HitStatus.HIT,
            result_state=ResultState.VALID_SCORE,
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="results.csv",
                source_sha256=f"{index:064x}",
                source_format=DatasetSourceFormat.CSV,
                header_row=1,
                source_row_number=index,
                adapter_name="test",
                adapter_version="1.0.0",
                adapter_schema_version="1",
                score_direction=ScoreDirection.HIGHER_IS_BETTER,
                column_mapping=ColumnMapping(
                    molecule_id="Molecule",
                    experimental_class="Class",
                    score="Score",
                    result_state="State",
                ),
            ),
        )
        collapsed.append(collapse_to_parent([observation], AggregationPolicy())[0])
    return ValidationInput.from_parent_results(collapsed)


def _project() -> ProjectManifest:
    return ProjectManifest(
        metadata=ProjectMetadata(
            name='=HYPERLINK("https://invalid.example")',
            description="Workbook integration fixture",
            inventor="Adriano Marques Gonçalves",
            affiliation="UNIARA",
        ),
        settings={"alpha": 0.25, "formula_like": "+SUM(1,1)", "replicates": 10},
        run_ids=("run-1",),
        warnings=(
            WarningReference(
                warning_id="warning-1",
                code="LOW_ACTIVE_COUNT",
                message="@project warning",
                run_id="run-1",
            ),
        ),
        provenance_references=(
            ProvenanceReference(
                provenance_id="provenance-1",
                locator="provenance/run-1.json",
                run_id="run-1",
            ),
        ),
    )


def _dataset_qc() -> DatasetAuditResult:
    rows = tuple(
        DatasetRow(
            source_row_number=index + 2,
            molecule_id=molecule_id,
            experimental_class=DatasetClass.ACTIVE if index < 2 else DatasetClass.DECOY,
            score=(0.95, 0.80, 0.30, 0.10)[index],
            source_values={"comment": "-formula-like" if index == 0 else "safe"},
        )
        for index, molecule_id in enumerate(("=1+1", "active-2", "decoy-1", "decoy-2"))
    )
    issue = DatasetIssue(
        code=DatasetIssueCode.UNEXPECTED_CLASS_RATIO,
        severity=DatasetIssueSeverity.WARNING,
        message="@review class ratio",
        source_row_numbers=(2,),
    )
    return DatasetAuditResult(
        rows=rows,
        issues=(issue,),
        active_count=2,
        decoy_count=2,
        error_count=0,
        warning_count=1,
        is_valid=True,
    )


def _analysis() -> WorkbookAnalysis:
    input_data = _validation_input()
    roc = run_roc_analysis(input_data)
    return WorkbookAnalysis(
        project=_project(),
        validation_input=input_data,
        dataset_qc=_dataset_qc(),
        roc=roc,
        pr=run_pr_analysis(input_data),
        thresholds=(select_threshold(roc, ThresholdMode.YOUDEN_J),),
        enrichment=calculate_enrichment(input_data, fractions=(0.25, 0.5)),
        bootstrap=bootstrap_metrics(input_data, replicates=10, seed=7),
        scientific_warnings=(
            ScientificWarning(
                code=WarningCode.LOW_ACTIVE_COUNT,
                message="=scientific warning",
                subject_id="=1+1",
            ),
        ),
        validation_warnings=(
            ValidationWarning(
                code=WarningCode.MISSING_SCORE,
                message="+validation warning",
                affected_parent_ids=("=1+1",),
            ),
        ),
        provenance_records=(
            ProvenanceRecord(
                engine_name="PharmValidate",
                engine_version="0.1.0",
                algorithm_name="integration-fixture",
                algorithm_version="1",
                schema_version="1",
                parameters={"note": "@unsafe"},
                input_hashes={"dataset": "a" * 64},
                random_seed=7,
                dependency_versions={"openpyxl": "3.1"},
                platform={"system": "test"},
                created_at=datetime(2026, 9, 4, 12, 0, tzinfo=UTC),
            ),
        ),
    )


def _row_by_first_value(sheet, expected: object) -> tuple[object, ...]:
    for row in sheet.iter_rows(min_row=2, values_only=True):
        if row[0] == expected:
            return row
    raise AssertionError(f"row {expected!r} was not found")


def test_full_workbook_has_applicable_sheets_formatting_and_frozen_values(tmp_path: Path) -> None:
    analysis = _analysis()
    destination = tmp_path / "full-analysis.xlsx"

    exported = export_full_analysis_workbook(analysis, destination)

    assert exported == destination
    workbook = load_workbook(destination, data_only=False)
    assert workbook.sheetnames == [
        "Project_Info",
        "Input_Data",
        "Dataset_QC",
        "ROC_Points",
        "PR_Points",
        "Metrics",
        "Thresholds",
        "Enrichment",
        "Bootstrap",
        "Warnings",
        "Provenance",
    ]
    for sheet in workbook.worksheets:
        assert sheet.freeze_panes == "A2"
        assert sheet.auto_filter.ref
        assert all(cell.font.bold for cell in sheet[1])
        assert all(
            (sheet.column_dimensions[chr(64 + index)].width or 0) >= 10
            for index, _cell in enumerate(sheet[1], 1)
        )

    assert _row_by_first_value(workbook["Metrics"], "ROC-AUC")[1] == pytest.approx(
        analysis.roc.requested_direction_auc  # type: ignore[union-attr]
    )
    assert _row_by_first_value(workbook["Metrics"], "Average Precision")[1] == pytest.approx(
        analysis.pr.average_precision  # type: ignore[union-attr]
    )
    assert _row_by_first_value(workbook["Enrichment"], 0.25)[3] == pytest.approx(
        analysis.enrichment.entries[0].enrichment_factor  # type: ignore[union-attr]
    )
    threshold_row = next(workbook["Thresholds"].iter_rows(min_row=2, values_only=True))
    assert threshold_row[1] == pytest.approx(analysis.thresholds[0].threshold)
    assert workbook["ROC_Points"]["F2"].number_format == "0.000000"
    assert workbook["Project_Info"]["A2"].value == "Project ID"
    assert _row_by_first_value(workbook["Project_Info"], "Project Name")[1] == (
        analysis.project.metadata.name
    )
    assert _row_by_first_value(workbook["Input_Data"], "=1+1")[0] == "=1+1"
    scientific_warning = _row_by_first_value(workbook["Warnings"], "Scientific")
    assert scientific_warning[2] == "=scientific warning"
    alpha_row = next(
        cell.row for cell in workbook["Project_Info"]["A"] if cell.value == "Setting: alpha"
    )
    data_row = next(cell.row for cell in workbook["Dataset_QC"]["A"] if cell.value == "Data Row")
    assert workbook["Project_Info"].cell(alpha_row, 2).number_format == "0.000000"
    assert workbook["Dataset_QC"].cell(data_row, 3).number_format == "0.000000"
    assert workbook["Dataset_QC"]["C2"].number_format == "0"

    for sheet in workbook.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    assert cell.data_type != "f"


def test_workbook_exports_legacy_and_structured_warning_review_ids(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "project")
    legacy = audit.mark_warning_reviewed(
        warning_id="legacy-warning",
        run_id="run-1",
        summary="Legacy review.",
    )
    structured = audit.mark_warning_set_reviewed(
        input_digest="a" * 64,
        warning_ids=("warning-a", "warning-b"),
        reviewed_by="Reviewer",
        run_id="run-1",
    )
    analysis = _analysis().model_copy(update={"audit_entries": (legacy, structured)})
    destination = tmp_path / "warning-reviews.xlsx"

    export_full_analysis_workbook(analysis, destination)

    workbook = load_workbook(destination)
    rows = tuple(
        row
        for row in workbook["Warnings"].iter_rows(min_row=2, values_only=True)
        if row[0] == "Audit"
    )
    assert [row[5] for row in rows] == ["legacy-warning", "warning-a", "warning-b"]


def test_project_only_omits_inapplicable_sheets_and_rejects_ambiguous_mapping(
    tmp_path: Path,
) -> None:
    project = ProjectManifest(metadata=ProjectMetadata(name="Project only"))
    destination = tmp_path / "project.xlsx"

    export_full_analysis_workbook(project, destination)

    assert load_workbook(destination).sheetnames == ["Project_Info"]
    with pytest.raises(TypeError, match="ProjectManifest or WorkbookAnalysis"):
        export_full_analysis_workbook(
            cast(Any, project.model_dump(mode="json")), tmp_path / "mapping.xlsx"
        )

    referenced = tmp_path / "referenced-project.xlsx"
    export_full_analysis_workbook(_project(), referenced)
    assert load_workbook(referenced).sheetnames == ["Project_Info", "Warnings", "Provenance"]


def test_export_requires_xlsx_refuses_overwrite_and_rejects_symlink(tmp_path: Path) -> None:
    analysis = _analysis()
    existing = tmp_path / "existing.xlsx"
    existing.write_bytes(b"preserve-me")

    with pytest.raises(WorkbookExportError, match="already exists"):
        export_full_analysis_workbook(analysis, existing)
    assert existing.read_bytes() == b"preserve-me"
    with pytest.raises(WorkbookExportError, match=".xlsx"):
        export_full_analysis_workbook(analysis, tmp_path / "wrong.xls")

    target = tmp_path / "target.xlsx"
    target.write_bytes(b"target")
    link = tmp_path / "link.xlsx"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation is unavailable on this host.")
    with pytest.raises(WorkbookExportError, match="already exists"):
        export_full_analysis_workbook(analysis, link)
    assert target.read_bytes() == b"target"


def test_failed_save_leaves_no_partial_or_temp_file(tmp_path: Path, monkeypatch) -> None:
    from pharmvalidate.reports import workbook as workbook_module

    destination = tmp_path / "failed.xlsx"

    def fail_save(self, _stream) -> None:
        raise OSError("simulated save failure")

    monkeypatch.setattr(workbook_module.Workbook, "save", fail_save)
    with pytest.raises(WorkbookExportError, match="could not be written"):
        export_full_analysis_workbook(_analysis(), destination)

    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []


def test_export_rejects_symlink_parent_policy_without_writing(tmp_path: Path, monkeypatch) -> None:
    unsafe_parent = tmp_path / "unsafe-parent"
    unsafe_parent.mkdir()
    destination = unsafe_parent / "analysis.xlsx"
    original = Path.is_symlink

    def report_test_parent_as_symlink(path: Path) -> bool:
        return path == unsafe_parent or original(path)

    monkeypatch.setattr(Path, "is_symlink", report_test_parent_as_symlink)
    with pytest.raises(WorkbookExportError, match="invalid or unsafe"):
        export_full_analysis_workbook(_analysis(), destination)
    assert not destination.exists()


def test_export_limits_rows_and_revalidates_constructed_nonfinite_data(
    tmp_path: Path, monkeypatch
) -> None:
    from pharmvalidate.reports import workbook as workbook_module

    with monkeypatch.context() as limited:
        limited.setattr(workbook_module, "MAX_ROWS_PER_SHEET", 3)
        with pytest.raises(WorkbookExportError, match="row limit"):
            export_full_analysis_workbook(_analysis(), tmp_path / "too-many.xlsx")
    assert not (tmp_path / "too-many.xlsx").exists()

    valid = _analysis()
    forged_input = valid.validation_input.model_construct(
        **{**valid.validation_input.__dict__, "input_evidence_sha256": "x" * 64}
    )
    forged = valid.model_construct(**{**valid.__dict__, "validation_input": forged_input})
    with pytest.raises(WorkbookExportError, match="invalid"):
        export_full_analysis_workbook(forged, tmp_path / "forged.xlsx")

    project = _project()
    nonfinite_project = project.model_construct(**{**project.__dict__, "settings": {"x": math.inf}})
    with pytest.raises(WorkbookExportError, match="invalid"):
        export_full_analysis_workbook(nonfinite_project, tmp_path / "nonfinite.xlsx")
