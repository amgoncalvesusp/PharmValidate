from __future__ import annotations

from typing import TYPE_CHECKING

from pharmvalidate.datasets import ActiveSelectionResult, DecoyAuditResult, DecoySelectionResult
from pharmvalidate.domain import DatasetAuditResult, PharmacophoreImportResult
from pharmvalidate.jobs.cancellation import CancellationToken
from pharmvalidate.jobs.manager import JobManager
from pharmvalidate.jobs.models import DispatchMode, JobSnapshot

from .commands import (
    BatchRunCommand,
    BatchRunResult,
    BuildWorkflowCommand,
    BuildWorkflowResult,
    ConformerBatchCommand,
    ConformerBatchOutcome,
    CrossMinerArtifactExposureCommand,
    CrossMinerArtifactExposureOutcome,
    DecoyAuditCommand,
    DecoyAuditOutcome,
    MoleculeImportCommand,
    MoleculeImportOutcome,
    ParentCollapseCommand,
    ParentCollapseOutcome,
    PharmacophoreImportCommand,
    PharmacophoreImportOutcome,
    RocAnalysisCommand,
    RocAnalysisOutcome,
    RunRecipeCommand,
    RunRecipeResult,
    WorkflowModuleCommand,
    WorkflowModuleResult,
    expose_crossminer_artifacts,
    run_batch,
    run_build_workflow,
    run_conformer_batch_command,
    run_decoy_audit_command,
    run_molecule_import_command,
    run_parent_collapse_command,
    run_pharmacophore_import_command,
    run_recipe,
    run_roc_analysis_command,
    run_workflow_module,
)
from .data_quality import (
    ActiveSelectionPresentation,
    DataQualityGateCommand,
    DataQualityGateSnapshot,
    DataQualityWarningReviewCommand,
    DatasetAuditPresentation,
    DecoyAuditPresentation,
    GenericPharmacophoreImportCommand,
    PharmacophoreImportPresentation,
    build_data_quality_gate,
    present_active_selection,
    present_dataset_audit,
    present_decoy_audit,
    present_pharmacophore_import,
    review_data_quality_warnings,
    run_generic_pharmacophore_import,
)
from .molecular import MolecularWorkflowService, run_conformer_job_command

if TYPE_CHECKING:
    from pharmvalidate.domain.plots import PlotSpecification
    from pharmvalidate.domain.validation import ConfusionMetrics, ThresholdResult

    from .plot_editor import (
        PlotDataExportCommand,
        PlotDataExportOutcome,
        PlotEditCommand,
        PlotExportCommand,
        PlotExportOutcome,
        PlotPreviewCommand,
        PlotPreviewOutcome,
    )
    from .validation_workspace import (
        HitStatusClassificationCommand,
        ModelComparisonBundle,
        ModelComparisonPresentation,
        ThresholdSelectionCommand,
        ValidationWorkspaceCommand,
        ValidationWorkspacePresentation,
    )


