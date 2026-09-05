"""Typed headless execution of import, parent validation, and report recipes."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from pharmvalidate.domain.datasets import ColumnMapping
from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.domain.pharmacophore import PharmacophoreImportResult, ScoreDirection
from pharmvalidate.projects import AnalysisRecipe, ArtifactReference, AuditLog, ProjectStore
from pharmvalidate.validation.collapse import AggregationPolicy

from .commands import PharmacophoreImportCommand, run_pharmacophore_import_command
from .data_quality import GenericPharmacophoreImportCommand, run_generic_pharmacophore_import
from .project_lifecycle import ReportExportCommand, ReportExportKind, ReportExportService
from .validation_run import ValidationRunPolicy, execute_validation_run


class ImportOptions(FrozenDomainModel):
    adapter: Literal["crossminer", "generic"]
    score_field: Literal["Fit", "RMSD"] | None = None
    mapping: ColumnMapping | None = None
    score_direction: ScoreDirection | None = None
    sheet_name: str | None = None
    header_row: int = Field(default=1, gt=0, strict=True)
    max_rows: int = Field(default=100_000, gt=0, strict=True)

    @model_validator(mode="after")
    def require_adapter_options(self) -> Self:
        if self.adapter == "crossminer":
            if (
                self.score_field is None
                or self.mapping is not None
                or self.score_direction is not None
            ):
                raise ValueError(
                    "CrossMiner requires score_field only; its direction is canonical."
                )
        elif self.mapping is None or self.score_direction is None or self.score_field is not None:
            raise ValueError(
                "Generic import requires mapping and score_direction, without score_field."
            )
        return self


class ReportOptions(FrozenDomainModel):
    formats: tuple[ReportExportKind, ...] = ("html",)
    include_full_provenance: bool = True

    @model_validator(mode="after")
    def require_formats(self) -> Self:
        if not self.formats or len(set(self.formats)) != len(self.formats):
            raise ValueError("Report formats must be nonempty and unique.")
        return self


class ExecutionOptions(FrozenDomainModel):
    import_options: ImportOptions = Field(alias="import")
    aggregation: AggregationPolicy = Field(default_factory=AggregationPolicy)
    validation: ValidationRunPolicy = Field(default_factory=ValidationRunPolicy)
    report: ReportOptions = Field(default_factory=ReportOptions)


def validate_recipe_execution(recipe: AnalysisRecipe) -> ExecutionOptions:
    modules = recipe.module_ids
    if modules[0] not in {"pharmacophore.import", "datasets.import"} or modules[1:] not in {
        ("validation.roc",),
        ("validation.roc", "reporting.report"),
    }:
        raise ValueError(
            "Unsupported recipe execution: use pharmacophore.import (or datasets.import), "
            "then validation.roc, optionally reporting.report. Other modules support planning only."
        )
    options = ExecutionOptions.model_validate(recipe.config)
    if "report" in recipe.config and "reporting.report" not in modules:
        raise ValueError("Report configuration requires the reporting.report execution step.")
    return options


def execute_recipe_steps(
    recipe: AnalysisRecipe, root: Path, input_locator: str, max_input_bytes: int
) -> tuple[str, dict[str, str]]:
    options = validate_recipe_execution(recipe)
    imported = _relative_provenance(
        _import(root / input_locator, options.import_options, max_input_bytes), input_locator
    )
    outcome = execute_validation_run(
        root, imported, aggregation_policy=options.aggregation, scoring_policy=options.validation
    )
    if outcome.workspace_command.roc_result is None:
        raise ValueError(
            "Requested validation.roc could not execute: " + "; ".join(outcome.limitations)
        )
    locators = {"validation_evidence": f"validation-runs/{outcome.run_id}/evidence.json"}
    if "reporting.report" in recipe.module_ids:
        service = ReportExportService(outcome.report_binding.export_inputs())
        suffixes = {"html": ".html", "pdf": ".pdf", "workbook": ".xlsx", "methods": ".txt"}
        (root / "reports" / outcome.run_id).mkdir(parents=True, exist_ok=False)
        for kind in options.report.formats:
            locator = f"reports/{outcome.run_id}/{kind}{suffixes[kind]}"
            service.export(
                ReportExportCommand(
                    kind=kind,
                    destination=root / locator,
                    project_id=outcome.report_binding.project_id,
                    run_id=outcome.run_id,
                    include_full_provenance=options.report.include_full_provenance,
                )
            )
            locators = {**locators, kind: locator}
        _register_reports(root, outcome.run_id, locators)
    AuditLog(root).append(
        action_code="recipe.completed",
        run_id=outcome.run_id,
        summary="Executed " + ", ".join(recipe.module_ids) + ".",
        related_artifact=locators["validation_evidence"],
    )
    return outcome.run_id, locators


def _import(
    source: Path, options: ImportOptions, max_input_bytes: int
) -> PharmacophoreImportResult:
    if source.suffix.casefold() == ".csv" and options.sheet_name is not None:
        raise ValueError("CSV imports cannot specify a worksheet.")
    common = {
        "source_path": str(source),
        "sheet_name": options.sheet_name,
        "header_row": options.header_row,
        "max_rows": options.max_rows,
        "max_file_size_bytes": max_input_bytes,
    }
    if options.adapter == "crossminer":
        command = PharmacophoreImportCommand.model_validate(
            {**common, "score_field": options.score_field}
        )
        return run_pharmacophore_import_command(command).result
    generic = GenericPharmacophoreImportCommand.model_validate(
        {
            **common,
            "mapping": options.mapping,
            "score_direction": options.score_direction,
        }
    )
    return run_generic_pharmacophore_import(generic).result


def _register_reports(root: Path, run_id: str, locators: dict[str, str]) -> None:
    store = ProjectStore.open(root)
    references = tuple(
        ArtifactReference(
            artifact_id=f"report-{run_id}-{kind}",
            kind=f"report_{kind}",
            locator=locator,
            run_id=run_id,
        )
        for kind, locator in locators.items()
        if kind != "validation_evidence"
    )
    store.save(
        store.manifest.model_copy(update={"artifacts": (*store.manifest.artifacts, *references)})
    )


def _relative_provenance(
    imported: PharmacophoreImportResult, locator: str
) -> PharmacophoreImportResult:
    """The copied bytes keep their digest; their locator survives staging publication."""
    payload = imported.model_dump(mode="json")
    return PharmacophoreImportResult.model_validate(
        {
            **payload,
            "provenance": {**payload["provenance"], "source_path": locator},
            "observations": [
                {**row, "source_provenance": {**row["source_provenance"], "source_path": locator}}
                for row in payload["observations"]
            ],
        }
    )
