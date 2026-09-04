from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field, field_validator

from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.projects import (
    AnalysisRecipe,
    ArtifactReference,
    AuditLog,
    ProjectManifest,
    ProjectMetadata,
    ProjectStore,
    load_recipe,
)

from .workflows import (
    WorkflowPlan,
    build_workflow,
    build_workflow_for_modules,
    supported_input_suffixes_for_modules,
)

RunStatus = Literal["completed"]
BatchDatasetStatus = Literal["completed", "failed"]
WORKFLOW_PLAN_LOCATOR = "artifacts/workflow-plan.json"
FAILURE_RECORD_FILENAME = "failure.json"
PROJECT_INVENTOR = "Adriano Marques Gonçalves"
PROJECT_AFFILIATION = "UNIARA"


class BuildWorkflowCommand(FrozenDomainModel):
    start: str
    end: str
    skipped_nodes: tuple[str, ...] = ()
    imported_nodes: tuple[str, ...] = ()


class BuildWorkflowResult(FrozenDomainModel):
    plan: WorkflowPlan
    output_contracts: tuple[str, ...]


class WorkflowModuleCommand(FrozenDomainModel):
    module_id: str

    @field_validator("module_id")
    @classmethod
    def _validate_module_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("module_id must not be empty.")
        return normalized


class WorkflowModuleResult(FrozenDomainModel):
    module_id: str
    plan: WorkflowPlan
    output_contracts: tuple[str, ...]


