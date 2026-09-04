from __future__ import annotations

import ast
import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton

from pharmvalidate.application.workflows import WorkflowPlan, build_workflow
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.workflow_builder import WorkflowBuilder


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


@pytest.fixture
def builder(qapp: QApplication) -> Iterator[WorkflowBuilder]:
    widget = WorkflowBuilder()
    widget.show()
    qapp.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def _combo(widget: WorkflowBuilder, object_name: str) -> QComboBox:
    combo = widget.findChild(QComboBox, object_name)
    assert combo is not None
    return combo


def _button(widget: WorkflowBuilder, object_name: str) -> QPushButton:
    button = widget.findChild(QPushButton, object_name)
    assert button is not None
    return button


def _label(widget: WorkflowBuilder, object_name: str) -> QLabel:
    label = widget.findChild(QLabel, object_name)
    assert label is not None
    return label


def test_pharmacophore_results_to_report_maps_exact_canonical_plan(
    builder: WorkflowBuilder,
) -> None:
    assert builder.set_contracts("pharmacophore_results_table", "report_artifact")
    assert builder.set_node_state("pharmacophore_results_import", "imported")

    expected = build_workflow(
        "pharmacophore_results_table",
        "report_artifact",
        imported_nodes=("pharmacophore_results_import",),
    )

    assert builder.workflow_plan == expected
    assert WorkflowPlan.model_validate_json(builder.workflow_plan.model_dump_json()) == expected
    assert _combo(builder, "workflowNodeState__conformer_generation").currentData() == "skip"
    assert _combo(builder, "workflowNodeState__pharmacophore_results_import").currentData() == (
        "imported"
    )


def test_node_states_and_contract_guidance_are_visible_inline(
    builder: WorkflowBuilder,
) -> None:
    builder.set_contracts("pharmacophore_results_table", "report_artifact")
    builder.set_node_state("pharmacophore_results_import", "imported")

    imported = _combo(builder, "workflowNodeState__pharmacophore_results_import")
    skipped = _combo(builder, "workflowNodeState__conformer_generation")
    guidance = _label(builder, "workflowNodeExplanation__pharmacophore_results_import")
    skipped_guidance = _label(builder, "workflowNodeExplanation__conformer_generation")

    assert [imported.itemText(index) for index in range(imported.count())] == [
        "Run",
        "Imported / Already available",
        "Skip",
    ]
    assert guidance.isVisible()
    assert "Imported / Already available" in guidance.text()
    assert "pharmacophore_import_result" in guidance.text()
    assert "provenance" in guidance.text()
    assert "observations" in guidance.text()
    assert "pharmacophore_results_table" in guidance.text()
    assert "artifact_id" in guidance.text()
    assert "Skip" in skipped_guidance.text()
    assert "not required" in skipped_guidance.text().lower()
    assert not skipped.isEnabled()


@pytest.mark.parametrize(
    ("button_name", "start", "end"),
    (
        ("presetMoleculesToConformersButton", "raw_structure_file", "conformer_ensembles"),
        (
            "presetPharmacophoreToReportButton",
            "pharmacophore_results_table",
            "report_artifact",
        ),
        ("presetRocReadyToFiguresButton", "roc_ready_table", "figure_artifacts"),
        ("presetStandaloneToolButton", "active_decoy_dataset", "decoy_audit_result"),
    ),
)
def test_one_click_presets_produce_exact_canonical_plans(
    builder: WorkflowBuilder,
    button_name: str,
    start: str,
    end: str,
) -> None:
    changed: list[WorkflowPlan] = []
    builder.plan_changed.connect(changed.append)

    _button(builder, button_name).click()

    assert builder.workflow_plan == build_workflow(start, end)
    assert changed[-1] == builder.workflow_plan
    assert _combo(builder, "workflowStartCombo").currentData() == start
    assert _combo(builder, "workflowEndCombo").currentData() == end


