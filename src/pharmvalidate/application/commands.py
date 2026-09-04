from __future__ import annotations

from pharmvalidate.domain.ids import FrozenDomainModel

from .workflows import WorkflowPlan, build_workflow


class BuildWorkflowCommand(FrozenDomainModel):
    start: str
    end: str
    skipped_nodes: tuple[str, ...] = ()
    imported_nodes: tuple[str, ...] = ()


class BuildWorkflowResult(FrozenDomainModel):
    plan: WorkflowPlan
    output_contracts: tuple[str, ...]


def run_build_workflow(command: BuildWorkflowCommand) -> BuildWorkflowResult:
    plan = build_workflow(
        command.start,
        command.end,
        skipped_nodes=command.skipped_nodes,
        imported_nodes=command.imported_nodes,
    )
    return BuildWorkflowResult(plan=plan, output_contracts=plan.output_contracts)


__all__ = [
    "BuildWorkflowCommand",
    "BuildWorkflowResult",
    "run_build_workflow",
]
