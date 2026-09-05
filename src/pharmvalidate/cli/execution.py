"""Headless CLI adapters; scientific calculations remain in application services."""

from __future__ import annotations

import argparse
import json
import stat
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from pharmvalidate.application.batch_execution import ImportOptions, _import
from pharmvalidate.application.commands import ConformerBatchCommand, run_conformer_batch_command
from pharmvalidate.application.dataset_tools import DatasetToolCommand, execute_dataset_tool
from pharmvalidate.application.job_persistence import persist_conformer_command
from pharmvalidate.application.molecular import (
    ConformerSetupCommand,
    MolecularConversionCommand,
    MolecularExportCommand,
    MolecularWorkflowService,
)
from pharmvalidate.application.molecular_inputs import (
    conformer_parents_from_conversion,
    load_conformer_smiles,
)
from pharmvalidate.application.project_lifecycle import (
    ProjectLifecycleService,
    ReportExportCommand,
    ReportExportService,
)
from pharmvalidate.application.validation_run import (
    ValidationRunPolicy,
    execute_validation_run,
    reopen_validation_run,
)
from pharmvalidate.datasets import preview_dataset
from pharmvalidate.domain.datasets import ColumnMapping
from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.projects import ProjectStore
from pharmvalidate.reports.html import write_report_bytes
from pharmvalidate.validation.collapse import AggregationPolicy


class _ValidationOptions(FrozenDomainModel):
    import_options: ImportOptions = Field(alias="import")
    validation: ValidationRunPolicy = Field(default_factory=ValidationRunPolicy)


def requests_execution(args: argparse.Namespace) -> bool:
    return any(
        value is not None for key, value in vars(args).items() if key not in {"command", "json"}
    )


def execute_command(args: argparse.Namespace) -> dict:
    if not args.input:
        raise ValueError("Execution requires --input; omit all execution options for plan only.")
    handlers = {
        "convert": _convert,
        "conformers": _conformers,
        "dataset-audit": _dataset,
        "decoys": _dataset,
        "import-pharmacophore": _import_pharmacophore,
        "validate": _validate,
        "report": _report,
    }
    return {"mode": "executed", "command": args.command, **handlers[args.command](args)}


def _read_config(args: argparse.Namespace, *, required: bool = True) -> dict:
    if not args.config:
        if required:
            raise ValueError("Execution requires an explicit --config JSON file.")
        return {}
    path = Path(args.config)
    metadata = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 1_000_000:
        raise ValueError("Configuration must be a regular JSON file of at most 1 MB.")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Configuration must be a JSON object.")
    return payload


def _output(args: argparse.Namespace) -> Path:
    if not args.output:
        raise ValueError("This execution requires --output.")
    return Path(args.output)


def _json_output(args: argparse.Namespace, payload: dict) -> None:
    if args.output:
        write_report_bytes(
            args.output,
            json.dumps(payload, indent=2, allow_nan=False).encode("utf-8"),
            suffix=".json",
        )


def _convert(args: argparse.Namespace) -> dict:
    destination = _output(args)
    config = _read_config(args, required=False)
    if "source_path" in config:
        raise ValueError("Specify the conversion source only with --input.")
    command = MolecularConversionCommand.model_validate({**config, "source_path": args.input})
    service = MolecularWorkflowService()
    converted = service.convert(command)
    if converted.result.failures:
        raise ValueError("Conversion contains failed records; refusing a partial export.")
    exported = service.export(
        MolecularExportCommand.model_validate(
            {
                "records": converted.result.results,
                "output_path": str(destination),
                "format": destination.suffix.lstrip(".").lower(),
            }
        )
    )
    return {
        "result": exported.model_dump(mode="json"),
        "conversion": converted.result.model_dump(mode="json"),
    }


def _project(root: Path) -> ProjectStore:
    lifecycle = ProjectLifecycleService()
    if root.exists():
        lifecycle.open_project(root)
    else:
        lifecycle.create_project(root, name=root.name)
    return ProjectStore.open(root)


