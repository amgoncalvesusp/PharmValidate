from __future__ import annotations

import json
from pathlib import Path

import pytest

from pharmvalidate.application.commands import (
    FAILURE_RECORD_FILENAME,
    WORKFLOW_PLAN_LOCATOR,
    BatchRunCommand,
    BuildWorkflowCommand,
    RunRecipeCommand,
    WorkflowModuleCommand,
    run_batch,
    run_build_workflow,
    run_recipe,
    run_workflow_module,
)
from pharmvalidate.application.services import WorkflowService
from pharmvalidate.application.workflows import (
    WorkflowDependencyError,
    build_workflow_for_modules,
    supported_input_suffixes_for_modules,
    supported_workflow_modules,
)
from pharmvalidate.projects import AnalysisRecipe, ProjectStore, load_recipe, save_recipe


def _write_recipe(path: Path) -> Path:
    recipe = AnalysisRecipe(
        name="ROC validation recipe",
        module_ids=("datasets.import", "validation.roc"),
        config={"scoring": {"direction": "higher_is_better"}},
    )
    save_recipe(path, recipe)
    assert load_recipe(path) == recipe
    return path


def test_run_build_workflow_and_module_planning_return_typed_plans() -> None:
    built = run_build_workflow(
        BuildWorkflowCommand(start="prepared_molecules", end="conformer_ensembles")
    )
    module = run_workflow_module(WorkflowModuleCommand(module_id="reporting.report"))

    assert built.plan.end == "conformer_ensembles"
    assert built.output_contracts == ("conformer_ensembles",)
    assert module.module_id == "reporting.report"
    assert module.plan.end == "report_artifact"


def test_workflow_module_registry_validates_supported_and_ordered_modules() -> None:
    plan = build_workflow_for_modules(("datasets.import", "validation.roc"))

    assert plan.start == "pharmacophore_results_table"
    assert plan.end == "roc_result"
    assert ".csv" in supported_input_suffixes_for_modules(("datasets.import",))
    assert "reporting.report" in supported_workflow_modules()
    with pytest.raises(ValueError, match="Unknown workflow module"):
        build_workflow_for_modules(("missing.module",))
    with pytest.raises(WorkflowDependencyError, match="No workflow path"):
        build_workflow_for_modules(("validation.roc", "datasets.import"))
    with pytest.raises(WorkflowDependencyError, match="does not accept filesystem batch inputs"):
        supported_input_suffixes_for_modules(("validation.roc",))


def test_run_recipe_requires_exactly_one_supported_input_file(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "inputs"
    input_root.mkdir()
    (input_root / "first.csv").write_text("Molecule_ID,Fit\nmol-1,1.0\n", encoding="utf-8")
    (input_root / "second.csv").write_text("Molecule_ID,Fit\nmol-2,2.0\n", encoding="utf-8")

    with pytest.raises(ValueError, match="exactly one supported input file"):
        run_recipe(
            RunRecipeCommand(
                recipe_path=str(recipe_path),
                input_root=str(input_root),
                output_root=str(tmp_path / "results"),
            )
        )


def test_run_recipe_scaffolds_project_store_and_artifacts(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text("Molecule_ID,Fit\nmol-1,1.0\n", encoding="utf-8")

    result = run_recipe(
        RunRecipeCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_path),
            output_root=str(tmp_path / "results"),
        )
    )

    project_root = Path(result.project_root)
    store = ProjectStore.open(project_root)

    assert result.status == "completed"
    assert result.dataset_name == "screen"
    assert result.output_contracts == ("roc_result",)
    assert store.manifest.metadata.inventor == "Adriano Marques Gonçalves"
    assert store.manifest.metadata.affiliation == "UNIARA"
    assert (project_root / "audit.ndjson").is_file()
    assert (project_root / "inputs" / "screen.csv").is_file()
    assert (project_root / Path(*WORKFLOW_PLAN_LOCATOR.split("/"))).is_file()
    assert (project_root / result.artifact_locators["recipe"]).is_file()
    assert store.manifest.artifacts[0].locator == result.artifact_locators["input"]


def test_run_batch_records_failure_records_and_respects_fail_fast(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    (input_root / "00-bad.txt").write_text("bad", encoding="utf-8")
    (input_root / "10-good.csv").write_text("Molecule_ID,Fit\nmol-1,1.0\n", encoding="utf-8")

    tolerant = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_root),
            output_root=str(tmp_path / "tolerant"),
        )
    )

    assert tolerant.dataset_count == 2
    assert tolerant.success_count == 1
    assert tolerant.failure_count == 1
    assert (tmp_path / "tolerant" / "00-bad" / FAILURE_RECORD_FILENAME).is_file()
    assert (tmp_path / "tolerant" / "10-good" / "project.json").is_file()

    fail_fast = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_root),
            output_root=str(tmp_path / "fail-fast"),
            fail_fast=True,
        )
    )

    assert fail_fast.dataset_count == 1
    assert fail_fast.failure_count == 1
    assert not (tmp_path / "fail-fast" / "10-good" / "project.json").exists()


def test_workflow_service_exposes_module_recipe_and_batch_operations(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text("Molecule_ID,Fit\nmol-1,1.0\n", encoding="utf-8")
    service = WorkflowService()

    plan = service.build_plan(BuildWorkflowCommand(start="roc_ready_table", end="roc_result"))
    module = service.plan_module(WorkflowModuleCommand(module_id="datasets.import"))
    single = service.run_recipe(
        RunRecipeCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_path),
            output_root=str(tmp_path / "single"),
        )
    )
    batch = service.run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_path),
            output_root=str(tmp_path / "batch"),
        )
    )

    assert plan.plan.end == "roc_result"
    assert module.plan.end == "pharmacophore_import_result"
    assert single.dataset_name == "screen"
    assert batch.success_count == 1
    assert batch.failure_count == 0


def test_failure_record_is_json_serializable(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    bad_path = input_root / "bad.txt"
    bad_path.write_text("bad", encoding="utf-8")

    result = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(bad_path),
            output_root=str(tmp_path / "results"),
        )
    )

    failure_path = Path(result.datasets[0].failure_record or "")
    payload = json.loads(failure_path.read_text(encoding="utf-8"))

    assert payload["status"] == "failed"
    assert payload["dataset_name"] == "bad"


def test_run_recipe_refuses_to_overwrite_existing_dataset_directory(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text("Molecule_ID,Fit\nmol-1,1.0\n", encoding="utf-8")
    existing_root = tmp_path / "results" / "screen"
    existing_root.mkdir(parents=True)
    marker = existing_root / "keep.txt"
    marker.write_text("preserve me", encoding="utf-8")

    with pytest.raises(Exception, match="already exists"):
        run_recipe(
            RunRecipeCommand(
                recipe_path=str(recipe_path),
                input_root=str(input_path),
                output_root=str(tmp_path / "results"),
            )
        )

    assert marker.read_text(encoding="utf-8") == "preserve me"
    assert not any(path.name.startswith(".screen-") for path in (tmp_path / "results").iterdir())
