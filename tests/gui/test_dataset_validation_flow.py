from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from openpyxl import Workbook
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableWidget

from pharmvalidate.application.data_quality import (
    DataQualityGateCommand,
    DataQualityWarningReview,
    DataQualityWarningReviewCommand,
    GenericPharmacophoreImportCommand,
    build_data_quality_gate,
    present_active_selection,
    present_dataset_audit,
    review_data_quality_warnings,
)
from pharmvalidate.application.services import WorkflowService
from pharmvalidate.chemistry.descriptors import DescriptorName
from pharmvalidate.datasets import (
    ActiveSelectionConfig,
    DecoyAuditConfig,
    DecoySelectionConfig,
    audit_dataset,
    audit_decoys,
    select_actives,
    select_decoys,
)
from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetRow,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.modules.datasets import DatasetValidationModule
from pharmvalidate.gui.modules.decoys import DecoyAuditModule
from pharmvalidate.gui.modules.pharmacophore_results import PharmacophoreResultsModule
from pharmvalidate.projects import AuditLog


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


def _row(
    molecule_id: str | None,
    dataset_class: DatasetClass | None,
    structure: str | None,
    *,
    row_number: int,
    score: float | None = 1.0,
    activity: float = 10.0,
) -> DatasetRow:
    return DatasetRow(
        source_row_number=row_number,
        molecule_id=molecule_id,
        experimental_class=dataset_class,
        score=score,
        structure=structure,
        source_values={
            "activity_value": activity,
            "activity_unit": "nM",
            "assay_type": "Ki",
            "activity_scale": "concentration",
        },
    )


def _critical_dataset():
    return audit_dataset(
        (
            _row("duplicate", DatasetClass.ACTIVE, "CCO", row_number=2),
            _row("duplicate", DatasetClass.ACTIVE, "CCN", row_number=3),
            _row("decoy-conflict", DatasetClass.DECOY, "OCC", row_number=4),
            _row(None, DatasetClass.DECOY, None, row_number=5, score=None),
        )
    )


def _warning_dataset(*, include_extra_decoy: bool = False):
    rows = [
        _row("active", DatasetClass.ACTIVE, "CCO", row_number=2),
        _row("decoy", DatasetClass.DECOY, "CCN", row_number=3),
    ]
    if include_extra_decoy:
        rows.append(_row("decoy-2", DatasetClass.DECOY, "CCC", row_number=4))
    return audit_dataset(rows, expected_active_to_decoy_ratio=(0.01, 0.25))


def _active_selection():
    return select_actives(
        (
            _row("strong", DatasetClass.ACTIVE, "CCO", row_number=2, activity=1.0),
            _row("not-active", DatasetClass.DECOY, "CCCC", row_number=3),
            _row("weak", DatasetClass.ACTIVE, "CCN", row_number=4, activity=1_000.0),
            _row("diverse", DatasetClass.ACTIVE, "CCC", row_number=5, activity=2.0),
        ),
        ActiveSelectionConfig(
            potency_cutoff=7.0,
            descriptor_subset=(DescriptorName.MOLECULAR_WEIGHT,),
            diversity_count=1,
        ),
    )


def _decoy_results():
    actives = (
        _row("a-oxygen", DatasetClass.ACTIVE, "CCO", row_number=2),
        _row("a-nitrogen", DatasetClass.ACTIVE, "CCN", row_number=3),
    )
    candidates = (
        _row("d-oxygen", DatasetClass.DECOY, "CCCO", row_number=10),
        _row("d-nitrogen", DatasetClass.DECOY, "CCCN", row_number=11),
    )
    audit = audit_decoys(actives, candidates, DecoyAuditConfig())
    selection = select_decoys(
        actives,
        candidates,
        DecoySelectionConfig(
            hba_tolerance=1,
            hbd_tolerance=1,
            molecular_weight_tolerance=30,
            rotatable_bonds_tolerance=1,
            clogp_tolerance=1.0,
            max_similarity=0.9,
        ),
    )
    return audit, selection


