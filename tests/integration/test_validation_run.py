from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import cast

import pytest
from openpyxl import load_workbook

from pharmvalidate.adapters import CrossMinerAdapter
from pharmvalidate.application.project_lifecycle import (
    ProjectLifecycleService,
    ReportExportCommand,
    ReportExportInputs,
    ReportExportKind,
    ReportExportService,
)
from pharmvalidate.application.validation_run import (
    ValidationRunPolicy,
    execute_validation_run,
    reopen_validation_run,
)
from pharmvalidate.domain import ColumnMapping, ScoreDirection
from pharmvalidate.validation.collapse import AggregationPolicy, AggregationUnit


def _import(tmp_path: Path, *, extra: str = ""):
    source = tmp_path / "scores.csv"
    source.write_text(
        "Molecule_ID,Class,Fit,Result_State\n"
        "A1,active,4,valid_score\nA2,active,2,valid_score\n"
        "D1,decoy,3,valid_score\nD2,decoy,1,valid_score\n" + extra,
        encoding="utf-8",
    )
    return CrossMinerAdapter(
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        mapping=ColumnMapping(
            molecule_id="Molecule_ID",
            experimental_class="Class",
            score="Fit",
            result_state="Result_State",
        ),
    ).read(source)


def _project(tmp_path: Path):
    return ProjectLifecycleService().create_project(tmp_path / "project", name="Known AUC")


