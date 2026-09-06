"""Headless recipe execution with isolated, atomically published projects."""

from __future__ import annotations

import json
import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pharmvalidate.projects.bundle_io as bundle_io
from pharmvalidate.projects import (
    AnalysisRecipe,
    ArtifactReference,
    ProjectManifest,
    ProjectMetadata,
    ProjectStore,
    load_recipe,
)

from .commands import (
    FAILURE_RECORD_FILENAME,
    PROJECT_AFFILIATION,
    PROJECT_INVENTOR,
    WORKFLOW_PLAN_LOCATOR,
    BatchDatasetResult,
    BatchRunCommand,
    BatchRunResult,
    RunRecipeCommand,
    RunRecipeResult,
)
from .workflows import (
    WorkflowPlan,
    build_workflow_for_modules,
    supported_input_suffixes_for_modules,
)

_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]+")
_PORTABLE_SLUG = re.compile(r"[^a-z0-9]+")
_DATASET_SLUG_LENGTH = 40
_DATASET_DIGEST_LENGTH = 32


@dataclass(frozen=True)
class _DiscoveredInput:
    root: Path
    root_identity: tuple[int, int]
    path: Path
    source_identity: tuple[int, int]
    size: int


def portable_dataset_id(path: Path) -> str:
    """Build a deterministic, portable identity from the complete filename."""

    original = path.name
    if not original:
        raise ValueError("An input dataset filename is required.")
    normalized = unicodedata.normalize("NFC", original)
    canonical = unicodedata.normalize("NFC", normalized.casefold())
    slug = _PORTABLE_SLUG.sub("-", canonical).strip("-")[:_DATASET_SLUG_LENGTH]
    material = canonical.encode("utf-8", errors="surrogatepass")
    digest = sha256(material).hexdigest()[:_DATASET_DIGEST_LENGTH]
    return f"dataset-{slug or 'input'}-{digest}"


def run_recipe_command(command: RunRecipeCommand) -> RunRecipeResult:
    recipe, plan = _load_recipe_plan(command.recipe_path)
    inputs = _discover_inputs(command.input_root, command.max_datasets)
    _require_unique_portable_ids(inputs)
    suffixes = supported_input_suffixes_for_modules(recipe.module_ids)
    supported = tuple(item for item in inputs if item.path.suffix.lower() in suffixes)
    if not supported:
        allowed = ", ".join(suffixes)
        raise FileNotFoundError(f"No supported input files found for {allowed}.")
    if len(supported) != 1:
        raise ValueError("run-recipe requires exactly one supported input file.")
    return _scaffold_recipe_run(
        recipe,
        plan,
        supported[0],
        _prepare_output_root(command.output_root),
        command.max_input_bytes,
    )


def run_batch_command(command: BatchRunCommand) -> BatchRunResult:
    recipe, plan = _load_recipe_plan(command.recipe_path)
    inputs = _discover_inputs(command.input_root, command.max_datasets)
    _require_unique_portable_ids(inputs)
    output_root = _prepare_output_root(command.output_root)
    results = _run_batch_inputs(command, recipe, plan, output_root, inputs)
    success_count = sum(item.status == "completed" for item in results)
    return BatchRunResult(
        recipe_name=recipe.name,
        module_ids=recipe.module_ids,
        dataset_count=len(results),
        success_count=success_count,
        failure_count=len(results) - success_count,
        datasets=results,
    )


def _run_batch_inputs(
    command: BatchRunCommand,
    recipe: AnalysisRecipe,
    plan: WorkflowPlan,
    output_root: Path,
    inputs: tuple[_DiscoveredInput, ...],
) -> tuple[BatchDatasetResult, ...]:
    results: list[BatchDatasetResult] = []
    for discovered in inputs:
        try:
            run_result = _scaffold_recipe_run(
                recipe,
                plan,
                discovered,
                output_root,
                command.max_input_bytes,
            )
            results.append(_completed_dataset(run_result))
        except Exception as exc:
            results.append(_write_failure_record(output_root, discovered.path, str(exc)))
            if command.fail_fast:
                break
    return tuple(results)


