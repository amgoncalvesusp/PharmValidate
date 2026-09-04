from __future__ import annotations

from .commands import BuildWorkflowCommand, BuildWorkflowResult, run_build_workflow


class WorkflowService:
    def build_plan(self, command: BuildWorkflowCommand) -> BuildWorkflowResult:
        return run_build_workflow(command)


__all__ = ["WorkflowService"]
