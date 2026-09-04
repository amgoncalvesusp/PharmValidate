from __future__ import annotations

import sys
from typing import Any, cast, get_args

import pytest

import pharmvalidate
from pharmvalidate.application.commands import BuildWorkflowCommand
from pharmvalidate.application.services import WorkflowService
from pharmvalidate.application.workflows import (
    WorkflowDependencyError,
    build_workflow,
)


def _states(plan) -> dict[str, str]:
    return {node.node_id: node.state for node in plan.nodes}


def test_build_workflow_supports_arbitrary_start_and_end_examples() -> None:
    conformers = build_workflow("raw_structure_file", "conformer_ensembles")
    assert _states(conformers)["molecule_conversion"] == "run"
    assert _states(conformers)["conformer_generation"] == "run"
    assert _states(conformers)["crossminer_artifact_exposure"] == "skip"

    export = build_workflow("prepared_molecules", "pharmacophore_export_table")
    assert _states(export)["molecule_conversion"] == "skip"
    assert _states(export)["conformer_generation"] == "run"
    assert _states(export)["crossminer_artifact_exposure"] == "run"

    report = build_workflow("pharmacophore_results_table", "report_artifact")
    assert _states(report)["pharmacophore_results_import"] == "run"
    assert _states(report)["parent_results_collapse"] == "run"
    assert _states(report)["roc_analysis"] == "run"
    assert _states(report)["report_generation"] == "run"

    figures = build_workflow("roc_ready_table", "figure_artifacts")
    assert _states(figures)["roc_analysis"] == "run"
    assert _states(figures)["figure_generation"] == "run"
    assert _states(figures)["report_generation"] == "skip"

    decoys = build_workflow("active_decoy_dataset", "decoy_audit_result")
    assert _states(decoys)["decoy_audit"] == "run"
    assert _states(decoys)["roc_analysis"] == "skip"


def test_build_workflow_accepts_imported_nodes_and_keeps_explicit_states() -> None:
    plan = build_workflow(
        "pharmacophore_results_table",
        "report_artifact",
        imported_nodes=("pharmacophore_results_import",),
    )

    assert _states(plan)["pharmacophore_results_import"] == "imported"
    assert _states(plan)["parent_results_collapse"] == "run"
    assert _states(plan)["roc_analysis"] == "run"


def test_build_workflow_rejects_invalid_explicit_states() -> None:
    with pytest.raises(ValueError, match="both skipped and imported"):
        build_workflow(
            "prepared_molecules",
            "pharmacophore_export_table",
            skipped_nodes=("crossminer_artifact_exposure",),
            imported_nodes=("crossminer_artifact_exposure",),
        )

    with pytest.raises(ValueError, match="active workflow path"):
        build_workflow(
            "prepared_molecules",
            "pharmacophore_export_table",
            imported_nodes=("roc_analysis",),
        )


def test_build_workflow_reports_missing_contract_fields_for_impossible_graph() -> None:
    with pytest.raises(WorkflowDependencyError, match="parent_molecule_id") as error:
        build_workflow(
            "pharmacophore_results_table",
            "report_artifact",
            skipped_nodes=("parent_results_collapse",),
        )

    message = str(error.value)
    assert "experimental_class" in message
    assert "score" in message
    assert "score_direction" in message


def test_build_workflow_rejects_non_string_public_inputs() -> None:
    with pytest.raises(TypeError, match="start contract must be a string"):
        build_workflow(cast(Any, 1), "figure_artifacts")

    with pytest.raises(TypeError, match="entries must be strings"):
        build_workflow(
            "prepared_molecules",
            "pharmacophore_export_table",
            imported_nodes=cast(Any, ("pharmacophore_export", 2)),
        )


def test_workflow_service_runs_without_importing_pyside6() -> None:
    sys.modules.pop("PySide6", None)

    result = WorkflowService().build_plan(
        BuildWorkflowCommand(
            start="roc_ready_table",
            end="figure_artifacts",
        )
    )

    assert "PySide6" not in sys.modules
    assert _states(result.plan)["figure_generation"] == "run"
    assert result.output_contracts == ("figure_artifacts",)


def test_package_exports_workflow_surface_without_importing_pyside6() -> None:
    sys.modules.pop("PySide6", None)

    plan = pharmvalidate.build_workflow("roc_ready_table", "figure_artifacts")

    assert "PySide6" not in sys.modules
    assert _states(plan)["roc_analysis"] == "run"
    assert get_args(pharmvalidate.WorkflowState) == ("run", "imported", "skip")