def _completed_dataset(result: RunRecipeResult) -> BatchDatasetResult:
    return BatchDatasetResult(
        dataset_name=result.dataset_name,
        dataset_id=result.dataset_id,
        input_path=result.input_path,
        status="completed",
        message="requested workflow steps executed and scientific artifacts saved",
        project_root=result.project_root,
        run_id=result.run_id,
    )


def _require_unique_portable_ids(inputs: tuple[_DiscoveredInput, ...]) -> None:
    seen: set[str] = set()
    for discovered in inputs:
        dataset_id = portable_dataset_id(discovered.path)
        if dataset_id in seen:
            raise ValueError(
                "Input filenames collide after portable NFC/casefold canonicalization."
            )
        seen.add(dataset_id)


def _load_recipe_plan(recipe_path: str) -> tuple[AnalysisRecipe, WorkflowPlan]:
    from .batch_execution import validate_recipe_execution

    recipe = load_recipe(Path(recipe_path).resolve(strict=True))
    validate_recipe_execution(recipe)
    return recipe, build_workflow_for_modules(recipe.module_ids)


def _discover_inputs(input_root: str, max_datasets: int) -> tuple[_DiscoveredInput, ...]:
    source = Path(os.path.abspath(input_root))
    metadata = _safe_metadata(source, "Input root")
    if stat.S_ISREG(metadata.st_mode):
        root_metadata = _safe_metadata(source.parent, "Input parent")
        root = source.parent.resolve(strict=True)
        return (_discovered_file(root, root_metadata, source, metadata),)
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"Input root '{source}' must be a regular file or directory.")
    root = source.resolve(strict=True)
    files: list[_DiscoveredInput] = []
    for item in source.iterdir():
        item_metadata = _safe_metadata(item, f"Input member '{item.name}'")
        if stat.S_ISDIR(item_metadata.st_mode):
            continue
        if not stat.S_ISREG(item_metadata.st_mode):
            raise ValueError(f"Input member '{item.name}' must be a regular file.")
        files.append(_discovered_file(root, metadata, item, item_metadata))
        if len(files) > max_datasets:
            raise ValueError(f"Input root exceeds max_datasets={max_datasets}.")
    if not files:
        raise FileNotFoundError(f"Input root '{source}' does not contain any files.")
    return tuple(sorted(files, key=lambda item: item.path.name))


def _discovered_file(
    root: Path,
    root_metadata: os.stat_result,
    path: Path,
    metadata: os.stat_result,
) -> _DiscoveredInput:
    resolved = path.resolve(strict=True)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Input file '{path.name}' escapes the input root.") from exc
    return _DiscoveredInput(
        root=root,
        root_identity=(root_metadata.st_dev, root_metadata.st_ino),
        path=resolved,
        source_identity=(metadata.st_dev, metadata.st_ino),
        size=metadata.st_size,
    )


def _safe_metadata(path: Path, label: str) -> os.stat_result:
    try:
        metadata = path.stat(follow_symlinks=False)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"{label} '{path}' does not exist.") from exc
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    attributes = getattr(metadata, "st_file_attributes", None)
    if os.name == "nt" and attributes is None:
        raise ValueError(f"{label} failed safe reparse-point verification.")
    if stat.S_ISLNK(metadata.st_mode) or (attributes is not None and attributes & reparse_flag):
        raise ValueError(f"{label} must not be a symlink or reparse point.")
    return metadata


def _prepare_output_root(raw: str) -> Path:
    output_root = Path(os.path.abspath(raw))
    output_root.mkdir(parents=True, exist_ok=True)
    metadata = _safe_metadata(output_root, "Output root")
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"Output root '{output_root}' must be a directory.")
    return output_root.resolve(strict=True)


def _scaffold_recipe_run(
    recipe: AnalysisRecipe,
    plan: WorkflowPlan,
    discovered: _DiscoveredInput,
    output_root: Path,
    max_input_bytes: int,
) -> RunRecipeResult:
    _require_supported_input(discovered.path, recipe.module_ids)
    _require_input_size(discovered, max_input_bytes)
    dataset_id = portable_dataset_id(discovered.path)
    project_root = output_root / dataset_id
    staging_root, staging_identity = bundle_io.create_owned_temp_directory(
        output_root, f".{dataset_id}-"
    )
    try:
        return _populate_and_publish(
            recipe,
            plan,
            discovered,
            dataset_id,
            staging_root,
            project_root,
            max_input_bytes,
            staging_identity,
        )
    except Exception:
        cleanup = staging_root if staging_root.exists() else project_root
        bundle_io.remove_owned_tree(cleanup, staging_identity)
        raise
    finally:
        bundle_io.release_owned_directory(staging_identity)


