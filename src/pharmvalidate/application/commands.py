from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from pharmvalidate.adapters import CrossMinerAdapter, CrossMinerScoreField
from pharmvalidate.chemistry import MoleculeParseBatch, parse_molecules
from pharmvalidate.datasets import DecoyAuditConfig, DecoyAuditResult, audit_decoys
from pharmvalidate.domain.datasets import DatasetRow
from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.domain.pharmacophore import (
    PharmacophoreImportResult,
    PharmacophoreObservation,
)
from pharmvalidate.domain.validation import RocResult, ValidationInput
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.jobs.models import (
    ConformerBatchConfig,
    ConformerBatchParent,
    ConformerBatchResult,
)
from pharmvalidate.jobs.workers import run_conformer_batch
from pharmvalidate.projects import (
    ArtifactReference,
    validate_relative_locator,
)
from pharmvalidate.validation import AggregationPolicy, ParentPharmacophoreResult
from pharmvalidate.validation.collapse import collapse_to_parent
from pharmvalidate.validation.roc import run_roc_analysis

from .workflows import (
    WorkflowPlan,
    build_workflow,
    build_workflow_for_modules,
)

RunStatus = Literal["completed"]
BatchDatasetStatus = Literal["completed", "failed"]
WORKFLOW_PLAN_LOCATOR = "artifacts/workflow-plan.json"
FAILURE_RECORD_FILENAME = "failure.json"
PROJECT_INVENTOR = "Adriano Marques Gonçalves"
PROJECT_AFFILIATION = "UNIARA"
DEFAULT_MAX_DATASETS = 100
DEFAULT_MAX_INPUT_BYTES = 25_000_000


class BuildWorkflowCommand(FrozenDomainModel):
    start: str
    end: str
    skipped_nodes: tuple[str, ...] = ()
    imported_nodes: tuple[str, ...] = ()


