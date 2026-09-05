from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import NoReturn

from pharmvalidate.application import (
    DEFAULT_MAX_DATASETS,
    DEFAULT_MAX_INPUT_BYTES,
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


class CliUsageError(ValueError):
    """Raised when the command line cannot be parsed."""


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise CliUsageError(message)


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in raw_args
    parser = _build_parser()
    try:
        args = parser.parse_args(raw_args)
    except CliUsageError as exc:
        return _emit_usage_error(exc, parser=parser, json_mode=json_mode)
    service = WorkflowService()
    try:
        result = _dispatch(args, service)
    except Exception as exc:
        return _emit_error(exc, json_mode=getattr(args, "json", False))
    return _emit_success(result, json_mode=getattr(args, "json", False))


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="pharmvalidate")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command_name in _PLANNING_COMMANDS:
        command = subparsers.add_parser(command_name)
        command.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
        _add_execution_options(command, command_name)
    run_recipe = subparsers.add_parser("run-recipe")
    run_recipe.add_argument("--recipe", required=True)
    run_recipe.add_argument("--input-root", required=True)
    run_recipe.add_argument("--output-root", required=True)
    _add_limits(run_recipe)
    run_recipe.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    batch = subparsers.add_parser("batch")
    batch.add_argument("--recipe", required=True)
    batch.add_argument("--input-root", required=True)
    batch.add_argument("--output-root", required=True)
    batch.add_argument("--fail-fast", action="store_true")
    _add_limits(batch)
    batch.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    return parser


def _add_execution_options(parser: argparse.ArgumentParser, command: str) -> None:
    parser.add_argument("--input", help="Source file; for report, an existing project directory.")
    parser.add_argument("--output", help="New output file; for conformers/validate, project root.")
    if command != "report":
        parser.add_argument("--config", help="Explicit typed JSON configuration; see command help.")
    if command == "validate":
        parser.add_argument("--analysis-unit", choices=("parent", "microspecies"))
        parser.epilog = (
            'Config: {"import": {"adapter":"crossminer", "score_field":"Fit"}, '
            '"validation": {"bootstrap_replicates":2000}}. --analysis-unit is required.'
        )
    elif command == "import-pharmacophore":
        parser.epilog = (
            "Config is ImportOptions: crossminer needs score_field Fit/RMSD; "
            "generic needs confirmed ColumnMapping and score_direction."
        )
    elif command in {"dataset-audit", "decoys"}:
        parser.epilog = (
            "Config is ColumnMapping with molecule_id, structure, experimental_class "
            "and class_mapping_confirmed=true. No labels are inferred."
        )
    elif command == "conformers":
        parser.epilog = (
            "Input: strict SMILES [ID] lines, no header, or SDF/MOL2/PDB. Config is "
            "ConformerSetupCommand; headless execution is sequential (worker_policy=1)."
        )
    if command == "report":
        parser.add_argument("--run-id", help="Persisted validation run; defaults to selected run.")
        parser.add_argument("--format", choices=("html", "pdf", "xlsx", "methods"))


def _add_limits(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--max-datasets", type=_positive_integer, default=DEFAULT_MAX_DATASETS)
    parser.add_argument(
        "--max-input-bytes", type=_positive_integer, default=DEFAULT_MAX_INPUT_BYTES
    )


def _positive_integer(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _dispatch(args: argparse.Namespace, service: WorkflowService) -> object:
    command_name = args.command
    if command_name in _PLANNING_COMMANDS:
        from .execution import execute_command, requests_execution

        if requests_execution(args):
            return execute_command(args)
        planned = service.plan_module(
            WorkflowModuleCommand(module_id=_PLANNING_COMMANDS[command_name])
        )
        return {**planned.model_dump(mode="json"), "mode": "plan_only"}
    if command_name == "run-recipe":
        return service.run_recipe(
            RunRecipeCommand(
                recipe_path=args.recipe,
                input_root=args.input_root,
                output_root=args.output_root,
                max_datasets=args.max_datasets,
                max_input_bytes=args.max_input_bytes,
            )
        )
    return service.run_batch(
        BatchRunCommand(
            recipe_path=args.recipe,
            input_root=args.input_root,
            output_root=args.output_root,
            fail_fast=args.fail_fast,
            max_datasets=args.max_datasets,
            max_input_bytes=args.max_input_bytes,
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


def _emit_usage_error(
    exc: CliUsageError, *, parser: argparse.ArgumentParser, json_mode: bool
) -> int:
    if json_mode:
        sys.stdout.write(
            _serialize_payload(
                {
                    "ok": False,
                    "error": {
                        "code": "cli_usage_error",
                        "type": type(exc).__name__,
                        "message": str(exc),
                    },
                }
            )
        )
    else:
        parser.print_usage(sys.stderr)
        sys.stderr.write(f"pharmvalidate: error: {exc}\n")
    return 2


def _serialize_payload(payload: dict[str, object]) -> str:
    def _default(value: object) -> object:
        if hasattr(value, "model_dump"):
            return value.model_dump(mode="json")  # type: ignore[no-any-return, attr-defined]
        raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")

    return json.dumps(payload, default=_default, indent=2, sort_keys=True) + "\n"


def _human_success(result: object) -> str:
    if isinstance(result, dict):
        if result.get("mode") == "plan_only":
            return (
                f"Module: {result['module_id']}\nMode: plan only; no execution.\n"
                f"Start: {result['plan']['start']}\nEnd: {result['plan']['end']}\n"
            )
        return _serialize_payload(result)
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