def _conformers(args: argparse.Namespace) -> dict:
    records = _conformer_records(Path(args.input))
    config = _read_config(args, required=False)
    setup = ConformerSetupCommand.model_validate({"worker_policy": 1, **config})
    if setup.worker_policy != 1:
        raise ValueError("Sequential CLI conformers requires worker_policy=1.")
    configured = MolecularWorkflowService().configure_conformers(setup)
    store = _project(_output(args))
    run_id = str(uuid4())
    store.save(store.manifest.model_copy(update={"run_ids": (*store.manifest.run_ids, run_id)}))
    command = ConformerBatchCommand(
        records=records,
        config=configured.batch_config,
        project_root=str(store.root),
        run_id=run_id,
        output_locator=f"conformers/{run_id}",
        checkpoint_locator=f"checkpoints/{run_id}.json",
    )
    persist_conformer_command(command)
    outcome = run_conformer_batch_command(command, cancellation_token=CancellationToken())
    outcome = outcome.model_copy(
        update={
            "artifacts": tuple(
                item.model_copy(update={"artifact_id": f"{item.artifact_id}-{run_id}"})
                for item in outcome.artifacts
            )
        }
    )
    _complete_conformer_run(store.root, run_id, outcome.artifacts)
    return {
        "project_root": str(store.root),
        "run_id": run_id,
        "result": outcome.model_dump(mode="json"),
    }


def _complete_conformer_run(root, run_id, artifacts):
    latest = ProjectStore.open(root)
    settings = latest.manifest.model_dump(mode="json")["settings"]
    settings = {
        **settings,
        "interrupted_jobs": {
            key: value
            for key, value in settings.get("interrupted_jobs", {}).items()
            if key != run_id
        },
    }
    latest.save(
        latest.manifest.model_copy(
            update={
                "artifacts": (*latest.manifest.artifacts, *artifacts),
                "settings": settings,
            }
        )
    )


def _conformer_records(path: Path):
    if path.suffix.lower() in {".sdf", ".mol2", ".pdb"}:
        converted = MolecularWorkflowService().convert(
            MolecularConversionCommand(source_path=str(path))
        )
        return conformer_parents_from_conversion(converted)
    return load_conformer_smiles(path)


def _dataset(args: argparse.Namespace) -> dict:
    mapping = ColumnMapping.model_validate(_read_config(args))
    dataset = preview_dataset(Path(args.input))
    command = DatasetToolCommand(
        dataset=dataset,
        mapping=mapping,
        action="audit" if args.command == "dataset-audit" else "decoys",
    )
    outcome = execute_dataset_tool(command)
    payload = {
        "audit": outcome.audit.model_dump(mode="json"),
        "selection": outcome.selection.model_dump(mode="json") if outcome.selection else None,
        "decoys": outcome.decoys.model_dump(mode="json") if outcome.decoys else None,
    }
    _json_output(args, payload)
    return {"result": payload}


def _import_pharmacophore(args: argparse.Namespace) -> dict:
    options = ImportOptions.model_validate(_read_config(args))
    imported = _import(Path(args.input), options, 25_000_000)
    payload = imported.model_dump(mode="json")
    _json_output(args, payload)
    return {"result": payload}


def _validate(args: argparse.Namespace) -> dict:
    if args.analysis_unit is None:
        raise ValueError("Validation requires explicit --analysis-unit parent or microspecies.")
    options = _ValidationOptions.model_validate(_read_config(args))
    imported = _import(Path(args.input), options.import_options, 25_000_000)
    store = _project(_output(args))
    outcome = execute_validation_run(
        store.root,
        imported,
        aggregation_policy=AggregationPolicy(analysis_unit=args.analysis_unit),
        scoring_policy=options.validation,
    )
    roc = outcome.workspace_command.roc_result
    if roc is None:
        raise ValueError(
            "Requested ROC validation is unavailable: "
            + "; ".join(outcome.limitations)
            + f" Diagnostic run {outcome.run_id} is preserved in project {store.root}."
        )
    return {
        "project_root": str(store.root),
        "run_id": outcome.run_id,
        "auc": roc.requested_direction_auc,
        "limitations": list(outcome.limitations),
    }


def _report(args: argparse.Namespace) -> dict:
    destination = _output(args)
    if args.format is None:
        raise ValueError("Report execution requires --format html, pdf, xlsx or methods.")
    outcome = reopen_validation_run(Path(args.input), args.run_id)
    inputs = outcome.report_binding.export_inputs()
    command = ReportExportCommand.model_validate(
        {
            "kind": "workbook" if args.format == "xlsx" else args.format,
            "destination": destination,
            "project_id": inputs.project_id,
            "run_id": inputs.run_id,
        }
    )
    output = ReportExportService(inputs).export(command)
    return {
        "output_path": str(output),
        "project_id": str(inputs.project_id),
        "run_id": inputs.run_id,
    }
