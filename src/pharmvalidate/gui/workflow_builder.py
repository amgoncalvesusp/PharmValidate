from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Literal, Protocol, cast

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from pharmvalidate.application.workflows import WorkflowPlan, WorkflowState

ContractId = Literal[
    "raw_structure_file",
    "prepared_molecules",
    "conformer_ensembles",
    "pharmacophore_export_table",
    "pharmacophore_results_table",
    "pharmacophore_import_result",
    "roc_ready_table",
    "roc_result",
    "figure_artifacts",
    "report_artifact",
    "active_decoy_dataset",
    "decoy_audit_result",
]


class WorkflowPlanBuilder(Protocol):
    def __call__(
        self,
        start: str,
        end: str,
        *,
        skipped_nodes: tuple[str, ...] = (),
        imported_nodes: tuple[str, ...] = (),
    ) -> WorkflowPlan: ...


@dataclass(frozen=True, slots=True)
class _ContractChoice:
    contract_id: ContractId
    label: str


@dataclass(frozen=True, slots=True)
class _Preset:
    preset_id: str
    label: str
    object_name: str
    start: ContractId
    end: ContractId


@dataclass(frozen=True, slots=True)
class _NodeRow:
    node_id: str
    container: QGroupBox
    state: QComboBox
    explanation: QLabel


_CONTRACT_CHOICES = (
    _ContractChoice("raw_structure_file", "Molecules"),
    _ContractChoice("prepared_molecules", "Prepared Molecules"),
    _ContractChoice("conformer_ensembles", "Conformers"),
    _ContractChoice("pharmacophore_export_table", "CrossMiner Export"),
    _ContractChoice("pharmacophore_results_table", "Pharmacophore Results"),
    _ContractChoice("pharmacophore_import_result", "Imported Pharmacophore Results"),
    _ContractChoice("roc_ready_table", "ROC-ready Dataset"),
    _ContractChoice("roc_result", "Validation"),
    _ContractChoice("figure_artifacts", "Figures"),
    _ContractChoice("report_artifact", "Report"),
    _ContractChoice("active_decoy_dataset", "Active / Decoy Dataset"),
    _ContractChoice("decoy_audit_result", "Decoy Audit"),
)

_PRESETS = (
    _Preset(
        "molecules_to_conformers",
        "Molecules → Conformers",
        "presetMoleculesToConformersButton",
        "raw_structure_file",
        "conformer_ensembles",
    ),
    _Preset(
        "pharmacophore_results_to_report",
        "Pharmacophore Results → Validation / Report",
        "presetPharmacophoreToReportButton",
        "pharmacophore_results_table",
        "report_artifact",
    ),
    _Preset(
        "roc_ready_to_figures",
        "ROC-ready Dataset → Figures",
        "presetRocReadyToFiguresButton",
        "roc_ready_table",
        "figure_artifacts",
    ),
    _Preset(
        "standalone_tool",
        "Standalone Tool: Decoy Audit",
        "presetStandaloneToolButton",
        "active_decoy_dataset",
        "decoy_audit_result",
    ),
)

_STATE_CHOICES: tuple[tuple[str, str], ...] = (
    ("Run", "run"),
    ("Imported / Already available", "imported"),
    ("Skip", "skip"),
)
_DEFAULT_START: ContractId = "raw_structure_file"
_DEFAULT_END: ContractId = "conformer_ensembles"