def _write_generic_results(path: Path, *, add_valid: bool = True) -> None:
    valid = "MOL-1,active,8.4,valid_score\n" if add_valid else ""
    path.write_text(
        "Molecule,Class,Fit,State\n"
        + valid
        + "MOL-2,decoy,,no_hit\n"
        + "MOL-3,decoy,,missing_failed\n",
        encoding="utf-8",
    )


def _mapping() -> ColumnMapping:
    return ColumnMapping(
        molecule_id="Molecule",
        experimental_class="Class",
        score="Fit",
        result_state="State",
    )


def _generic_import(tmp_path: Path, *, add_valid: bool = True):
    source = tmp_path / ("results.csv" if add_valid else "changed.csv")
    _write_generic_results(source, add_valid=add_valid)
    return (
        WorkflowService()
        .import_generic_pharmacophore(
            GenericPharmacophoreImportCommand(
                source_path=str(source),
                mapping=_mapping(),
                score_direction=ScoreDirection.HIGHER_IS_BETTER,
            )
        )
        .result
    )


def _gate_command(tmp_path: Path, *, run_id: str = "test-run", **evidence: Any):
    return DataQualityGateCommand(
        project_root=str(tmp_path / "project"),
        run_id=run_id,
        **evidence,
    )


def test_dataset_dashboard_traces_every_row_and_reports_canonical_problems() -> None:
    result = _critical_dataset()

    view = present_dataset_audit(result)

    assert (view.active_count, view.decoy_count) == (2, 2)
    assert view.class_ratio == 1.0
    assert view.duplicate_count == 2
    assert view.conflict_count == 2
    assert view.missing_value_count == 1
    assert [item.source_row_number for item in view.rows] == [2, 3, 4, 5]
    row_two = view.rows[0]
    assert row_two.disposition == "excluded"
    assert {"DUPLICATE_ID", "CLASS_CONFLICT"} <= set(row_two.issue_codes)
    assert row_two.molecule_id == "duplicate"
    assert all(item.evidence for item in view.rows if item.disposition == "excluded")


def test_active_selection_funnel_is_derived_from_trace_and_preserves_exclusions() -> None:
    result = _active_selection()

    view = present_active_selection(result)

    assert [stage.count for stage in view.stages] == [4, 3, 2, 1]
    assert view.funnel_text == "4 → 3 → 2 → 1"
    assert sum(item.outcome == "INCLUDED" for item in view.trace) == 1
    excluded = {item.molecule_id: item for item in view.trace if item.outcome != "INCLUDED"}
    assert excluded["not-active"].outcome == "EXCLUDED_NOT_ACTIVE"
    assert excluded["weak"].outcome == "EXCLUDED_BELOW_POTENCY_CUTOFF"
    assert excluded["weak"].details == '{"potency_cutoff":7.0}'


def test_gate_never_allows_critical_dataset_states_to_be_overridden(tmp_path: Path) -> None:
    gate_command = _gate_command(tmp_path, run_id="run-critical", dataset_audit=_critical_dataset())
    gate = build_data_quality_gate(gate_command)

    assert not gate.can_proceed
    assert gate.error_count > 0
    assert gate.duplicate_id_count == 2
    assert gate.conflict_count == 2
    assert gate.critical_ids
    with pytest.raises(ValueError, match="critical"):
        review_data_quality_warnings(
            DataQualityWarningReviewCommand(
                gate_command=gate_command,
                expected_input_digest=gate.input_digest,
                warning_ids=gate.warning_ids,
                reviewed_by="Adriano Marques Gonçalves (UNIARA)",
            )
        )
    assert not (tmp_path / "audit.ndjson").exists()


