from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from openpyxl import Workbook

import pharmvalidate.application.batch as batch_module
from pharmvalidate.application.batch import portable_dataset_id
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

_VALID_SOURCE = (
    "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,Result_State\n"
    "A1,A1-m,A1-s,A1-c,active,4,valid_score\n"
    "A2,A2-m,A2-s,A2-c,active,2,valid_score\n"
    "D1,D1-m,D1-s,D1-c,decoy,3,valid_score\n"
    "D2,D2-m,D2-s,D2-c,decoy,1,valid_score\n"
)


def _write_recipe(path: Path) -> Path:
    recipe = AnalysisRecipe(
        name="ROC validation recipe",
        module_ids=("datasets.import", "validation.roc"),
        config={
            "import": {"adapter": "crossminer", "score_field": "Fit"},
            "validation": {"bootstrap_replicates": 20},
        },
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
    (input_root / "first.csv").write_text(_VALID_SOURCE, encoding="utf-8")
    (input_root / "second.csv").write_text("Molecule_ID,Fit\nmol-2,2.0\n", encoding="utf-8")

    with pytest.raises(ValueError, match="exactly one supported input file"):
        run_recipe(
            RunRecipeCommand(
                recipe_path=str(recipe_path),
                input_root=str(input_root),
                output_root=str(tmp_path / "results"),
            )
        )


def test_run_recipe_executes_and_saves_project_store_and_artifacts(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text(_VALID_SOURCE, encoding="utf-8")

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
    assert (project_root / "inputs" / "source.csv").is_file()
    assert (project_root / Path(*WORKFLOW_PLAN_LOCATOR.split("/"))).is_file()
    assert (project_root / result.artifact_locators["recipe"]).is_file()
    assert store.manifest.artifacts[0].locator == result.artifact_locators["input"]


def test_run_batch_records_failure_records_and_respects_fail_fast(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    (input_root / "00-bad.txt").write_text("bad", encoding="utf-8")
    (input_root / "10-good.csv").write_text(_VALID_SOURCE, encoding="utf-8")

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
    failed = next(item for item in tolerant.datasets if item.status == "failed")
    completed = next(item for item in tolerant.datasets if item.status == "completed")
    assert Path(failed.failure_record or "").is_file()
    assert (Path(completed.project_root or "") / "project.json").is_file()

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
    input_path.write_text(_VALID_SOURCE, encoding="utf-8")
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


def test_failure_record_sanitizes_bounded_untrusted_messages(monkeypatch, tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text("data", encoding="utf-8")

    def _fail_scaffold(*_args, **_kwargs):
        raise ValueError("bad\nmessage\x00" + "x" * 2_000)

    monkeypatch.setattr(batch_module, "_scaffold_recipe_run", _fail_scaffold)
    result = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_path),
            output_root=str(tmp_path / "results"),
        )
    )
    payload = json.loads(Path(result.datasets[0].failure_record or "").read_text("utf-8"))

    assert "\n" not in payload["message"]
    assert "\x00" not in payload["message"]
    assert len(payload["message"]) == 1_000


def test_run_recipe_refuses_to_overwrite_existing_dataset_directory(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text(_VALID_SOURCE, encoding="utf-8")
    dataset_id = portable_dataset_id(input_path)
    existing_root = tmp_path / "results" / dataset_id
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
    assert not any(
        path.name.startswith(f".{dataset_id}-") for path in (tmp_path / "results").iterdir()
    )


def test_portable_dataset_ids_use_full_filename_and_reserved_safe_paths() -> None:
    csv_id = portable_dataset_id(Path("same.csv"))
    xlsx_id = portable_dataset_id(Path("same.xlsx"))

    assert csv_id != xlsx_id
    assert csv_id == portable_dataset_id(Path("same.csv"))
    assert portable_dataset_id(Path("CAFÉ.csv")) == portable_dataset_id(Path("café.csv"))
    assert portable_dataset_id(Path("café.csv")) == portable_dataset_id(
        Path("cafe\N{COMBINING ACUTE ACCENT}.csv")
    )
    assert portable_dataset_id(Path("CON.csv")).casefold().split(".")[0] not in {
        "con",
        "nul",
        "prn",
    }
    assert all(
        character.isascii() and (character.isalnum() or character == "-") for character in csv_id
    )


def test_batch_isolates_duplicate_stems_and_uses_fixed_input_locators(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    (input_root / "same.csv").write_text(_VALID_SOURCE, encoding="utf-8")
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    for line in _VALID_SOURCE.splitlines():
        sheet.append(line.split(","))
    workbook.save(input_root / "same.xlsx")
    workbook.close()

    result = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_root),
            output_root=str(tmp_path / "results"),
        )
    )

    assert result.success_count == 2
    assert len({item.dataset_id for item in result.datasets}) == 2
    roots = [Path(item.project_root or "") for item in result.datasets]
    assert len({root.name.casefold() for root in roots}) == 2
    for root in roots:
        manifest = ProjectStore.open(root).manifest
        locator = next(item.locator for item in manifest.artifacts if item.kind == "input_dataset")
        assert locator in {"inputs/source.csv", "inputs/source.xlsx"}
        assert (root / Path(*locator.split("/"))).is_file()


