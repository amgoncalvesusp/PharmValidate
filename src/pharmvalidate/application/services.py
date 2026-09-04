from __future__ import annotations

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
from .molecular import MolecularWorkflowService, run_conformer_job_command


class WorkflowService(MolecularWorkflowService):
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