class WorkflowService(MolecularWorkflowService):
    def edit_plot_specification(self, command: PlotEditCommand) -> PlotSpecification:
        from .plot_editor import build_plot_specification

        return build_plot_specification(command)

    def preview_plot(self, command: PlotPreviewCommand) -> PlotPreviewOutcome:
        from .plot_editor import PlotApplicationService

        return PlotApplicationService().preview_plot(command)

    def export_plot(self, command: PlotExportCommand) -> PlotExportOutcome:
        from .plot_editor import PlotApplicationService

        return PlotApplicationService().export_plot(command)

    def export_plot_data(self, command: PlotDataExportCommand) -> PlotDataExportOutcome:
        from .plot_editor import PlotApplicationService

        return PlotApplicationService().export_plot_data(command)

    def present_validation_workspace(
        self,
        command: ValidationWorkspaceCommand,
    ) -> ValidationWorkspacePresentation:
        from .validation_workspace import (
            HitStatusClassificationCommand,
            present_validation_workspace,
        )

        if command.input_data.valid_score_count == 0 and command.classification_result is None:
            metrics = self.classify_validation_hit_status(
                HitStatusClassificationCommand(input_data=command.input_data)
            )
            command = command.model_copy(update={"classification_result": metrics})
        return present_validation_workspace(command)

    def classify_validation_hit_status(
        self,
        command: HitStatusClassificationCommand,
    ) -> ConfusionMetrics:
        from .validation_workspace import classify_workspace_hit_status

        return classify_workspace_hit_status(command)

    def select_validation_threshold(
        self,
        command: ThresholdSelectionCommand,
    ) -> ThresholdResult:
        from .validation_workspace import select_workspace_threshold

        return select_workspace_threshold(command)

    def present_model_comparison(
        self,
        bundle: ModelComparisonBundle,
    ) -> ModelComparisonPresentation:
        from .validation_workspace import present_model_comparison

        return present_model_comparison(bundle)

    def present_dataset_audit(self, result: DatasetAuditResult) -> DatasetAuditPresentation:
        return present_dataset_audit(result)

    def present_active_selection(
        self, result: ActiveSelectionResult
    ) -> ActiveSelectionPresentation:
        return present_active_selection(result)

    def present_decoy_audit(
        self,
        result: DecoyAuditResult,
        selection: DecoySelectionResult | None = None,
    ) -> DecoyAuditPresentation:
        return present_decoy_audit(result, selection)

    def present_pharmacophore_import(
        self,
        result: PharmacophoreImportResult,
    ) -> PharmacophoreImportPresentation:
        return present_pharmacophore_import(result)

    def build_data_quality_gate(
        self,
        command: DataQualityGateCommand,
    ) -> DataQualityGateSnapshot:
        return build_data_quality_gate(command)

    def review_data_quality_warnings(
        self,
        command: DataQualityWarningReviewCommand,
    ) -> DataQualityGateSnapshot:
        return review_data_quality_warnings(command)

    def import_generic_pharmacophore(
        self,
        command: GenericPharmacophoreImportCommand,
    ) -> PharmacophoreImportOutcome:
        return run_generic_pharmacophore_import(command)

    def build_plan(self, command: BuildWorkflowCommand) -> BuildWorkflowResult:
        return run_build_workflow(command)

    def plan_module(self, command: WorkflowModuleCommand) -> WorkflowModuleResult:
        return run_workflow_module(command)

    def run_recipe(self, command: RunRecipeCommand) -> RunRecipeResult:
        return run_recipe(command)

    def run_batch(self, command: BatchRunCommand) -> BatchRunResult:
        return run_batch(command)

    def analyze_roc(self, command: RocAnalysisCommand) -> RocAnalysisOutcome:
        return run_roc_analysis_command(command)

    def audit_decoys(self, command: DecoyAuditCommand) -> DecoyAuditOutcome:
        return run_decoy_audit_command(command)

    def collapse_parents(self, command: ParentCollapseCommand) -> ParentCollapseOutcome:
        return run_parent_collapse_command(command)

    def import_molecules(self, command: MoleculeImportCommand) -> MoleculeImportOutcome:
        return run_molecule_import_command(command)

    def import_pharmacophore(
        self,
        command: PharmacophoreImportCommand,
    ) -> PharmacophoreImportOutcome:
        return run_pharmacophore_import_command(command)

    def run_conformer_batch(
        self,
        command: ConformerBatchCommand,
        *,
        cancellation_token: CancellationToken,
    ) -> ConformerBatchOutcome:
        return run_conformer_batch_command(command, cancellation_token=cancellation_token)

    def expose_crossminer(
        self,
        command: CrossMinerArtifactExposureCommand,
    ) -> CrossMinerArtifactExposureOutcome:
        return expose_crossminer_artifacts(command)


class ConformerJobService:
    """Submit resumable conformer commands through the shared JobManager protocol."""

    def __init__(
        self,
        *,
        max_workers: int | str = "auto",
        manager: JobManager | None = None,
    ) -> None:
        self._manager = manager or JobManager(max_workers=max_workers)

    def submit(self, command: ConformerBatchCommand) -> str:
        from .job_persistence import persist_conformer_command

        persist_conformer_command(command)
        return self._manager.submit(
            "conformer.batch",
            run_conformer_job_command,
            args=(command,),
            dispatch=DispatchMode.AUTO,
            total_units=len(command.records),
        )

    def resume(self, command: ConformerBatchCommand) -> str:
        return self.submit(command)

    def cancel(self, job_id: str) -> JobSnapshot:
        return self._manager.cancel(job_id)

    def status(self, job_id: str) -> JobSnapshot:
        return self._manager.status(job_id)

    def shutdown(self, *, wait: bool = True) -> None:
        self._manager.shutdown(wait=wait)


__all__ = ["ConformerJobService", "WorkflowService"]