def test_import_calculate_persist_reopen_and_export_real_evidence(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = execute_validation_run(
        project.root,
        _import(tmp_path),
        aggregation_policy=AggregationPolicy(),
        scoring_policy=ValidationRunPolicy(bootstrap_replicates=20),
    )
    assert result.workspace_command.roc_result is not None
    assert result.report is not None
    assert result.workspace_command.roc_result.requested_direction_auc == 0.75
    assert result.workspace_command.input_data.sample_count == 4
    assert result.report.roc_auc_ci.point_estimate == 0.75
    assert result.report_binding.project_id == project.manifest.metadata.project_id
    restored = reopen_validation_run(project.root, result.run_id)
    assert restored.workspace_command == result.workspace_command
    assert restored.report == result.report
    assert restored.methods == result.methods
    assert restored.plot_specification == result.plot_specification
    assert restored.workbook == result.workbook
    exports = ReportExportService(
        ReportExportInputs(
            project.manifest.metadata.project_id,
            result.run_id,
            restored.report,
            restored.workbook,
            restored.methods,
        )
    )
    for kind, name in (
        ("workbook", "analysis.xlsx"),
        ("html", "report.html"),
        ("methods", "methods.md"),
    ):
        exports.export(
            ReportExportCommand(
                project_id=project.manifest.metadata.project_id,
                run_id=result.run_id,
                kind=cast(ReportExportKind, kind),
                destination=tmp_path / name,
            )
        )
        assert (tmp_path / name).stat().st_size > 0
    workbook = load_workbook(tmp_path / "analysis.xlsx", read_only=True)
    assert "ROC_Points" in workbook.sheetnames
    workbook.close()


def test_new_run_does_not_change_old_artifact_and_tampering_is_rejected(tmp_path: Path) -> None:
    project = _project(tmp_path)
    imported = _import(tmp_path)
    first = execute_validation_run(
        project.root,
        imported,
        aggregation_policy=AggregationPolicy(),
        scoring_policy=ValidationRunPolicy(bootstrap_replicates=20),
    )
    ref = next(item for item in first.session.manifest.artifacts if item.run_id == first.run_id)
    artifact = project.root / ref.locator
    original = artifact.read_bytes()
    second = execute_validation_run(
        project.root,
        imported,
        aggregation_policy=AggregationPolicy(),
        scoring_policy=ValidationRunPolicy(bootstrap_replicates=20),
    )
    assert first.run_id != second.run_id
    assert artifact.read_bytes() == original
    assert (
        reopen_validation_run(project.root, first.run_id).workspace_command
        == first.workspace_command
    )
    artifact.write_bytes(original + b" ")
    assert sha256(artifact.read_bytes()).hexdigest() != sha256(original).hexdigest()
    with pytest.raises(ValueError, match="integrity"):
        reopen_validation_run(project.root, first.run_id)


def test_no_hit_remains_binary_and_missing_failure_is_never_silently_dropped(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    imported = _import(tmp_path, extra="D3,decoy,,no_hit\nD4,decoy,,missing_failed\n")
    result = execute_validation_run(project.root, imported, aggregation_policy=AggregationPolicy())
    assert result.workspace_command.input_data.sample_count == 6
    assert result.workspace_command.roc_result is None
    assert result.workspace_command.classification_result is not None
    assert result.workspace_command.classification_result.excluded_missing_failed_ids == ("D4",)
    assert result.report is None
    assert result.limitations
    assert reopen_validation_run(project.root).workspace_command == result.workspace_command


def test_import_issues_and_microspecies_are_rejected_before_persisting(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with pytest.raises(ValueError, match="issues"):
        execute_validation_run(
            project.root,
            _import(tmp_path, extra="BAD,active,garbage,valid_score\n"),
            aggregation_policy=AggregationPolicy(),
        )
    with pytest.raises(ValueError, match="parent"):
        execute_validation_run(
            project.root,
            _import(tmp_path),
            aggregation_policy=AggregationPolicy(analysis_unit=AggregationUnit.MICROSPECIES),
        )
    assert ProjectLifecycleService().open_project(project.root).manifest.run_ids == ()


def test_existing_crossminer_fixture_retains_all_collapsed_source_rows(tmp_path: Path) -> None:
    from pharmvalidate.adapters import CrossMinerScoreField
    from pharmvalidate.domain.validation import ValidationInput
    from pharmvalidate.validation.collapse import collapse_to_parent

    fixture = Path(__file__).parents[1] / "fixtures/crossminer/project_generated_fit_results.csv"
    imported = CrossMinerAdapter(score_field=CrossMinerScoreField.FIT).read(fixture)
    input_data = ValidationInput.from_parent_results(
        collapse_to_parent(imported.observations, AggregationPolicy())
    )
    project = _project(tmp_path)
    result = execute_validation_run(
        project.root, input_data, aggregation_policy=AggregationPolicy()
    )
    assert result.workspace_command.input_data.sample_count == 2
    assert (
        sum(
            sample.source_result.observation_count
            for sample in result.workspace_command.input_data.samples
        )
        == 3
    )
    assert result.workspace_command.roc_result is None
    assert result.report is None
    assert result.methods.roc is None
    assert reopen_validation_run(project.root).workspace_command.input_data == input_data


def test_concurrent_manifest_change_is_preserved(tmp_path: Path, monkeypatch) -> None:
    import pharmvalidate.application.validation_run as module
    from pharmvalidate.projects import ProjectStore

    project = _project(tmp_path)
    calculate = module._calculate

    def calculation_with_concurrent_save(*args):
        evidence = calculate(*args)
        store = ProjectStore.open(project.root)
        store.save(store.manifest.model_copy(update={"settings": {"other_work": "preserved"}}))
        return evidence

    monkeypatch.setattr(module, "_calculate", calculation_with_concurrent_save)
    with pytest.raises(ValueError, match="Project changed"):
        execute_validation_run(
            project.root,
            _import(tmp_path),
            aggregation_policy=AggregationPolicy(),
            scoring_policy=ValidationRunPolicy(bootstrap_replicates=2),
        )
    assert ProjectStore.open(project.root).manifest.settings["other_work"] == "preserved"
    assert ProjectStore.open(project.root).manifest.run_ids == ()


def test_run_identity_cannot_be_rebound_to_another_project(tmp_path: Path) -> None:
    from uuid import uuid4

    from pharmvalidate.projects import ProjectStore

    project = _project(tmp_path)
    result = execute_validation_run(
        project.root,
        _import(tmp_path),
        aggregation_policy=AggregationPolicy(),
        scoring_policy=ValidationRunPolicy(bootstrap_replicates=2),
    )
    store = ProjectStore.open(project.root)
    changed = store.manifest.metadata.model_copy(update={"project_id": uuid4()})
    store.save(store.manifest.model_copy(update={"metadata": changed}))
    with pytest.raises(ValueError, match="another project"):
        reopen_validation_run(project.root, result.run_id)