def _populate_and_publish(
    recipe: AnalysisRecipe,
    plan: WorkflowPlan,
    discovered: _DiscoveredInput,
    dataset_id: str,
    staging_root: Path,
    project_root: Path,
    max_input_bytes: int,
    staging_identity: bundle_io.OwnedDirectory,
) -> RunRecipeResult:
    from .batch_execution import execute_recipe_steps

    input_locator = _copy_input(discovered, staging_root, max_input_bytes)
    recipe_locator = _write_recipe_copy(recipe, staging_root)
    plan_locator = _write_workflow_plan(plan, staging_root)
    dataset_name = _dataset_name(discovered.path)
    manifest = _build_manifest(recipe, plan, dataset_name)
    ProjectStore.create(staging_root, manifest)
    run_id, executed_locators = execute_recipe_steps(
        recipe, staging_root, input_locator, max_input_bytes
    )
    staged_store = ProjectStore.open(staging_root)
    input_references = _manifest_artifacts(run_id, input_locator, recipe_locator, plan_locator)
    staged_store.save(
        staged_store.manifest.model_copy(
            update={
                "artifacts": (*input_references, *staged_store.manifest.artifacts),
            }
        )
    )
    _require_owned_identity(staging_root, staging_identity, "Project staging")
    bundle_io.publish_directory_no_replace(staging_root, project_root)
    _require_owned_identity(project_root, staging_identity, "Published project")
    bundle_io.fsync_directory(project_root.parent)
    store = ProjectStore.open(project_root)
    if store.root.parent != project_root.parent:
        raise RuntimeError("Published project identity escaped the output root.")
    return _recipe_result(
        recipe,
        plan,
        discovered.path,
        dataset_name,
        dataset_id,
        store.root,
        run_id,
        input_locator,
        recipe_locator,
        plan_locator,
        executed_locators,
    )


def _recipe_result(
    recipe: AnalysisRecipe,
    plan: WorkflowPlan,
    input_path: Path,
    dataset_name: str,
    dataset_id: str,
    project_root: Path,
    run_id: str,
    input_locator: str,
    recipe_locator: str,
    plan_locator: str,
    executed_locators: dict[str, str],
) -> RunRecipeResult:
    return RunRecipeResult(
        recipe_name=recipe.name,
        module_ids=recipe.module_ids,
        dataset_name=dataset_name,
        dataset_id=dataset_id,
        input_path=str(input_path),
        project_root=str(project_root),
        run_id=run_id,
        plan=plan,
        output_contracts=plan.output_contracts,
        artifact_locators={
            "input": input_locator,
            "recipe": recipe_locator,
            "workflow_plan": plan_locator,
            **executed_locators,
        },
    )


def _require_supported_input(path: Path, module_ids: tuple[str, ...]) -> None:
    suffixes = supported_input_suffixes_for_modules(module_ids)
    if path.suffix.lower() not in suffixes:
        allowed = ", ".join(suffixes)
        raise ValueError(f"Input file '{path.name}' must use one of: {allowed}.")


def _require_input_size(discovered: _DiscoveredInput, max_input_bytes: int) -> None:
    if discovered.size > max_input_bytes:
        raise ValueError(
            f"Input file '{discovered.path.name}' exceeds max_input_bytes={max_input_bytes}."
        )


def _copy_input(discovered: _DiscoveredInput, project_root: Path, max_input_bytes: int) -> str:
    suffix = discovered.path.suffix.lower()
    destination = project_root / "inputs" / f"source{suffix}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if bundle_io.path_identity(discovered.root) != discovered.root_identity:
        raise ValueError("Input root identity changed after discovery.")
    _, copied_size, copied_identity = bundle_io.snapshot_regular_source(
        discovered.root,
        discovered.path,
        discovered.path.name,
        destination,
        max_bytes=max_input_bytes,
    )
    if copied_identity != discovered.source_identity:
        raise ValueError(f"Input file '{discovered.path.name}' identity changed after discovery.")
    if copied_size != discovered.size:
        raise ValueError(f"Input file '{discovered.path.name}' changed after discovery.")
    return destination.relative_to(project_root).as_posix()