def test_invalid_skip_is_rejected_with_missing_fields_inline(
    builder: WorkflowBuilder,
) -> None:
    builder.set_contracts("pharmacophore_results_table", "report_artifact")
    original = builder.workflow_plan

    assert not builder.set_node_state("parent_results_collapse", "skip")

    error = _label(builder, "workflowValidationMessage")
    explanation = _label(builder, "workflowNodeExplanation__parent_results_collapse")
    state = _combo(builder, "workflowNodeState__parent_results_collapse")
    assert builder.workflow_plan is original
    assert state.currentData() == "run"
    assert error.isVisible()
    assert "parent_molecule_id" in error.text()
    assert "experimental_class" in explanation.text()
    assert "score_direction" in explanation.text()


def test_impossible_contract_pair_reverts_selectors_without_stale_state(
    builder: WorkflowBuilder,
) -> None:
    original = builder.workflow_plan

    assert not builder.set_contracts("active_decoy_dataset", "report_artifact")

    assert builder.workflow_plan is original
    assert _combo(builder, "workflowStartCombo").currentData() == original.start
    assert _combo(builder, "workflowEndCombo").currentData() == original.end
    message = _label(builder, "workflowValidationMessage")
    assert "No workflow path" in message.text()
    assert message.isVisible()


def test_incompatible_combobox_change_is_rejected_instead_of_rewriting_other_contract(
    builder: WorkflowBuilder,
) -> None:
    original = builder.workflow_plan
    start = _combo(builder, "workflowStartCombo")

    start.setCurrentIndex(start.findData("active_decoy_dataset"))

    assert builder.workflow_plan is original
    assert start.currentData() == original.start
    assert _combo(builder, "workflowEndCombo").currentData() == original.end
    assert "No workflow path" in _label(builder, "workflowValidationMessage").text()


def test_reset_discards_imported_overrides_and_restores_initial_mapping(
    builder: WorkflowBuilder,
) -> None:
    builder.set_contracts("pharmacophore_results_table", "report_artifact")
    builder.set_node_state("pharmacophore_results_import", "imported")

    builder.reset()

    assert builder.workflow_plan == build_workflow("raw_structure_file", "conformer_ensembles")
    assert not _label(builder, "workflowValidationMessage").isVisible()


def test_combobox_changes_rebuild_through_injected_canonical_builder(
    qapp: QApplication,
) -> None:
    calls: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = []

    def recording_builder(
        start: str,
        end: str,
        *,
        skipped_nodes: tuple[str, ...] = (),
        imported_nodes: tuple[str, ...] = (),
    ) -> WorkflowPlan:
        calls.append((start, end, skipped_nodes, imported_nodes))
        return build_workflow(
            start,
            end,
            skipped_nodes=skipped_nodes,
            imported_nodes=imported_nodes,
        )

    widget = WorkflowBuilder(plan_builder=recording_builder)
    widget.show()
    qapp.processEvents()
    calls.clear()

    start = _combo(widget, "workflowStartCombo")
    end = _combo(widget, "workflowEndCombo")
    start.setCurrentIndex(start.findData("prepared_molecules"))
    end.setCurrentIndex(end.findData("pharmacophore_export_table"))

    assert calls[-1] == ("prepared_molecules", "pharmacophore_export_table", (), ())
    assert widget.workflow_plan == build_workflow(
        "prepared_molecules", "pharmacophore_export_table"
    )
    widget.close()
    widget.deleteLater()


def test_node_state_combobox_rebuilds_the_canonical_plan(builder: WorkflowBuilder) -> None:
    builder.set_contracts("pharmacophore_results_table", "report_artifact")
    state = _combo(builder, "workflowNodeState__pharmacophore_results_import")

    state.setCurrentIndex(state.findData("imported"))

    assert builder.workflow_plan == build_workflow(
        "pharmacophore_results_table",
        "report_artifact",
        imported_nodes=("pharmacophore_results_import",),
    )


def test_workflow_builder_defers_application_imports() -> None:
    source_path = (
        Path(__file__).parents[2] / "src" / "pharmvalidate" / "gui" / "workflow_builder.py"
    )
    tree = ast.parse(source_path.read_text(encoding="utf-8"))

    top_level_application_imports = [
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith("pharmvalidate.application")
    ]

    assert top_level_application_imports == []
