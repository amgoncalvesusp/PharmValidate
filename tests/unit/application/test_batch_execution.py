from pathlib import Path

import pytest

from pharmvalidate.application.batch import run_batch_command, run_recipe_command
from pharmvalidate.application.commands import BatchRunCommand, RunRecipeCommand
from pharmvalidate.application.validation_run import reopen_validation_run
from pharmvalidate.projects import AnalysisRecipe, ProjectStore, save_recipe

SOURCE = (
    "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,Result_State\n"
    "A1,A1-m,A1-s,A1-c,active,4,valid_score\n"
    "A2,A2-m,A2-s,A2-c,active,2,valid_score\n"
    "D1,D1-m,D1-s,D1-c,decoy,3,valid_score\n"
    "D2,D2-m,D2-s,D2-c,decoy,1,valid_score\n"
)


def _command(tmp_path: Path, *, config=None, modules=None) -> RunRecipeCommand:
    recipe = AnalysisRecipe(
        name="Executable validation",
        module_ids=modules or ("pharmacophore.import", "validation.roc", "reporting.report"),
        config=config
        or {
            "import": {"adapter": "crossminer", "score_field": "Fit"},
            "validation": {"bootstrap_replicates": 20},
            "report": {"formats": ["html", "workbook", "methods"]},
        },
    )
    save_recipe(tmp_path / "recipe.json", recipe)
    (tmp_path / "input.csv").write_text(SOURCE, encoding="utf-8")
    return RunRecipeCommand(
        recipe_path=str(tmp_path / "recipe.json"),
        input_root=str(tmp_path / "input.csv"),
        output_root=str(tmp_path / "output"),
    )


def test_recipe_executes_persists_reopens_and_exports_scientific_results(tmp_path: Path):
    result = run_recipe_command(_command(tmp_path))
    root = Path(result.project_root)
    restored = reopen_validation_run(root, result.run_id)
    assert restored.auc_interval is not None
    assert restored.workspace_command.robustness_result is not None
    assert restored.auc_interval.auc == pytest.approx(0.75)
    assert restored.workspace_command.robustness_result.replicates == 20
    provenance = restored.workspace_command.input_data.samples[
        0
    ].source_result.selected_source_provenance
    assert provenance.source_path == "inputs/source.csv"
    assert (root / provenance.source_path).is_file()
    assert len(ProjectStore.open(root).manifest.run_ids) == 1
    for kind in ("html", "workbook", "methods"):
        assert (root / result.artifact_locators[kind]).is_file()
    assert "0.75" in (root / result.artifact_locators["html"]).read_text(encoding="utf-8")
    assert '"action_code":"recipe.completed"' in (root / "audit.ndjson").read_text().replace(
        " ", ""
    )


def test_batch_invalid_scientific_data_fails_without_publishing_success(tmp_path: Path):
    command = _command(tmp_path)
    Path(command.input_root).write_text("Molecule_ID,Fit\na,1\n", encoding="utf-8")
    result = run_batch_command(BatchRunCommand(**command.model_dump()))
    assert result.success_count == 0
    assert result.failure_count == 1
    assert result.datasets[0].status == "failed"
    assert not tuple(Path(command.output_root).glob("*/project.json"))


@pytest.mark.parametrize("modules", [("chemistry.convert",), ("datasets.audit",)])
def test_unimplemented_recipe_steps_fail_explicitly(tmp_path: Path, modules):
    command = _command(tmp_path, modules=modules)
    with pytest.raises(ValueError, match="[Uu]nsupported.*execution"):
        run_recipe_command(command)


def test_unknown_scientific_options_are_never_silently_ignored(tmp_path: Path):
    command = _command(
        tmp_path, config={"import": {"adapter": "crossminer", "score_field": "Fit"}, "unknown": 1}
    )
    with pytest.raises(ValueError, match="[Uu]nknown|[Ee]xtra"):
        run_recipe_command(command)


def test_generic_recipe_uses_confirmed_mapping_and_explicit_direction(tmp_path: Path):
    command = _command(
        tmp_path,
        modules=("datasets.import", "validation.roc"),
        config={
            "import": {
                "adapter": "generic",
                "score_direction": "lower_is_better",
                "mapping": {
                    "molecule_id": "Molecule_ID",
                    "experimental_class": "Class",
                    "score": "Fit",
                    "class_mapping_confirmed": True,
                    "result_state": "Result_State",
                },
            },
            "validation": {"bootstrap_replicates": 20},
        },
    )
    result = run_recipe_command(command)
    restored = reopen_validation_run(Path(result.project_root), result.run_id)
    assert restored.auc_interval is not None
    assert restored.auc_interval.auc == pytest.approx(0.25)


def test_unavailable_requested_report_does_not_publish_partial_success(tmp_path: Path):
    command = _command(tmp_path)
    # Ranking works with one member per class, but DeLong report evidence is unavailable.
    Path(command.input_root).write_text(
        SOURCE.splitlines()[0]
        + "\n"
        + SOURCE.splitlines()[1]
        + "\n"
        + SOURCE.splitlines()[3]
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="Report|report"):
        run_recipe_command(command)
    assert not tuple(Path(command.output_root).iterdir())


def test_csv_recipe_rejects_worksheet_selection_instead_of_ignoring_it(tmp_path: Path):
    command = _command(
        tmp_path,
        modules=("datasets.import", "validation.roc"),
        config={
            "import": {"adapter": "crossminer", "score_field": "Fit", "sheet_name": "Other"},
        },
    )
    with pytest.raises(ValueError, match="CSV.*worksheet"):
        run_recipe_command(command)