def test_warning_review_is_explicit_audited_immutable_and_stale_after_input_change(
    tmp_path: Path,
) -> None:
    imported = _generic_import(tmp_path)
    project_root = tmp_path / "project"
    command = DataQualityGateCommand(
        dataset_audit=_warning_dataset(),
        pharmacophore_import=imported,
        project_root=str(project_root),
        run_id="run-warning-review",
    )
    gate = build_data_quality_gate(command)

    assert not gate.can_proceed
    assert gate.warning_ids
    assert gate.missing_failed_count == 1
    assert (gate.hit_count, gate.no_hit_count) == (1, 1)
    reviewed = review_data_quality_warnings(
        DataQualityWarningReviewCommand(
            gate_command=command,
            expected_input_digest=gate.input_digest,
            warning_ids=gate.warning_ids,
            reviewed_by="Adriano Marques Gonçalves (UNIARA)",
        )
    )

    assert reviewed.can_proceed
    assert reviewed.review is not None
    assert reviewed.review.input_digest == gate.input_digest
    assert reviewed.review.warning_ids == gate.warning_ids
    with pytest.raises(Exception):
        reviewed.review.warning_ids = ()  # type: ignore[misc]
    entries = AuditLog(project_root).read_entries()
    assert len(entries) == 1
    assert entries[0].action_code == "warning.reviewed"
    assert entries[0].warning_ids == gate.warning_ids
    assert entries[0].input_digest == gate.input_digest
    assert entries[0].reviewed_by == "Adriano Marques Gonçalves (UNIARA)"
    assert entries[0].warning_id == f"warning-set.{entries[0].warning_set_digest}"

    rebuilt = build_data_quality_gate(command)
    assert rebuilt.can_proceed
    assert rebuilt.review == reviewed.review
    other_project = DataQualityGateCommand.model_validate(
        {**command.model_dump(mode="json"), "project_root": str(tmp_path / "other-project")}
    )
    assert not build_data_quality_gate(other_project).can_proceed
    assert (
        review_data_quality_warnings(
            DataQualityWarningReviewCommand(
                gate_command=command,
                expected_input_digest=gate.input_digest,
                warning_ids=gate.warning_ids,
                reviewed_by="Ignored repeat reviewer",
            )
        ).review
        == reviewed.review
    )
    assert len(AuditLog(project_root).read_entries()) == 1

    changed_command = DataQualityGateCommand(
        dataset_audit=_warning_dataset(include_extra_decoy=True),
        pharmacophore_import=imported,
        project_root=str(project_root),
        run_id="run-warning-review",
    )
    changed = build_data_quality_gate(changed_command)
    assert changed.input_digest != gate.input_digest
    assert changed.review is None
    assert changed.review_is_stale
    assert not changed.can_proceed
    with pytest.raises(ValueError, match="stale"):
        review_data_quality_warnings(
            DataQualityWarningReviewCommand(
                gate_command=changed_command,
                expected_input_digest=gate.input_digest,
                warning_ids=gate.warning_ids,
                reviewed_by="Reviewer",
            )
        )
    assert len(AuditLog(project_root).read_entries()) == 1


