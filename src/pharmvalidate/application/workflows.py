from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pharmvalidate.domain.ids import FrozenDomainModel

WorkflowState = Literal["run", "imported", "skip"]


class WorkflowDependencyError(ValueError):
    pass


class WorkflowNode(FrozenDomainModel):
    node_id: str
    label: str
    state: WorkflowState
    required_contracts: tuple[str, ...] = ()
    produced_contracts: tuple[str, ...] = ()
    missing_contract_fields: tuple[str, ...] = ()


class WorkflowPlan(FrozenDomainModel):
    start: str
    end: str
    nodes: tuple[WorkflowNode, ...]
    active_node_ids: tuple[str, ...]
    output_contracts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _NodeDefinition:
    node_id: str
    label: str
    requires: tuple[str, ...]
    produces: tuple[str, ...]


_NODE_DEFINITIONS: tuple[_NodeDefinition, ...] = (
    _NodeDefinition(
        node_id="dataset_audit",
        label="Audit active and decoy datasets",
        requires=("active_decoy_dataset",),
        produces=("dataset_audit_result",),
    ),
    _NodeDefinition(
        node_id="molecule_conversion",
        label="Convert raw structures to prepared molecules",
        requires=("raw_structure_file",),
        produces=("prepared_molecules",),
    ),
    _NodeDefinition(
        node_id="conformer_generation",
        label="Generate conformer ensembles",
        requires=("prepared_molecules",),
        produces=("conformer_ensembles",),
    ),
    _NodeDefinition(
        node_id="pharmacophore_export",
        label="Export prepared molecules for external pharmacophore screening",
        requires=("prepared_molecules",),
        produces=("pharmacophore_export_table",),
    ),
    _NodeDefinition(
        node_id="pharmacophore_results_import",
        label="Import pharmacophore result tables",
        requires=("pharmacophore_results_table",),
        produces=("pharmacophore_import_result",),
    ),
    _NodeDefinition(
        node_id="parent_results_collapse",
        label="Collapse conformer-level pharmacophore observations to parents",
        requires=("pharmacophore_import_result",),
        produces=("roc_ready_table",),
    ),
    _NodeDefinition(
        node_id="roc_analysis",
        label="Run ROC and ranking validation",
        requires=("roc_ready_table",),
        produces=("roc_result",),
    ),
    _NodeDefinition(
        node_id="figure_generation",
        label="Render validation figures",
        requires=("roc_result",),
        produces=("figure_artifacts",),
    ),
    _NodeDefinition(
        node_id="report_generation",
        label="Generate scientific report artifacts",
        requires=("roc_result",),
        produces=("report_artifact",),
    ),
    _NodeDefinition(
        node_id="decoy_audit",
        label="Audit active and decoy datasets",
        requires=("active_decoy_dataset",),
        produces=("decoy_audit_result",),
    ),
)

_NODE_BY_ID = {node.node_id: node for node in _NODE_DEFINITIONS}
_PRODUCERS_BY_CONTRACT: dict[str, tuple[_NodeDefinition, ...]] = {}
for _node in _NODE_DEFINITIONS:
    for _contract in _node.produces:
        _PRODUCERS_BY_CONTRACT.setdefault(_contract, tuple())
        _PRODUCERS_BY_CONTRACT[_contract] = (*_PRODUCERS_BY_CONTRACT[_contract], _node)

_KNOWN_CONTRACTS = frozenset(
    {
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
        "dataset_audit_result",
        "decoy_audit_result",
    }
)
_CONTRACT_FIELDS = {
    "raw_structure_file": ("source_path", "source_format"),
    "prepared_molecules": ("molecule_id", "canonical_smiles", "isomeric_smiles"),
    "conformer_ensembles": ("parent_uuid", "conformer_id", "ensemble_locator"),
    "pharmacophore_export_table": ("molecule_id", "smiles", "parent_uuid"),
    "pharmacophore_results_table": (
        "parent_molecule_id",
        "experimental_class",
        "result_state",
        "score",
        "score_direction",
    ),
    "pharmacophore_import_result": ("observations", "issues", "provenance"),
    "roc_ready_table": (
        "parent_molecule_id",
        "experimental_class",
        "result_state",
        "score",
        "score_direction",
    ),
    "roc_result": ("roc_points", "requested_direction_auc", "input_evidence_sha256"),
    "figure_artifacts": ("figure_paths",),
    "report_artifact": ("report_path",),
    "active_decoy_dataset": ("molecule_id", "experimental_class", "structure"),
    "dataset_audit_result": ("issues", "is_valid", "warning_count"),
    "decoy_audit_result": ("issues", "is_valid", "warning_count"),
}


@dataclass(frozen=True, slots=True)
class _WorkflowModuleDefinition:
    module_id: str
    start_contract: str
    end_contract: str
    anchor_node_id: str
    input_suffixes: tuple[str, ...] = ()