class WorkflowBuilder(QWidget):
    plan_changed = Signal(object)
    validation_failed = Signal(str)

    def __init__(
        self,
        *,
        plan_builder: WorkflowPlanBuilder | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("workflowBuilder")
        self.setAccessibleName("Visual workflow builder")
        self._build_plan = plan_builder or _load_plan_builder()
        self._plan = self._build_plan(_DEFAULT_START, _DEFAULT_END)
        self._rows: tuple[_NodeRow, ...] = ()
        self._start_combo = _contract_combo("workflowStartCombo", "Workflow start")
        self._end_combo = _contract_combo("workflowEndCombo", "Workflow end")
        self._message = _validation_message(self)
        self._build_ui()
        self._connect_signals()
        self._render_plan(clear_error=True)

    @property
    def workflow_plan(self) -> WorkflowPlan:
        return self._plan

    @property
    def plan(self) -> WorkflowPlan:
        return self._plan

    def set_contracts(self, start: str, end: str) -> bool:
        return self._attempt_plan(start, end, skipped=(), imported=())

    def set_node_state(self, node_id: str, state: str) -> bool:
        row = self._find_row(node_id)
        if state not in {item[1] for item in _STATE_CHOICES}:
            return self._reject(ValueError(f"Unknown workflow state '{state}'."), row)
        active = node_id in self._plan.active_node_ids
        if not active and state != "skip":
            error = ValueError(f"Node '{node_id}' is not on the selected workflow path.")
            return self._reject(error, row)
        skipped, imported = self._state_overrides(node_id, cast("WorkflowState", state))
        return self._attempt_plan(
            self._plan.start,
            self._plan.end,
            skipped=skipped,
            imported=imported,
            source_row=row,
        )

    def apply_preset(self, preset_id: str) -> bool:
        preset = next((item for item in _PRESETS if item.preset_id == preset_id), None)
        if preset is None:
            return self._reject(ValueError(f"Unknown workflow preset '{preset_id}'."))
        return self._attempt_plan(preset.start, preset.end, skipped=(), imported=(), force=True)

    def reset(self) -> None:
        self._attempt_plan(_DEFAULT_START, _DEFAULT_END, skipped=(), imported=(), force=True)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = QLabel("Build a Validation Workflow", self)
        title.setObjectName("workflowBuilderTitle")
        layout.addWidget(title)
        layout.addLayout(self._contract_controls())
        layout.addWidget(self._preset_group())
        layout.addWidget(self._message)
        layout.addWidget(self._node_scroll(), 1)

    def _contract_controls(self) -> QGridLayout:
        controls = QGridLayout()
        start_label = QLabel("Start", self)
        start_label.setBuddy(self._start_combo)
        end_label = QLabel("End", self)
        end_label.setBuddy(self._end_combo)
        controls.addWidget(start_label, 0, 0)
        controls.addWidget(self._start_combo, 0, 1)
        controls.addWidget(end_label, 0, 2)
        controls.addWidget(self._end_combo, 0, 3)
        return controls

    def _preset_group(self) -> QGroupBox:
        group = QGroupBox("One-click examples", self)
        group.setObjectName("workflowPresetGroup")
        layout = QHBoxLayout(group)
        for preset in _PRESETS:
            button = QPushButton(preset.label, group)
            button.setObjectName(preset.object_name)
            button.setAccessibleDescription(f"Apply the {preset.label} workflow preset")
            button.clicked.connect(partial(self.apply_preset, preset.preset_id))
            layout.addWidget(button)
        return group

    def _node_scroll(self) -> QScrollArea:
        scroll = QScrollArea(self)
        scroll.setObjectName("workflowNodeScrollArea")
        scroll.setWidgetResizable(True)
        contents = QWidget(scroll)
        contents.setObjectName("workflowNodeList")
        layout = QVBoxLayout(contents)
        rows: list[_NodeRow] = []
        for node in self._plan.nodes:
            row = _make_node_row(node.node_id, node.label, contents)
            row.state.currentIndexChanged.connect(partial(self._on_state_changed, row.node_id))
            rows.append(row)
            layout.addWidget(row.container)
        layout.addStretch(1)
        self._rows = tuple(rows)
        scroll.setWidget(contents)
        return scroll

    def _connect_signals(self) -> None:
        self._start_combo.currentIndexChanged.connect(self._on_start_changed)
        self._end_combo.currentIndexChanged.connect(self._on_end_changed)

    def _on_start_changed(self) -> None:
        start = str(self._start_combo.currentData())
        end = str(self._end_combo.currentData())
        if self._try_contract_change(start, end):
            return
        self._choose_compatible(start=start, choices=self._end_combo)

    def _on_end_changed(self) -> None:
        start = str(self._start_combo.currentData())
        end = str(self._end_combo.currentData())
        if self._try_contract_change(start, end):
            return
        self._choose_compatible(end=end, choices=self._start_combo)

    def _on_state_changed(self, node_id: str, _index: int = -1) -> None:
        row = self._find_row(node_id)
        self.set_node_state(node_id, str(row.state.currentData()))

    def _try_contract_change(self, start: str, end: str) -> bool:
        try:
            plan = self._build_plan(start, end)
        except (TypeError, ValueError):
            return False
        self._accept(plan)
        return True

    def _choose_compatible(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        choices: QComboBox,
    ) -> None:
        last_error: Exception = ValueError("No compatible workflow contract was found.")
        for index in range(choices.count()):
            candidate = str(choices.itemData(index))
            candidate_start = start or candidate
            candidate_end = end or candidate
            try:
                plan = self._build_plan(candidate_start, candidate_end)
            except (TypeError, ValueError) as error:
                last_error = error
                continue
            self._accept(plan)
            return
        self._reject(last_error)

    def _attempt_plan(
        self,
        start: str,
        end: str,
        *,
        skipped: tuple[str, ...],
        imported: tuple[str, ...],
        source_row: _NodeRow | None = None,
        force: bool = False,
    ) -> bool:
        try:
            plan = self._build_plan(
                start,
                end,
                skipped_nodes=skipped,
                imported_nodes=imported,
            )
        except (TypeError, ValueError) as error:
            return self._reject(error, source_row)
        self._accept(plan, force=force)
        return True

    def _accept(self, plan: WorkflowPlan, *, force: bool = False) -> None:
        changed = plan != self._plan
        self._plan = plan
        self._render_plan(clear_error=True)
        if changed or force:
            self.plan_changed.emit(plan)

    def _reject(self, error: Exception, row: _NodeRow | None = None) -> bool:
        self._render_plan(clear_error=False)
        message = str(error)
        self._message.setText(message)
        self._message.show()
        if row is not None:
            row.explanation.setText(f"Unmet input contract — {message}")
        self.validation_failed.emit(message)
        return False

    def _render_plan(self, *, clear_error: bool) -> None:
        _set_combo_data(self._start_combo, self._plan.start)
        _set_combo_data(self._end_combo, self._plan.end)
        active = set(self._plan.active_node_ids)
        for node in self._plan.nodes:
            row = self._find_row(node.node_id)
            _set_combo_data(row.state, node.state)
            row.state.setEnabled(node.node_id in active)
            row.explanation.setText(_node_explanation(node, node.node_id in active))
        if clear_error:
            self._message.clear()
            self._message.hide()

    def _state_overrides(
        self,
        node_id: str,
        requested: WorkflowState,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        states = {
            item.node_id: requested if item.node_id == node_id else item.state
            for item in self._plan.nodes
            if item.node_id in self._plan.active_node_ids
        }
        skipped = tuple(item for item in self._plan.active_node_ids if states[item] == "skip")
        imported = tuple(item for item in self._plan.active_node_ids if states[item] == "imported")
        return skipped, imported

    def _find_row(self, node_id: str) -> _NodeRow:
        row = next((item for item in self._rows if item.node_id == node_id), None)
        if row is None:
            raise ValueError(f"Unknown workflow node '{node_id}'.")
        return row


def _load_plan_builder() -> WorkflowPlanBuilder:
    from pharmvalidate.application.workflows import build_workflow

    return build_workflow


def _contract_combo(object_name: str, accessible_name: str) -> QComboBox:
    combo = QComboBox()
    combo.setObjectName(object_name)
    combo.setAccessibleName(accessible_name)
    for choice in _CONTRACT_CHOICES:
        combo.addItem(choice.label, choice.contract_id)
    return combo


def _validation_message(parent: QWidget) -> QLabel:
    message = QLabel(parent)
    message.setObjectName("workflowValidationMessage")
    message.setAccessibleName("Workflow validation message")
    message.setWordWrap(True)
    message.hide()
    return message


def _make_node_row(node_id: str, label: str, parent: QWidget) -> _NodeRow:
    container = QGroupBox(label, parent)
    container.setObjectName(f"workflowNode__{node_id}")
    layout = QGridLayout(container)
    state = QComboBox(container)
    state.setObjectName(f"workflowNodeState__{node_id}")
    state.setAccessibleName(f"State for {label}")
    for text, value in _STATE_CHOICES:
        state.addItem(text, value)
    explanation = QLabel(container)
    explanation.setObjectName(f"workflowNodeExplanation__{node_id}")
    explanation.setAccessibleName(f"Input contract explanation for {label}")
    explanation.setWordWrap(True)
    layout.addWidget(state, 0, 0)
    layout.addWidget(explanation, 0, 1, 1, 3)
    return _NodeRow(node_id, container, state, explanation)


def _set_combo_data(combo: QComboBox, value: str) -> None:
    index = combo.findData(value)
    if index < 0:
        raise ValueError(f"Combo box {combo.objectName()!r} does not support {value!r}.")
    blocker = QSignalBlocker(combo)
    combo.setCurrentIndex(index)
    del blocker


def _node_explanation(node: object, active: bool) -> str:
    state = str(getattr(node, "state"))
    if not active:
        return "Skip — Not required for the selected Start and End contracts."
    contracts = tuple(getattr(node, "produced_contracts"))
    if state == "imported":
        fields = _required_fields(contracts)
        return "Imported / Already available — Expected output fields: " + fields
    requirements = tuple(getattr(node, "required_contracts"))
    fields = _required_fields(requirements)
    missing = tuple(getattr(node, "missing_contract_fields"))
    suffix = f" Unmet fields: {', '.join(missing)}." if missing else ""
    return f"Run — Required input fields: {fields}.{suffix}"


def _required_fields(contracts: tuple[object, ...]) -> str:
    fields = tuple(
        str(field)
        for contract in contracts
        for field in tuple(getattr(contract, "required_fields"))
    )
    return ", ".join(fields) if fields else "none"


__all__ = ["WorkflowBuilder", "WorkflowPlanBuilder"]