def test_unstructured_or_unrelated_review_records_never_authorize_gate(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    command = DataQualityGateCommand(
        dataset_audit=_warning_dataset(),
        project_root=str(project_root),
        run_id="run-warning-review",
    )
    gate = build_data_quality_gate(command)
    AuditLog(project_root).append(
        action_code="warning.reviewed",
        run_id="run-warning-review",
        warning_id=gate.warning_ids[0],
        summary=f"Fabricated-looking review for {gate.input_digest}",
    )
    AuditLog(project_root).mark_warning_set_reviewed(
        input_digest="0" * 64,
        warning_ids=gate.warning_ids,
        reviewed_by="Reviewer",
        run_id="unrelated-run",
    )

    rebuilt = build_data_quality_gate(command)

    assert not rebuilt.can_proceed
    assert rebuilt.review is None
    assert not rebuilt.review_is_stale


def test_gate_requires_context_and_review_command_cannot_override_it() -> None:
    with pytest.raises(Exception):
        DataQualityGateCommand.model_validate({"dataset_audit": _warning_dataset()})
    assert "project_root" not in DataQualityWarningReviewCommand.model_fields
    assert "run_id" not in DataQualityWarningReviewCommand.model_fields


def test_warning_review_rejects_unknown_ids_and_append_failure_never_unlocks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    gate_command = _gate_command(tmp_path, run_id="run-failure", dataset_audit=_warning_dataset())
    gate = build_data_quality_gate(gate_command)
    common: dict[str, Any] = {
        "gate_command": gate_command,
        "expected_input_digest": gate.input_digest,
        "reviewed_by": "Reviewer",
    }
    with pytest.raises(ValueError, match="unknown"):
        review_data_quality_warnings(
            DataQualityWarningReviewCommand(warning_ids=("not-a-warning",), **common)
        )

    class _FailingAudit:
        def __init__(self, _root: Path) -> None:
            pass

        def warning_set_review_state(self, **_kwargs: object):
            return None, False

        def mark_warning_set_reviewed(self, **_kwargs: object) -> None:
            raise OSError("disk full")

    monkeypatch.setattr("pharmvalidate.application.data_quality.AuditLog", _FailingAudit)
    with pytest.raises(OSError, match="disk full"):
        review_data_quality_warnings(
            DataQualityWarningReviewCommand(warning_ids=gate.warning_ids, **common)
        )
    assert not gate.can_proceed and gate.review is None


def test_generic_import_requires_explicit_direction_and_keeps_no_hit_separate_from_missing(
    tmp_path: Path,
) -> None:
    result = _generic_import(tmp_path)

    assert result.provenance.adapter_name == "generic_csv"
    assert result.provenance.score_direction is ScoreDirection.HIGHER_IS_BETTER
    states = [item.result_state for item in result.observations]
    assert states == [ResultState.VALID_SCORE, ResultState.NO_HIT, ResultState.MISSING_FAILED]
    payload = GenericPharmacophoreImportCommand(
        source_path=str(tmp_path / "results.csv"),
        mapping=_mapping(),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    ).model_dump(mode="json")
    payload["score_direction"] = None
    with pytest.raises(Exception):
        GenericPharmacophoreImportCommand.model_validate(payload)


def test_application_boundary_supports_mapped_generic_xlsx(tmp_path: Path) -> None:
    source = tmp_path / "results.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Results"
    sheet.append(["Molecule", "Class", "Fit", "State"])
    sheet.append(["MOL-1", "active", 1.2, "valid_score"])
    sheet.append(["MOL-2", "decoy", None, "no_hit"])
    workbook.save(source)

    outcome = WorkflowService().import_generic_pharmacophore(
        GenericPharmacophoreImportCommand(
            source_path=str(source),
            mapping=_mapping(),
            score_direction=ScoreDirection.LOWER_IS_BETTER,
            sheet_name="Results",
        )
    )

    assert outcome.result.provenance.adapter_name == "generic_xlsx"
    assert outcome.result.provenance.sheet_name == "Results"
    assert outcome.result.provenance.score_direction is ScoreDirection.LOWER_IS_BETTER
    assert [item.result_state for item in outcome.result.observations] == [
        ResultState.VALID_SCORE,
        ResultState.NO_HIT,
    ]


def test_crossminer_gui_uses_recognized_direction_and_preserves_source_rows(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    source = tmp_path / "crossminer.csv"
    source.write_text(
        "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,Result_State\n"
        "MOL-1,MS-1,ST-1,CF-1,active,8.2,valid_score\n"
        "MOL-2,,,,decoy,,no_hit\n"
        "MOL-3,,,,decoy,,missing_failed\n",
        encoding="utf-8",
    )
    widget = PharmacophoreResultsModule(service=WorkflowService())
    widget.show()

    assert widget.import_crossminer(source, "Fit")
    assert "higher is better" in _label(widget, "pharmacophoreScoreDirection").text().lower()
    outcome = widget.import_outcome
    assert outcome is not None
    assert outcome.result.provenance.adapter_name == "crossminer"
    table = _table(widget, "pharmacophoreResultRows")
    assert [_cell_text(table, row, 0) for row in range(table.rowCount())] == ["2", "3", "4"]
    assert [_cell_text(table, row, 4) for row in range(table.rowCount())] == [
        "VALID_SCORE",
        "NO_HIT",
        "MISSING_FAILED",
    ]
    _dispose(widget, qapp)


def test_invalid_import_row_is_visible_and_critical_at_the_gate(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    source = tmp_path / "invalid.csv"
    source.write_text(
        "Molecule,Class,Fit,State\nMOL-bad,active,not-a-number,valid_score\n",
        encoding="utf-8",
    )
    service = WorkflowService()
    outcome = service.import_generic_pharmacophore(
        GenericPharmacophoreImportCommand(
            source_path=str(source),
            mapping=_mapping(),
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
        )
    )
    widget = PharmacophoreResultsModule(service=service)
    widget.show()

    assert widget.import_generic(source, _mapping(), ScoreDirection.HIGHER_IS_BETTER)
    table = _table(widget, "pharmacophoreResultRows")
    assert _cell_text(table, 0, 0) == "2"
    assert _cell_text(table, 0, 4) == "INVALID"
    assert _cell_text(table, 0, 5) == "INVALID_SCORE"
    gate = build_data_quality_gate(_gate_command(tmp_path, pharmacophore_import=outcome.result))
    assert not gate.can_proceed
    assert gate.error_count == 1
    _dispose(widget, qapp)


def test_gate_snapshot_rejects_forged_readiness_and_malformed_evidence(
    tmp_path: Path,
) -> None:
    gate = build_data_quality_gate(_gate_command(tmp_path, dataset_audit=_critical_dataset()))
    payload = gate.model_dump(mode="json")
    payload["can_proceed"] = True
    with pytest.raises(Exception):
        type(gate).model_validate(payload)

    warning_gate = build_data_quality_gate(
        _gate_command(tmp_path, dataset_audit=_warning_dataset())
    )
    payload = warning_gate.model_dump(mode="json")
    payload["input_digest"] = "not-a-digest"
    with pytest.raises(Exception):
        type(warning_gate).model_validate(payload)


def test_gate_rejects_a_fabricated_review_without_audit_evidence(tmp_path: Path) -> None:
    gate = build_data_quality_gate(_gate_command(tmp_path, dataset_audit=_warning_dataset()))
    fabricated = DataQualityWarningReview(
        input_digest=gate.input_digest,
        warning_ids=gate.warning_ids,
        reviewed_by="Fabricated reviewer",
        run_id="fabricated-run",
    )

    with pytest.raises(Exception):
        DataQualityGateCommand(
            dataset_audit=_warning_dataset(),
            project_root=str(tmp_path),
            run_id="fabricated-run",
            review=fabricated,  # type: ignore[call-arg]
        )


def test_review_command_carries_typed_evidence_not_a_public_snapshot() -> None:
    assert "snapshot" not in DataQualityWarningReviewCommand.model_fields
    assert "gate_command" in DataQualityWarningReviewCommand.model_fields
    assert "expected_input_digest" in DataQualityWarningReviewCommand.model_fields


def test_dataset_gui_renders_audit_funnel_gate_and_review_status(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    widget = DatasetValidationModule(service=WorkflowService())
    widget.show()

    assert widget.show_dataset_audit(_critical_dataset())
    assert _label(widget, "datasetActiveCount").text() == "Active: 2"
    assert _label(widget, "datasetDuplicateCount").text() == "Duplicate rows: 2"
    assert _table(widget, "datasetAuditRows").rowCount() == 4
    assert _table(widget, "datasetAuditIssues").rowCount() == len(_critical_dataset().issues)
    assert widget.show_active_selection(_active_selection())
    assert _label(widget, "activeSelectionFunnel").text() == "4 → 3 → 2 → 1"
    assert _table(widget, "activeSelectionTrace").rowCount() == 4

    gate = widget.show_data_quality_gate(
        _gate_command(tmp_path, run_id="gui-review", dataset_audit=_warning_dataset())
    )
    assert gate is not None and not gate.can_proceed
    assert "review" in _label(widget, "dataQualityGateStatus").text().lower()
    assert "UNEXPECTED_CLASS_RATIO" in _label(widget, "dataQualityGateWarnings").text()
    button = widget.findChild(QPushButton, "dataQualityReviewWarningsButton")
    assert button is not None and button.isEnabled()
    requests: list[bool] = []
    widget.warning_review_requested.connect(lambda: requests.append(True))
    button.click()
    assert requests == [True]
    assert widget.review_gate_warnings(
        reviewed_by="Adriano Marques Gonçalves (UNIARA)",
    )
    assert "ready" in _label(widget, "dataQualityGateStatus").text().lower()
    assert not button.isEnabled()
    rebuilt = widget.show_data_quality_gate(
        _gate_command(tmp_path, run_id="gui-review", dataset_audit=_warning_dataset())
    )
    assert rebuilt is not None and rebuilt.can_proceed
    other_run = widget.show_data_quality_gate(
        _gate_command(tmp_path, run_id="other-run", dataset_audit=_warning_dataset())
    )
    assert other_run is not None and not other_run.can_proceed
    _dispose(widget, qapp)


def test_decoy_gui_displays_full_statistics_issues_and_candidate_trace(qapp: QApplication) -> None:
    audit, selection = _decoy_results()
    widget = DecoyAuditModule(service=WorkflowService())
    widget.show()

    assert widget.show_results(audit, selection)
    table = _table(widget, "decoyDistributionTable")
    assert table.rowCount() == 8
    assert table.columnCount() == 20
    assert _label(widget, "decoyAuditCounts").text().startswith("Actives: 2; decoys: 2")
    trace = _table(widget, "decoySelectionTrace")
    assert trace.rowCount() == 2
    assert {_cell_text(trace, row, 1) for row in range(trace.rowCount())} == {
        "d-oxygen",
        "d-nitrogen",
    }
    assert {_cell_text(trace, row, 3) for row in range(trace.rowCount())} == {
        "a-oxygen",
        "a-nitrogen",
    }
    _dispose(widget, qapp)


def test_pharmacophore_gui_imports_generic_results_with_visible_explicit_semantics(
    qapp: QApplication,
    tmp_path: Path,
) -> None:
    source = tmp_path / "results.csv"
    _write_generic_results(source)
    widget = PharmacophoreResultsModule(service=WorkflowService())
    widget.show()

    generic_button = widget.findChild(QPushButton, "pharmacophoreImportGenericButton")
    assert generic_button is not None
    requests: list[bool] = []
    widget.generic_source_requested.connect(lambda: requests.append(True))
    generic_button.click()
    assert requests == [True]

    assert widget.import_generic(source, _mapping(), ScoreDirection.HIGHER_IS_BETTER)
    assert "higher is better" in _label(widget, "pharmacophoreScoreDirection").text().lower()
    assert _label(widget, "pharmacophoreImportCounts").text() == (
        "Rows: 3; valid scores: 1; no-hit: 1; missing/failed: 1; issues: 0"
    )
    table = _table(widget, "pharmacophoreResultRows")
    assert [_cell_text(table, row, 4) for row in range(table.rowCount())] == [
        "VALID_SCORE",
        "NO_HIT",
        "MISSING_FAILED",
    ]
    assert [_cell_text(table, row, 0) for row in range(table.rowCount())] == ["2", "3", "4"]
    _dispose(widget, qapp)


def test_gui_modules_do_not_bypass_application_boundary() -> None:
    forbidden = {
        "pharmvalidate.adapters",
        "pharmvalidate.datasets",
        "pharmvalidate.validation",
        "pharmvalidate.projects",
    }
    root = Path("src/pharmvalidate/gui/modules")
    for name in ("datasets.py", "decoys.py", "pharmacophore_results.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        } | {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert not any(
            module == blocked or module.startswith(blocked + ".")
            for module in imported
            for blocked in forbidden
        )


def _label(widget, object_name: str) -> QLabel:
    label = widget.findChild(QLabel, object_name)
    assert label is not None
    return label


def _table(widget, object_name: str) -> QTableWidget:
    table = widget.findChild(QTableWidget, object_name)
    assert table is not None
    return table


def _cell_text(table: QTableWidget, row: int, column: int) -> str:
    item = table.item(row, column)
    assert item is not None
    return item.text()


def _dispose(widget, qapp: QApplication) -> None:
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