_WORKFLOW_MODULE_DEFINITIONS: tuple[_WorkflowModuleDefinition, ...] = (
    _WorkflowModuleDefinition(
        module_id="chemistry.convert",
        start_contract="raw_structure_file",
        end_contract="prepared_molecules",
        anchor_node_id="molecule_conversion",
        input_suffixes=(".sdf", ".mol", ".mol2", ".pdb"),
    ),
    _WorkflowModuleDefinition(
        module_id="chemistry.conformers",
        start_contract="prepared_molecules",
        end_contract="conformer_ensembles",
        anchor_node_id="conformer_generation",
    ),
    _WorkflowModuleDefinition(
        module_id="datasets.audit",
        start_contract="active_decoy_dataset",
        end_contract="dataset_audit_result",
        anchor_node_id="dataset_audit",
        input_suffixes=(".csv", ".xlsx"),
    ),
    _WorkflowModuleDefinition(
        module_id="datasets.decoys",
        start_contract="active_decoy_dataset",
        end_contract="decoy_audit_result",
        anchor_node_id="decoy_audit",
        input_suffixes=(".csv", ".xlsx"),
    ),
    _WorkflowModuleDefinition(
        module_id="datasets.import",
        start_contract="pharmacophore_results_table",
        end_contract="pharmacophore_import_result",
        anchor_node_id="pharmacophore_results_import",
        input_suffixes=(".csv", ".xlsx"),
    ),
    _WorkflowModuleDefinition(
        module_id="pharmacophore.import",
        start_contract="pharmacophore_results_table",
        end_contract="pharmacophore_import_result",
        anchor_node_id="pharmacophore_results_import",
        input_suffixes=(".csv", ".xlsx"),
    ),
    _WorkflowModuleDefinition(
        module_id="validation.roc",
        start_contract="roc_ready_table",
        end_contract="roc_result",
        anchor_node_id="roc_analysis",
    ),
    _WorkflowModuleDefinition(
        module_id="reporting.figures",
        start_contract="roc_result",
        end_contract="figure_artifacts",
        anchor_node_id="figure_generation",
    ),
    _WorkflowModuleDefinition(
        module_id="reporting.report",
        start_contract="roc_result",
        end_contract="report_artifact",
        anchor_node_id="report_generation",
    ),
)
_WORKFLOW_MODULES_BY_ID = {item.module_id: item for item in _WORKFLOW_MODULE_DEFINITIONS}


def build_workflow(
    start: str,
    end: str,
    *,
    skipped_nodes: tuple[str, ...] = (),
    imported_nodes: tuple[str, ...] = (),
) -> WorkflowPlan:
    _require_known_contract(start, field_name="start")
    _require_known_contract(end, field_name="end")
    skipped = _normalize_node_ids(skipped_nodes, field_name="skipped_nodes")
    imported = _normalize_node_ids(imported_nodes, field_name="imported_nodes")
    overlap = set(skipped) & set(imported)
    if overlap:
        duplicated = ", ".join(sorted(overlap))
        raise ValueError(f"Nodes cannot be both skipped and imported: {duplicated}.")

    required_path = _resolve_required_path(start=start, target=end)
    inactive = (set(skipped) | set(imported)) - set(required_path)
    if inactive:
        names = ", ".join(sorted(inactive))
        raise ValueError(f"Explicit node states only apply to the active workflow path: {names}.")

    nodes: list[WorkflowNode] = []
    available_contracts = {start}
    active_node_ids = []
    required_node_ids = set(required_path)
    for definition in _NODE_DEFINITIONS:
        state: WorkflowState
        missing_fields: tuple[str, ...] = ()
        if definition.node_id not in required_node_ids:
            state = "skip"
        elif definition.node_id in imported:
            state = "imported"
            available_contracts.update(definition.produces)
            active_node_ids.append(definition.node_id)
        elif definition.node_id in skipped:
            state = "skip"
            missing_fields = _missing_contract_fields(definition, available_contracts)
            if missing_fields:
                missing = ", ".join(missing_fields)
                raise WorkflowDependencyError(
                    f"Node '{definition.node_id}' is skipped but downstream execution "
                    f"requires contract fields: {missing}."
                )
            active_node_ids.append(definition.node_id)
        else:
            state = "run"
            missing_fields = _missing_contract_fields(definition, available_contracts)
            if missing_fields:
                missing = ", ".join(missing_fields)
                raise WorkflowDependencyError(
                    f"Node '{definition.node_id}' is missing required contract fields: {missing}."
                )
            available_contracts.update(definition.produces)
            active_node_ids.append(definition.node_id)
        nodes.append(
            WorkflowNode(
                node_id=definition.node_id,
                label=definition.label,
                state=state,
                required_contracts=definition.requires,
                produced_contracts=definition.produces,
                missing_contract_fields=missing_fields,
            )
        )

    if end not in available_contracts:
        fields = ", ".join(_CONTRACT_FIELDS.get(end, (end,)))
        raise WorkflowDependencyError(
            f"Workflow did not make '{end}' available; required contract fields: {fields}."
        )
    return WorkflowPlan(
        start=start,
        end=end,
        nodes=tuple(nodes),
        active_node_ids=tuple(active_node_ids),
        output_contracts=(end,),
    )


