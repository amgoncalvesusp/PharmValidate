from __future__ import annotations

from .commands import (
    BatchRunCommand,
    BatchRunResult,
    BuildWorkflowCommand,
    BuildWorkflowResult,
    RunRecipeCommand,
    RunRecipeResult,
    WorkflowModuleCommand,
    WorkflowModuleResult,
    run_batch,
    run_build_workflow,
    run_recipe,
    run_workflow_module,
)


class WorkflowService:
    def build_plan(self, command: BuildWorkflowCommand) -> BuildWorkflowResult:
        return run_build_workflow(command)

    def plan_module(self, command: WorkflowModuleCommand) -> WorkflowModuleResult:
        return run_workflow_module(command)

    def run_recipe(self, command: RunRecipeCommand) -> RunRecipeResult:
        return run_recipe(command)

    def run_batch(self, command: BatchRunCommand) -> BatchRunResult:
        return run_batch(command)


__all__ = ["WorkflowService"]