def _write_recipe_copy(recipe: AnalysisRecipe, project_root: Path) -> str:
    destination = project_root / "recipes" / "analysis-recipe.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    _write_exclusive_text(destination, f"{recipe.to_json()}\n")
    return destination.relative_to(project_root).as_posix()


def _write_workflow_plan(plan: WorkflowPlan, project_root: Path) -> str:
    destination = project_root / Path(*WORKFLOW_PLAN_LOCATOR.split("/"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    _write_exclusive_text(destination, plan.model_dump_json(indent=2) + "\n")
    return destination.relative_to(project_root).as_posix()


def _write_exclusive_text(destination: Path, content: str) -> None:
    with destination.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _build_manifest(
    recipe: AnalysisRecipe,
    plan: WorkflowPlan,
    dataset_name: str,
) -> ProjectManifest:
    return ProjectManifest(
        metadata=ProjectMetadata(
            name=f"{recipe.name} - {dataset_name}",
            inventor=PROJECT_INVENTOR,
            affiliation=PROJECT_AFFILIATION,
        ),
        settings=_manifest_settings(recipe, plan),
        run_ids=(),
        artifacts=(),
    )


def _manifest_artifacts(
    run_id: str, input_locator: str, recipe_locator: str, plan_locator: str
) -> tuple[ArtifactReference, ...]:
    return (
        ArtifactReference(
            artifact_id="input-source", kind="input_dataset", locator=input_locator, run_id=run_id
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
    )


def _manifest_settings(recipe: AnalysisRecipe, plan: WorkflowPlan) -> dict[str, object]:
    return {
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
    }


def _write_failure_record(
    output_root: Path, input_path: Path, raw_message: str
) -> BatchDatasetResult:
    dataset_name = _dataset_name(input_path)
    dataset_id = portable_dataset_id(input_path)
    message = _sanitize_text(raw_message, max_length=1_000)
    destination = output_root / f"{dataset_id}-failed-{uuid4().hex}"
    staging, identity = bundle_io.create_owned_temp_directory(output_root, ".failure-")
    try:
        failure_path = staging / FAILURE_RECORD_FILENAME
        payload = _failure_payload(dataset_name, dataset_id, input_path, message)
        _write_exclusive_text(failure_path, json.dumps(payload, indent=2, sort_keys=True) + "\n")
        if bundle_io.path_identity(staging) != identity.identity:
            raise RuntimeError("Failure record staging identity changed before publication.")
        bundle_io.publish_directory_no_replace(staging, destination)
        _require_owned_identity(destination, identity, "Published failure record")
        bundle_io.fsync_directory(output_root)
    except Exception:
        cleanup = staging if staging.exists() else destination
        bundle_io.remove_owned_tree(cleanup, identity)
        raise
    finally:
        bundle_io.release_owned_directory(identity)
    return BatchDatasetResult(
        dataset_name=dataset_name,
        dataset_id=dataset_id,
        input_path=_sanitize_text(str(input_path), max_length=500),
        status="failed",
        message=message,
        failure_record=str(destination / FAILURE_RECORD_FILENAME),
    )


def _failure_payload(
    dataset_name: str, dataset_id: str, input_path: Path, message: str
) -> dict[str, str]:
    return {
        "dataset_name": dataset_name,
        "dataset_id": dataset_id,
        "input_path": _sanitize_text(str(input_path), max_length=500),
        "status": "failed",
        "message": message,
    }


def _dataset_name(path: Path) -> str:
    name = _sanitize_text(unicodedata.normalize("NFC", path.stem).strip(), max_length=200)
    return "dataset" if name == "unspecified" else name


def _sanitize_text(value: str, *, max_length: int) -> str:
    normalized = _CONTROL_CHARACTERS.sub(" ", value).strip()
    return normalized[:max_length] or "unspecified"


def _require_owned_identity(path: Path, identity: bundle_io.OwnedDirectory, label: str) -> None:
    if path.is_symlink() or bundle_io.path_identity(path) != identity.identity:
        raise RuntimeError(f"{label} identity changed unexpectedly.")


__all__ = ["portable_dataset_id", "run_batch_command", "run_recipe_command"]