class RunRecipeCommand(FrozenDomainModel):
    recipe_path: str
    input_root: str
    output_root: str

    @field_validator("recipe_path", "input_root", "output_root")
    @classmethod
    def _validate_paths(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized


class RunRecipeResult(FrozenDomainModel):
    status: RunStatus = "completed"
    recipe_name: str
    module_ids: tuple[str, ...]
    dataset_name: str
    input_path: str
    project_root: str
    run_id: str
    plan: WorkflowPlan
    output_contracts: tuple[str, ...]
    artifact_locators: Mapping[str, str] = Field(default_factory=dict)


class BatchRunCommand(FrozenDomainModel):
    recipe_path: str
    input_root: str
    output_root: str
    fail_fast: bool = False

    @field_validator("recipe_path", "input_root", "output_root")
    @classmethod
    def _validate_paths(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized


class BatchDatasetResult(FrozenDomainModel):
    dataset_name: str
    input_path: str
    status: BatchDatasetStatus
    message: str
    project_root: str | None = None
    failure_record: str | None = None
    run_id: str | None = None


class BatchRunResult(FrozenDomainModel):
    recipe_name: str
    module_ids: tuple[str, ...]
    dataset_count: int
    success_count: int
    failure_count: int
    datasets: tuple[BatchDatasetResult, ...]


def run_build_workflow(command: BuildWorkflowCommand) -> BuildWorkflowResult:
    plan = build_workflow(
        command.start,
        command.end,
        skipped_nodes=command.skipped_nodes,
        imported_nodes=command.imported_nodes,
    )
    return BuildWorkflowResult(plan=plan, output_contracts=plan.output_contracts)


def run_workflow_module(command: WorkflowModuleCommand) -> WorkflowModuleResult:
    plan = build_workflow_for_modules((command.module_id,))
    return WorkflowModuleResult(
        module_id=command.module_id,
        plan=plan,
        output_contracts=plan.output_contracts,
    )


def run_recipe(command: RunRecipeCommand) -> RunRecipeResult:
    recipe, plan = _load_recipe_plan(command.recipe_path)
    suffixes = supported_input_suffixes_for_modules(recipe.module_ids)
    input_path = _resolve_single_input(command.input_root, suffixes)
    return _scaffold_recipe_run(
        recipe=recipe,
        plan=plan,
        input_path=input_path,
        output_root=Path(command.output_root).resolve(),
    )


def run_batch(command: BatchRunCommand) -> BatchRunResult:
    recipe, plan = _load_recipe_plan(command.recipe_path)
    output_root = Path(command.output_root).resolve()
    results: list[BatchDatasetResult] = []
    for input_path in _list_batch_inputs(command.input_root):
        try:
            run_result = _scaffold_recipe_run(
                recipe=recipe,
                plan=plan,
                input_path=input_path,
                output_root=output_root,
            )
        except Exception as exc:
            results.append(
                _write_failure_record(
                    output_root=output_root,
                    input_path=input_path,
                    message=str(exc),
                )
            )
            if command.fail_fast:
                break
            continue
        results.append(
            BatchDatasetResult(
                dataset_name=run_result.dataset_name,
                input_path=run_result.input_path,
                status="completed",
                message="workflow planned and project scaffolded",
                project_root=run_result.project_root,
                run_id=run_result.run_id,
            )
        )
    success_count = sum(item.status == "completed" for item in results)
    return BatchRunResult(
        recipe_name=recipe.name,
        module_ids=recipe.module_ids,
        dataset_count=len(results),
        success_count=success_count,
        failure_count=len(results) - success_count,
        datasets=tuple(results),
    )


def _load_recipe_plan(recipe_path: str) -> tuple[AnalysisRecipe, WorkflowPlan]:
    recipe = load_recipe(Path(recipe_path).resolve())
    return recipe, build_workflow_for_modules(recipe.module_ids)


def _resolve_single_input(input_root: str, suffixes: tuple[str, ...]) -> Path:
    source = Path(input_root).resolve()
    if source.is_file():
        return _require_supported_input(source, suffixes)
    if not source.is_dir():
        raise FileNotFoundError(f"Input root '{source}' does not exist.")
    matches = [
        item.resolve()
        for item in sorted(source.iterdir())
        if item.is_file() and item.suffix.lower() in suffixes
    ]
    if not matches:
        allowed = ", ".join(suffixes)
        raise FileNotFoundError(f"No supported input files found in '{source}' for {allowed}.")
    if len(matches) > 1:
        raise ValueError("run-recipe requires exactly one supported input file.")
    return _require_supported_input(matches[0], suffixes)


def _list_batch_inputs(input_root: str) -> tuple[Path, ...]:
    source = Path(input_root).resolve()
    if source.is_file():
        return (source,)
    if not source.is_dir():
        raise FileNotFoundError(f"Input root '{source}' does not exist.")
    files = tuple(item.resolve() for item in sorted(source.iterdir()) if item.is_file())
    if not files:
        raise FileNotFoundError(f"Input root '{source}' does not contain any files.")
    return files


def _require_supported_input(path: Path, suffixes: tuple[str, ...]) -> Path:
    if path.suffix.lower() not in suffixes:
        allowed = ", ".join(suffixes)
        raise ValueError(f"Input file '{path.name}' must use one of: {allowed}.")
    return path


def _scaffold_recipe_run(
    *,
    recipe: AnalysisRecipe,
    plan: WorkflowPlan,
    input_path: Path,
    output_root: Path,
) -> RunRecipeResult:
    _require_supported_input(input_path, supported_input_suffixes_for_modules(recipe.module_ids))
    dataset_name = _dataset_name(input_path)
    project_root = output_root / dataset_name
    staging_root = _create_staging_root(output_root, dataset_name)
    run_id = f"cli-run-{uuid4()}"
    try:
        input_locator = _copy_into_project(input_path, staging_root, "inputs")
        recipe_locator = _write_recipe_copy(recipe, staging_root)
        plan_locator = _write_workflow_plan(plan, staging_root)
        manifest = _build_manifest(
            recipe=recipe,
            plan=plan,
            dataset_name=dataset_name,
            run_id=run_id,
            input_locator=input_locator,
            recipe_locator=recipe_locator,
            plan_locator=plan_locator,
        )
        ProjectStore.create(staging_root, manifest)
        AuditLog(staging_root).append(
            action_code="recipe.planned",
            run_id=run_id,
            summary=f"Planned workflow for dataset '{dataset_name}'.",
            related_artifact=plan_locator,
        )
        _publish_staged_project(staging_root, project_root)
        store = ProjectStore.open(project_root)
    except Exception:
        _remove_tree(staging_root)
        raise
    return RunRecipeResult(
        recipe_name=recipe.name,
        module_ids=recipe.module_ids,
        dataset_name=dataset_name,
        input_path=str(input_path),
        project_root=str(store.root),
        run_id=run_id,
        plan=plan,
        output_contracts=plan.output_contracts,
        artifact_locators={
            "input": input_locator,
            "recipe": recipe_locator,
            "workflow_plan": plan_locator,
        },
    )


def _dataset_name(path: Path) -> str:
    name = path.stem.strip()
    if not name:
        raise ValueError(f"Input file '{path.name}' must have a non-empty stem.")
    return name


def _copy_into_project(source: Path, project_root: Path, folder: str) -> str:
    destination = project_root / folder / source.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return destination.relative_to(project_root).as_posix()


def _write_recipe_copy(recipe: AnalysisRecipe, project_root: Path) -> str:
    slug = _slugify_filename(recipe.name)
    destination = project_root / "recipes" / f"{slug}.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(f"{recipe.to_json()}\n", encoding="utf-8")
    return destination.relative_to(project_root).as_posix()


def _write_workflow_plan(plan: WorkflowPlan, project_root: Path) -> str:
    destination = project_root / Path(*WORKFLOW_PLAN_LOCATOR.split("/"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(plan.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return destination.relative_to(project_root).as_posix()


def _build_manifest(
    *,
    recipe: AnalysisRecipe,
    plan: WorkflowPlan,
    dataset_name: str,
    run_id: str,
    input_locator: str,
    recipe_locator: str,
    plan_locator: str,
) -> ProjectManifest:
    return ProjectManifest(
        metadata=ProjectMetadata(
            name=f"{recipe.name} - {dataset_name}",
            inventor=PROJECT_INVENTOR,
            affiliation=PROJECT_AFFILIATION,
        ),
        settings={
            "workflow": {
                "module_ids": list(recipe.module_ids),
                "start_contract": plan.start,
                "end_contract": plan.end,
            },
            "recipe": {
                "name": recipe.name,
                "schema_version": recipe.schema_version,
                "application_version": recipe.application_version,
            },
            "runner": {"mode": "headless_cli"},
        },
        run_ids=(run_id,),
        artifacts=(
            ArtifactReference(
                artifact_id="input-source",
                kind="input_dataset",
                locator=input_locator,
                run_id=run_id,
            ),
            ArtifactReference(
                artifact_id="analysis-recipe",
                kind="analysis_recipe",
                locator=recipe_locator,
                run_id=run_id,
            ),
            ArtifactReference(
                artifact_id="workflow-plan",
                kind="workflow_plan",
                locator=plan_locator,
                run_id=run_id,
            ),
        ),
    )


def _create_staging_root(output_root: Path, dataset_name: str) -> Path:
    output_root.mkdir(parents=True, exist_ok=True)
    if (output_root / dataset_name).exists():
        raise FileExistsError(f"Output directory '{output_root / dataset_name}' already exists.")
    return Path(tempfile.mkdtemp(prefix=f".{dataset_name}-", dir=output_root)).resolve()


def _publish_staged_project(staging_root: Path, project_root: Path) -> None:
    if project_root.exists():
        raise FileExistsError(f"Output directory '{project_root}' already exists.")
    os.replace(staging_root, project_root)
    _fsync_directory(project_root.parent)


def _slugify_filename(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.casefold()).strip("-")
    return slug or "analysis-recipe"


def _write_failure_record(
    *,
    output_root: Path,
    input_path: Path,
    message: str,
) -> BatchDatasetResult:
    dataset_name = _dataset_name(input_path)
    dataset_root = output_root / dataset_name
    failure_path = dataset_root / FAILURE_RECORD_FILENAME
    payload = {
        "dataset_name": dataset_name,
        "input_path": str(input_path),
        "status": "failed",
        "message": message,
    }
    failure_path.parent.mkdir(parents=True, exist_ok=True)
    failure_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return BatchDatasetResult(
        dataset_name=dataset_name,
        input_path=str(input_path),
        status="failed",
        message=message,
        failure_record=str(failure_path),
    )


def _fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


__all__ = [
    "BatchDatasetResult",
    "BatchDatasetStatus",
    "BatchRunCommand",
    "BatchRunResult",
    "BuildWorkflowCommand",
    "BuildWorkflowResult",
    "FAILURE_RECORD_FILENAME",
    "PROJECT_AFFILIATION",
    "PROJECT_INVENTOR",
    "RunRecipeCommand",
    "RunRecipeResult",
    "RunStatus",
    "WORKFLOW_PLAN_LOCATOR",
    "WorkflowModuleCommand",
    "WorkflowModuleResult",
    "run_batch",
    "run_build_workflow",
    "run_recipe",
    "run_workflow_module",
]