def test_batch_failure_never_writes_inside_existing_successful_project(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_path = tmp_path / "screen.csv"
    input_path.write_text(_VALID_SOURCE, encoding="utf-8")
    output_root = tmp_path / "results"
    first = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_path),
            output_root=str(output_root),
        )
    )
    project_root = Path(first.datasets[0].project_root or "")
    manifest_before = (project_root / "project.json").read_bytes()

    second = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_path),
            output_root=str(output_root),
        )
    )

    failure_path = Path(second.datasets[0].failure_record or "")
    assert second.failure_count == 1
    assert failure_path.parent != project_root
    assert project_root not in failure_path.parents
    assert (project_root / "project.json").read_bytes() == manifest_before
    assert not (project_root / FAILURE_RECORD_FILENAME).exists()


@pytest.mark.parametrize(
    ("field", "value"),
    (("max_datasets", 0), ("max_datasets", -1), ("max_input_bytes", 0)),
)
def test_recipe_and_batch_limits_must_be_positive(field: str, value: int) -> None:
    payload = {
        "recipe_path": "recipe.json",
        "input_root": "inputs",
        "output_root": "results",
        field: value,
    }

    with pytest.raises(ValueError, match="positive integer"):
        RunRecipeCommand(**payload)
    with pytest.raises(ValueError, match="positive integer"):
        BatchRunCommand(**payload)


def test_batch_enforces_dataset_and_input_byte_limits_before_publication(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    (input_root / "one.csv").write_bytes(b"12345")
    (input_root / "two.csv").write_bytes(b"12")

    with pytest.raises(ValueError, match="max_datasets"):
        run_batch(
            BatchRunCommand(
                recipe_path=str(recipe_path),
                input_root=str(input_root),
                output_root=str(tmp_path / "count-results"),
                max_datasets=1,
            )
        )

    result = run_batch(
        BatchRunCommand(
            recipe_path=str(recipe_path),
            input_root=str(input_root / "one.csv"),
            output_root=str(tmp_path / "size-results"),
            max_input_bytes=4,
        )
    )
    assert result.failure_count == 1
    assert not any((tmp_path / "size-results").glob("*/project.json"))


def test_run_recipe_rejects_symlink_input_root(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    real_root = tmp_path / "real"
    real_root.mkdir()
    (real_root / "screen.csv").write_text(_VALID_SOURCE, encoding="utf-8")
    link_root = tmp_path / "linked"
    try:
        link_root.symlink_to(real_root, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")

    with pytest.raises(ValueError, match="symlink|reparse"):
        run_recipe(
            RunRecipeCommand(
                recipe_path=str(recipe_path),
                input_root=str(link_root),
                output_root=str(tmp_path / "results"),
            )
        )


def test_batch_rejects_symlink_member(tmp_path: Path) -> None:
    recipe_path = _write_recipe(tmp_path / "recipe.json")
    outside = tmp_path / "outside.csv"
    outside.write_text(_VALID_SOURCE, encoding="utf-8")
    input_root = tmp_path / "datasets"
    input_root.mkdir()
    linked = input_root / "linked.csv"
    try:
        linked.symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")

    with pytest.raises(ValueError, match="symlink|reparse"):
        run_batch(
            BatchRunCommand(
                recipe_path=str(recipe_path),
                input_root=str(input_root),
                output_root=str(tmp_path / "results"),
            )
        )


def test_input_metadata_rejects_windows_reparse_points(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "screen.csv"
    source.write_text("data", encoding="utf-8")
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    metadata = cast(
        os.stat_result,
        SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=reparse_flag),
    )
    monkeypatch.setattr(Path, "stat", lambda *_args, **_kwargs: metadata)

    with pytest.raises(ValueError, match="symlink or reparse point"):
        batch_module._safe_metadata(source, "Input root")