def build_workflow_for_modules(module_ids: tuple[str, ...]) -> WorkflowPlan:
    if not module_ids:
        raise ValueError("module_ids must not be empty.")
    modules = tuple(_require_known_module(module_id) for module_id in module_ids)
    plan = build_workflow(modules[0].start_contract, modules[-1].end_contract)
    _validate_module_order(plan, modules)
    return plan


def supported_input_suffixes_for_modules(module_ids: tuple[str, ...]) -> tuple[str, ...]:
    modules = tuple(_require_known_module(module_id) for module_id in module_ids)
    if not modules:
        raise ValueError("module_ids must not be empty.")
    suffixes = modules[0].input_suffixes
    if not suffixes:
        raise WorkflowDependencyError(
            f"Module '{modules[0].module_id}' does not accept filesystem batch inputs."
        )
    return suffixes


def supported_workflow_modules() -> tuple[str, ...]:
    return tuple(item.module_id for item in _WORKFLOW_MODULE_DEFINITIONS)


def _require_known_contract(value: str, *, field_name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} contract must be a string.")
    if value not in _KNOWN_CONTRACTS:
        known = ", ".join(sorted(_KNOWN_CONTRACTS))
        raise ValueError(f"Unknown {field_name} contract '{value}'. Known contracts: {known}.")


def _require_known_module(module_id: str) -> _WorkflowModuleDefinition:
    if not isinstance(module_id, str):
        raise TypeError("module_ids entries must be strings.")
    normalized = module_id.strip()
    if not normalized:
        raise ValueError("module_ids must not contain blank values.")
    try:
        return _WORKFLOW_MODULES_BY_ID[normalized]
    except KeyError as exc:
        known = ", ".join(sorted(_WORKFLOW_MODULES_BY_ID))
        raise ValueError(
            f"Unknown workflow module '{normalized}'. Known modules: {known}."
        ) from exc


def _normalize_node_ids(value: tuple[str, ...], *, field_name: str) -> tuple[str, ...]:
    normalized_items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise TypeError(f"{field_name} entries must be strings.")
        normalized_items.append(item.strip())
    normalized = tuple(normalized_items)
    if any(not item for item in normalized):
        raise ValueError(f"{field_name} must not contain blank node IDs.")
    if len(set(normalized)) != len(normalized):
        raise ValueError(f"{field_name} must not contain duplicate node IDs.")
    unknown = [item for item in normalized if item not in _NODE_BY_ID]
    if unknown:
        names = ", ".join(sorted(unknown))
        raise ValueError(f"{field_name} contains unknown node IDs: {names}.")
    return normalized


def _resolve_required_path(*, start: str, target: str) -> tuple[str, ...]:
    if start == target:
        return ()
    path = _path_to_contract(start=start, contract=target)
    if path is None:
        start_fields = ", ".join(_CONTRACT_FIELDS.get(start, (start,)))
        target_fields = ", ".join(_CONTRACT_FIELDS.get(target, (target,)))
        raise WorkflowDependencyError(
            f"No workflow path can transform '{start}' into '{target}'. "
            f"Start fields: {start_fields}. Target fields: {target_fields}."
        )
    return path


def _path_to_contract(*, start: str, contract: str) -> tuple[str, ...] | None:
    if contract == start:
        return ()
    producers = _PRODUCERS_BY_CONTRACT.get(contract, ())
    for producer in producers:
        collected: list[str] = []
        seen: set[str] = set()
        for required in producer.requires:
            path = _path_to_contract(start=start, contract=required)
            if path is None:
                break
            for node_id in path:
                if node_id not in seen:
                    collected.append(node_id)
                    seen.add(node_id)
        else:
            if producer.node_id not in seen:
                collected.append(producer.node_id)
            return tuple(collected)
    return None


def _missing_contract_fields(
    definition: _NodeDefinition,
    available_contracts: set[str],
) -> tuple[str, ...]:
    missing_contracts = [
        contract for contract in definition.requires if contract not in available_contracts
    ]
    if not missing_contracts:
        return ()
    fields: list[str] = []
    for contract in missing_contracts:
        fields.extend(_CONTRACT_FIELDS.get(contract, (contract,)))
    return tuple(dict.fromkeys(fields))


def _validate_module_order(
    plan: WorkflowPlan,
    modules: tuple[_WorkflowModuleDefinition, ...],
) -> None:
    positions: list[int] = []
    for module in modules:
        try:
            positions.append(plan.active_node_ids.index(module.anchor_node_id))
        except ValueError as exc:
            raise WorkflowDependencyError(
                f"Workflow from '{plan.start}' to '{plan.end}' does not include "
                f"module '{module.module_id}'."
            ) from exc
    if positions != sorted(positions):
        ordered = ", ".join(module.module_id for module in modules)
        raise WorkflowDependencyError(
            f"Workflow modules are not ordered along one valid dependency path: {ordered}."
        )


__all__ = [
    "WorkflowDependencyError",
    "WorkflowNode",
    "WorkflowPlan",
    "WorkflowState",
    "build_workflow_for_modules",
    "build_workflow",
    "supported_input_suffixes_for_modules",
    "supported_workflow_modules",
]