class BuildWorkflowResult(FrozenDomainModel):
    plan: WorkflowPlan
    output_contracts: tuple[str, ...]

    @model_validator(mode="after")
    def _validate_output_contracts(self) -> BuildWorkflowResult:
        if self.output_contracts != self.plan.output_contracts:
            raise ValueError("output_contracts must match the validated workflow plan.")
        return self

    def model_copy(self, *, update=None, deep: bool = False):
        payload = self.model_dump(mode="json", round_trip=True)
        if update:
            payload.update(dict(update))
        return type(self).model_validate(payload)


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
    max_datasets: int = DEFAULT_MAX_DATASETS
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES

    @field_validator("recipe_path", "input_root", "output_root")
    @classmethod
    def _validate_paths(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized

    @field_validator("max_datasets", "max_input_bytes")
    @classmethod
    def _validate_limits(cls, value: int, info) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value


class RunRecipeResult(FrozenDomainModel):
    status: RunStatus = "completed"
    recipe_name: str
    module_ids: tuple[str, ...]
    dataset_name: str
    dataset_id: str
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
    max_datasets: int = DEFAULT_MAX_DATASETS
    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES

    @field_validator("recipe_path", "input_root", "output_root")
    @classmethod
    def _validate_paths(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError(f"{info.field_name} must not be empty.")
        return normalized

    @field_validator("max_datasets", "max_input_bytes")
    @classmethod
    def _validate_limits(cls, value: int, info) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value


class BatchDatasetResult(FrozenDomainModel):
    dataset_name: str
    dataset_id: str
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


class RocAnalysisCommand(FrozenDomainModel):
    input_data: ValidationInput


class RocAnalysisOutcome(FrozenDomainModel):
    result: RocResult
    artifacts: tuple[ArtifactReference, ...] = ()


class DecoyAuditCommand(FrozenDomainModel):
    actives: tuple[DatasetRow, ...]
    decoys: tuple[DatasetRow, ...]
    config: DecoyAuditConfig

    @model_validator(mode="after")
    def _require_rows(self) -> DecoyAuditCommand:
        if not self.actives or not self.decoys:
            raise ValueError("Decoy audit requires at least one active and one decoy row.")
        return self


class DecoyAuditOutcome(FrozenDomainModel):
    result: DecoyAuditResult
    artifacts: tuple[ArtifactReference, ...] = ()


class ParentCollapseCommand(FrozenDomainModel):
    observations: tuple[PharmacophoreObservation, ...]
    aggregation_policy: AggregationPolicy

    @field_validator("observations")
    @classmethod
    def _require_observations(
        cls,
        value: tuple[PharmacophoreObservation, ...],
    ) -> tuple[PharmacophoreObservation, ...]:
        if not value:
            raise ValueError("Parent collapse requires observations.")
        return value


class ParentCollapseOutcome(FrozenDomainModel):
    results: tuple[ParentPharmacophoreResult, ...]
    artifacts: tuple[ArtifactReference, ...] = ()


class MoleculeImportCommand(FrozenDomainModel):
    source_path: str
    max_file_size_bytes: int = 5_000_000
    max_records: int = 1_000

    @field_validator("source_path")
    @classmethod
    def _validate_source_path(cls, value: str) -> str:
        return _nonempty_text(value, field_name="source_path")

    @field_validator("max_file_size_bytes", "max_records")
    @classmethod
    def _validate_positive_limit(cls, value: int, info) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value


class MoleculeImportOutcome(FrozenDomainModel):
    result: MoleculeParseBatch
    artifacts: tuple[ArtifactReference, ...] = ()


class PharmacophoreImportCommand(FrozenDomainModel):
    source_path: str
    score_field: CrossMinerScoreField
    sheet_name: str | None = None
    header_row: int = 1
    max_rows: int = 100_000
    max_file_size_bytes: int = 25_000_000

    @field_validator("source_path")
    @classmethod
    def _validate_source_path(cls, value: str) -> str:
        return _nonempty_text(value, field_name="source_path")

    @field_validator("sheet_name")
    @classmethod
    def _validate_sheet_name(cls, value: str | None) -> str | None:
        return None if value is None else _nonempty_text(value, field_name="sheet_name")

    @field_validator("header_row", "max_rows", "max_file_size_bytes")
    @classmethod
    def _validate_positive_limit(cls, value: int, info) -> int:
        if isinstance(value, bool) or value <= 0:
            raise ValueError(f"{info.field_name} must be a positive integer.")
        return value


class PharmacophoreImportOutcome(FrozenDomainModel):
    result: PharmacophoreImportResult
    artifacts: tuple[ArtifactReference, ...] = ()


class ConformerBatchCommand(FrozenDomainModel):
    records: tuple[ConformerBatchParent, ...]
    config: ConformerBatchConfig
    project_root: str
    output_locator: str
    checkpoint_locator: str
    run_id: str

    @field_validator("project_root", "run_id")
    @classmethod
    def _validate_text(cls, value: str, info) -> str:
        return _nonempty_text(value, field_name=info.field_name or "value")

    @field_validator("output_locator", "checkpoint_locator")
    @classmethod
    def _validate_locator(cls, value: str) -> str:
        return validate_relative_locator(value)

    @model_validator(mode="after")
    def _validate_batch(self) -> ConformerBatchCommand:
        if not self.records:
            raise ValueError("Conformer batch requires at least one parent record.")
        if self.output_locator == self.checkpoint_locator:
            raise ValueError("Output and checkpoint locators must be distinct.")
        return self


class ConformerBatchOutcome(FrozenDomainModel):
    result: ConformerBatchResult
    artifacts: tuple[ArtifactReference, ...]


class CrossMinerArtifactExposureCommand(FrozenDomainModel):
    batch_result: ConformerBatchResult
    project_root: str
    run_id: str

    @field_validator("project_root", "run_id")
    @classmethod
    def _validate_text(cls, value: str, info) -> str:
        return _nonempty_text(value, field_name=info.field_name or "value")


class CrossMinerArtifactExposureOutcome(FrozenDomainModel):
    artifacts: tuple[ArtifactReference, ...]

    @field_validator("artifacts")
    @classmethod
    def _require_artifacts(
        cls,
        value: tuple[ArtifactReference, ...],
    ) -> tuple[ArtifactReference, ...]:
        if not value:
            raise ValueError("CrossMiner exposure requires existing conformer artifacts.")
        return value


def run_roc_analysis_command(command: RocAnalysisCommand) -> RocAnalysisOutcome:
    return RocAnalysisOutcome(result=run_roc_analysis(command.input_data))


def run_decoy_audit_command(command: DecoyAuditCommand) -> DecoyAuditOutcome:
    return DecoyAuditOutcome(result=audit_decoys(command.actives, command.decoys, command.config))


def run_parent_collapse_command(command: ParentCollapseCommand) -> ParentCollapseOutcome:
    return ParentCollapseOutcome(
        results=tuple(collapse_to_parent(command.observations, command.aggregation_policy))
    )


def run_molecule_import_command(command: MoleculeImportCommand) -> MoleculeImportOutcome:
    return MoleculeImportOutcome(
        result=parse_molecules(
            Path(command.source_path),
            max_file_size_bytes=command.max_file_size_bytes,
            max_records=command.max_records,
        )
    )


def run_pharmacophore_import_command(
    command: PharmacophoreImportCommand,
) -> PharmacophoreImportOutcome:
    adapter = CrossMinerAdapter(
        score_field=command.score_field,
        sheet_name=command.sheet_name,
        header_row=command.header_row,
        max_rows=command.max_rows,
        max_file_size_bytes=command.max_file_size_bytes,
    )
    return PharmacophoreImportOutcome(result=adapter.read(command.source_path))


def run_conformer_batch_command(
    command: ConformerBatchCommand,
    *,
    cancellation_token: CancellationToken,
) -> ConformerBatchOutcome:
    root = Path(command.project_root).resolve()
    output = _resolve_project_locator(root, command.output_locator)
    checkpoint = _resolve_project_locator(root, command.checkpoint_locator)
    result = run_conformer_batch(
        command.records,
        command.config,
        output,
        checkpoint,
        cancellation_token,
    )
    exposed = expose_crossminer_artifacts(
        CrossMinerArtifactExposureCommand(
            batch_result=result,
            project_root=str(root),
            run_id=command.run_id,
        )
    )
    return ConformerBatchOutcome(result=result, artifacts=exposed.artifacts)


def expose_crossminer_artifacts(
    command: CrossMinerArtifactExposureCommand,
) -> CrossMinerArtifactExposureOutcome:
    root = Path(command.project_root).resolve()
    candidates = _conformer_artifact_candidates(command.batch_result)
    artifacts = tuple(
        ArtifactReference(
            artifact_id=artifact_id,
            kind=kind,
            locator=_existing_project_locator(root, path),
            run_id=command.run_id,
        )
        for artifact_id, kind, path in candidates
        if path is not None
    )
    return CrossMinerArtifactExposureOutcome(artifacts=artifacts)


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
    from .batch import run_recipe_command

    return run_recipe_command(command)


def run_batch(command: BatchRunCommand) -> BatchRunResult:
    from .batch import run_batch_command

    return run_batch_command(command)


def _nonempty_text(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty.")
    return normalized


def _resolve_project_locator(root: Path, locator: str) -> Path:
    normalized = validate_relative_locator(locator)
    candidate = (root / Path(*normalized.split("/"))).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError(f"Project locator '{locator}' escapes the project root.")
    return candidate


def _existing_project_locator(root: Path, path: str) -> str:
    candidate = Path(path).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError(f"Conformer artifact '{candidate}' is outside the project root.")
    if not candidate.is_file():
        raise FileNotFoundError(f"Conformer artifact '{candidate}' does not exist.")
    return validate_relative_locator(candidate.relative_to(root).as_posix())


def _conformer_artifact_candidates(
    result: ConformerBatchResult,
) -> tuple[tuple[str, str, str | None], ...]:
    return (
        ("crossminer-conformers", "crossminer_conformer_ensemble", result.ensemble_sdf_path),
        (
            "crossminer-conformer-manifest",
            "crossminer_conformer_manifest",
            result.manifest_parquet_path,
        ),
        (
            "crossminer-conformer-manifest-xlsx",
            "crossminer_conformer_manifest_xlsx",
            result.manifest_xlsx_path,
        ),
        ("crossminer-conformers-mol2", "crossminer_conformer_mol2", result.mol2_path),
    )
