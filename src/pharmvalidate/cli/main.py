from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from pharmvalidate.application import (
    BatchRunCommand,
    RunRecipeCommand,
    WorkflowModuleCommand,
    WorkflowService,
)

_PLANNING_COMMANDS = {
    "convert": "chemistry.convert",
    "conformers": "chemistry.conformers",
    "dataset-audit": "datasets.audit",
    "decoys": "datasets.decoys",
    "import-pharmacophore": "pharmacophore.import",
    "validate": "validation.roc",
    "report": "reporting.report",
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    service = WorkflowService()
    try:
        result = _dispatch(args, service)
    except Exception as exc:
        return _emit_error(exc, json_mode=getattr(args, "json", False))
    return _emit_success(result, json_mode=getattr(args, "json", False))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pharmvalidate")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command_name in _PLANNING_COMMANDS:
        command = subparsers.add_parser(command_name)
        command.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    run_recipe = subparsers.add_parser("run-recipe")
    run_recipe.add_argument("--recipe", required=True)
    run_recipe.add_argument("--input-root", required=True)
    run_recipe.add_argument("--output-root", required=True)
    run_recipe.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    batch = subparsers.add_parser("batch")
    batch.add_argument("--recipe", required=True)
    batch.add_argument("--input-root", required=True)
    batch.add_argument("--output-root", required=True)
    batch.add_argument("--fail-fast", action="store_true")
    batch.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    return parser


def _dispatch(args: argparse.Namespace, service: WorkflowService) -> object:
    command_name = args.command
    if command_name in _PLANNING_COMMANDS:
        return service.plan_module(
            WorkflowModuleCommand(module_id=_PLANNING_COMMANDS[command_name])
        )
    if command_name == "run-recipe":
        return service.run_recipe(
            RunRecipeCommand(
                recipe_path=args.recipe,
                input_root=args.input_root,
                output_root=args.output_root,
            )
        )
    return service.run_batch(
        BatchRunCommand(
            recipe_path=args.recipe,
            input_root=args.input_root,
            output_root=args.output_root,
            fail_fast=args.fail_fast,
        )
    )


def _emit_success(result: object, *, json_mode: bool) -> int:
    payload = _serialize_payload({"ok": True, "data": result})
    if json_mode:
        sys.stdout.write(payload)
        return 0 if _is_successful_batch(result) else 1
    sys.stdout.write(_human_success(result))
    return 0 if _is_successful_batch(result) else 1


def _emit_error(exc: Exception, *, json_mode: bool) -> int:
    if json_mode:
        payload = _serialize_payload(
            {
                "ok": False,
                "error": {"type": type(exc).__name__, "message": str(exc)},
            }
        )
        sys.stdout.write(payload)
    else:
        sys.stderr.write(f"{type(exc).__name__}: {exc}\n")
    return 1


def _serialize_payload(payload: dict[str, object]) -> str:
    def _default(value: object) -> object:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")  # type: ignore[no-any-return, attr-defined]
        raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")

    return json.dumps(payload, default=_default, indent=2, sort_keys=True) + "\n"


def _human_success(result: object) -> str:
    if hasattr(result, "dataset_count"):
        return _human_batch_summary(result)
    if hasattr(result, "project_root"):
        return _human_recipe_summary(result)
    return _human_plan_summary(result)


def _human_batch_summary(result: object) -> str:
    return (
        f"Recipe: {getattr(result, 'recipe_name')}\n"
        f"Datasets: {getattr(result, 'dataset_count')}\n"
        f"Succeeded: {getattr(result, 'success_count')}\n"
        f"Failed: {getattr(result, 'failure_count')}\n"
    )


def _human_recipe_summary(result: object) -> str:
    return (
        f"Recipe: {getattr(result, 'recipe_name')}\n"
        f"Dataset: {getattr(result, 'dataset_name')}\n"
        f"Run ID: {getattr(result, 'run_id')}\n"
        f"Project: {getattr(result, 'project_root')}\n"
    )


def _human_plan_summary(result: object) -> str:
    plan = getattr(result, "plan")
    return (
        f"Module: {getattr(result, 'module_id')}\n"
        f"Start: {getattr(plan, 'start')}\n"
        f"End: {getattr(plan, 'end')}\n"
    )


def _is_successful_batch(result: object) -> bool:
    failure_count = getattr(result, "failure_count", 0)
    return int(failure_count) == 0


if __name__ == "__main__":
    raise SystemExit(main())
