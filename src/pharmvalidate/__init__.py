"""Public API, resolving scientific dependencies only when their names are used."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from .version import __version__

if TYPE_CHECKING:
    from .adapters import (
        Smiles2DockingImportError,
        Smiles2DockingImportMapping,
        Smiles2DockingImportResult,
        export_smiles2docking_input,
        import_smiles2docking_results,
    )
    from .application import (
        BatchDatasetResult,
        BatchRunCommand,
        BatchRunResult,
        BuildWorkflowCommand,
        BuildWorkflowResult,
        ConformerBatchCommand,
        ConformerBatchOutcome,
        CrossMinerArtifactExposureCommand,
        CrossMinerArtifactExposureOutcome,
        DataContract,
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
        WorkflowDependencyError,
        WorkflowModuleCommand,
        WorkflowModuleResult,
        WorkflowNode,
        WorkflowPlan,
        WorkflowService,
        WorkflowState,
        build_workflow,
        build_workflow_for_modules,
        execute_workflow,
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

__all__ = [
    "BatchDatasetResult",
    "BatchRunCommand",
    "BatchRunResult",
    "BuildWorkflowCommand",
    "BuildWorkflowResult",
    "ConformerBatchCommand",
    "ConformerBatchOutcome",
    "CrossMinerArtifactExposureCommand",
    "CrossMinerArtifactExposureOutcome",
    "DataContract",
    "DecoyAuditCommand",
    "DecoyAuditOutcome",
    "MoleculeImportCommand",
    "MoleculeImportOutcome",
    "ParentCollapseCommand",
    "ParentCollapseOutcome",
    "PharmacophoreImportCommand",
    "PharmacophoreImportOutcome",
    "RocAnalysisCommand",
    "RocAnalysisOutcome",
    "RunRecipeCommand",
    "RunRecipeResult",
    "Smiles2DockingImportError",
    "Smiles2DockingImportMapping",
    "Smiles2DockingImportResult",
    "WorkflowDependencyError",
    "WorkflowModuleCommand",
    "WorkflowModuleResult",
    "WorkflowNode",
    "WorkflowPlan",
    "WorkflowState",
    "WorkflowService",
    "__version__",
    "build_workflow_for_modules",
    "build_workflow",
    "execute_workflow",
    "expose_crossminer_artifacts",
    "export_smiles2docking_input",
    "import_smiles2docking_results",
    "run_batch",
    "run_build_workflow",
    "run_conformer_batch_command",
    "run_decoy_audit_command",
    "run_molecule_import_command",
    "run_parent_collapse_command",
    "run_pharmacophore_import_command",
    "run_recipe",
    "run_roc_analysis_command",
    "run_workflow_module",
]

_ADAPTER_EXPORTS = frozenset(
    {
        "Smiles2DockingImportError",
        "Smiles2DockingImportMapping",
        "Smiles2DockingImportResult",
        "export_smiles2docking_input",
        "import_smiles2docking_results",
    }
)


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = ".adapters" if name in _ADAPTER_EXPORTS else ".application"
    return getattr(import_module(module, __name__), name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
