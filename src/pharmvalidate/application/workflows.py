from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, Self

from pydantic import BaseModel, ValidationError, model_validator

from pharmvalidate.domain.ids import FrozenDomainModel

WORKFLOW_SCHEMA_VERSION = "1"
CONTRACT_SCHEMA_VERSION = "1"
WorkflowState = Literal["run", "imported", "skip"]
WorkflowHandler = Callable[[Mapping[str, object]], Mapping[str, object]]


class WorkflowDependencyError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class _ContractSpec:
    model_type: str
    required_fields: tuple[str, ...]
    artifact_contract: bool = False


_CONTRACT_SPECS: dict[str, _ContractSpec] = {
    "raw_structure_file": _ContractSpec(
        "pharmvalidate.projects.schema.ArtifactReference",
        ("artifact_id", "kind", "locator", "run_id"),
        True,
    ),
    "prepared_molecules": _ContractSpec(
        "pharmvalidate.chemistry.io.MoleculeParseBatch",
        ("source_path", "source_format", "outcomes"),
    ),
    "conformer_ensembles": _ContractSpec(
        "pharmvalidate.jobs.models.ConformerBatchResult",
        ("ensemble_sdf_path", "manifest_parquet_path", "completed_parent_uuids"),
    ),
    "pharmacophore_export_table": _ContractSpec(
        "tuple[pharmvalidate.projects.schema.ArtifactReference, ...]",
        ("items.artifact_id", "items.kind", "items.locator", "items.run_id"),
        True,
    ),
    "pharmacophore_results_table": _ContractSpec(
        "pharmvalidate.projects.schema.ArtifactReference",
        ("artifact_id", "kind", "locator", "run_id"),
        True,
    ),
    "pharmacophore_import_result": _ContractSpec(
        "pharmvalidate.domain.pharmacophore.PharmacophoreImportResult",
        ("provenance", "source_row_numbers", "observations", "issues"),
    ),
    "roc_ready_table": _ContractSpec(
        "tuple[pharmvalidate.validation.collapse.ParentPharmacophoreResult, ...]",
        (
            "items.parent_molecule_id",
            "items.experimental_class",
            "items.result_state",
            "items.score",
            "items.score_direction",
            "items.input_evidence_sha256",
        ),
    ),
    "roc_result": _ContractSpec(
        "pharmvalidate.domain.validation.RocResult",
        ("points", "requested_direction_auc", "input_data.input_evidence_sha256"),
    ),
    "figure_artifacts": _ContractSpec(
        "tuple[pharmvalidate.projects.schema.ArtifactReference, ...]",
        ("items.artifact_id", "items.kind", "items.locator", "items.run_id"),
        True,
    ),
    "report_artifact": _ContractSpec(
        "pharmvalidate.projects.schema.ArtifactReference",
        ("artifact_id", "kind", "locator", "run_id"),
        True,
    ),
    "active_decoy_dataset": _ContractSpec(
        "pharmvalidate.application.commands.DecoyAuditCommand",
        ("actives", "decoys", "config"),
    ),
    "decoy_audit_result": _ContractSpec(
        "pharmvalidate.datasets.decoy_models.DecoyAuditResult",
        ("active_count", "decoy_count", "issues", "is_valid", "provenance"),
    ),
}


class _RevalidatedWorkflowModel(FrozenDomainModel):
    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        payload = self.model_dump(mode="json", round_trip=True)
        if update:
            payload.update({key: _json_ready(value, deep=deep) for key, value in update.items()})
        return type(self).model_validate(payload)


class DataContract(_RevalidatedWorkflowModel):
    contract_id: str
    schema_version: Literal["1"] = CONTRACT_SCHEMA_VERSION
    model_type: str
    required_fields: tuple[str, ...]

    @model_validator(mode="after")
    def _validate_canonical(self) -> DataContract:
        if self.model_dump(mode="json") != _contract_payload(self.contract_id):
            raise ValueError(f"Data contract '{self.contract_id}' must match its canonical spec.")
        return self

    @classmethod
    def for_id(cls, contract_id: str) -> DataContract:
        return cls.model_validate(_contract_payload(contract_id))


class WorkflowNode(_RevalidatedWorkflowModel):
    node_id: str
    label: str
    state: WorkflowState
    required_contracts: tuple[DataContract, ...] = ()
    produced_contracts: tuple[DataContract, ...] = ()
    required_import_contracts: tuple[str, ...] = ()
    required_import_artifacts: tuple[str, ...] = ()
    missing_contract_fields: tuple[str, ...] = ()

    @property
    def required_contract_ids(self) -> tuple[str, ...]:
        return tuple(item.contract_id for item in self.required_contracts)

    @property
    def produced_contract_ids(self) -> tuple[str, ...]:
        return tuple(item.contract_id for item in self.produced_contracts)

    @model_validator(mode="after")
    def _validate_canonical(self) -> WorkflowNode:
        if self.model_dump(mode="json") != _node_payload(self.node_id, self.state):
            raise ValueError(f"Workflow node '{self.node_id}' must match its canonical spec.")
        return self


class WorkflowPlan(_RevalidatedWorkflowModel):
    schema_version: Literal["1"] = WORKFLOW_SCHEMA_VERSION
    start: str
    end: str
    nodes: tuple[WorkflowNode, ...]
    active_node_ids: tuple[str, ...]
    output_contracts: tuple[str, ...]

    def node(self, node_id: str) -> WorkflowNode:
        for item in self.nodes:
            if item.node_id == node_id:
                return item
        raise KeyError(node_id)

    @model_validator(mode="after")
    def _validate_canonical(self) -> WorkflowPlan:
        imported = tuple(item.node_id for item in self.nodes if item.state == "imported")
        path = _resolve_required_path(self.start, self.end)
        skipped = tuple(
            item.node_id for item in self.nodes if item.state == "skip" and item.node_id in path
        )
        expected = _plan_payload(self.start, self.end, skipped=skipped, imported=imported)
        if self.model_dump(mode="json") != expected:
            raise ValueError("Workflow plan must match the canonical route and node states.")
        return self


@dataclass(frozen=True, slots=True)
class _NodeDefinition:
    node_id: str
    label: str
    requires: tuple[str, ...]
    produces: tuple[str, ...]


_NODE_DEFINITIONS: tuple[_NodeDefinition, ...] = (
    _NodeDefinition(
        "molecule_conversion",
        "Import and prepare molecules",
        ("raw_structure_file",),
        ("prepared_molecules",),
    ),
    _NodeDefinition(
        "conformer_generation",
        "Generate conformer ensembles",
        ("prepared_molecules",),
        ("conformer_ensembles",),
    ),
    _NodeDefinition(
        "crossminer_artifact_exposure",
        "Expose existing conformer artifacts for CrossMiner",
        ("conformer_ensembles",),
        ("pharmacophore_export_table",),
    ),
    _NodeDefinition(
        "pharmacophore_results_import",
        "Import pharmacophore result tables",
        ("pharmacophore_results_table",),
        ("pharmacophore_import_result",),
    ),
    _NodeDefinition(
        "parent_results_collapse",
        "Collapse conformer observations to independent parents",
        ("pharmacophore_import_result",),
        ("roc_ready_table",),
    ),
    _NodeDefinition("roc_analysis", "Run ROC validation", ("roc_ready_table",), ("roc_result",)),
    _NodeDefinition(
        "figure_generation",
        "Render validation figures",
        ("roc_result",),
        ("figure_artifacts",),
    ),
    _NodeDefinition(
        "report_generation",
        "Generate scientific report artifacts",
        ("roc_result",),
        ("report_artifact",),
    ),
    _NodeDefinition(
        "decoy_audit",
        "Audit active and decoy datasets",
        ("active_decoy_dataset",),
        ("decoy_audit_result",),
    ),
)
_NODE_BY_ID = {item.node_id: item for item in _NODE_DEFINITIONS}
_PRODUCER_BY_CONTRACT = {contract: item for item in _NODE_DEFINITIONS for contract in item.produces}


@dataclass(frozen=True, slots=True)
class _WorkflowModuleDefinition:
    module_id: str
    start_contract: str
    end_contract: str
    anchor_node_id: str
    input_suffixes: tuple[str, ...] = ()


_WORKFLOW_MODULE_DEFINITIONS: tuple[_WorkflowModuleDefinition, ...] = (
    _WorkflowModuleDefinition(
        "chemistry.convert",
        "raw_structure_file",
        "prepared_molecules",
        "molecule_conversion",
        (".sdf", ".mol", ".mol2", ".pdb"),
    ),
    _WorkflowModuleDefinition(
        "chemistry.conformers",
        "prepared_molecules",
        "conformer_ensembles",
        "conformer_generation",
    ),
    _WorkflowModuleDefinition(
        "datasets.audit",
        "active_decoy_dataset",
        "decoy_audit_result",
        "decoy_audit",
        (".csv", ".xlsx", ".sdf", ".mol2"),
    ),
    _WorkflowModuleDefinition(
        "datasets.decoys",
        "active_decoy_dataset",
        "decoy_audit_result",
        "decoy_audit",
        (".csv", ".xlsx", ".sdf", ".mol2"),
    ),
    _WorkflowModuleDefinition(
        "datasets.import",
        "pharmacophore_results_table",
        "pharmacophore_import_result",
        "pharmacophore_results_import",
        (".csv", ".xlsx", ".sdf", ".mol2"),
    ),
    _WorkflowModuleDefinition(
        "pharmacophore.import",
        "pharmacophore_results_table",
        "pharmacophore_import_result",
        "pharmacophore_results_import",
        (".csv", ".xlsx", ".sdf", ".mol2"),
    ),
    _WorkflowModuleDefinition("validation.roc", "roc_ready_table", "roc_result", "roc_analysis"),
    _WorkflowModuleDefinition(
        "reporting.figures",
        "roc_result",
        "figure_artifacts",
        "figure_generation",
    ),
    _WorkflowModuleDefinition(
        "reporting.report",
        "roc_result",
        "report_artifact",
        "report_generation",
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
    skipped = _normalize_node_ids(skipped_nodes, field_name="skipped_nodes")
    imported = _normalize_node_ids(imported_nodes, field_name="imported_nodes")
    overlap = set(skipped) & set(imported)
    if overlap:
        raise ValueError(
            f"Nodes cannot be both skipped and imported: {', '.join(sorted(overlap))}."
        )
    return WorkflowPlan.model_validate(
        _plan_payload(start, end, skipped=skipped, imported=imported)
    )


def build_workflow_for_modules(module_ids: tuple[str, ...]) -> WorkflowPlan:
    modules = tuple(_require_known_module(item) for item in module_ids)
    if not modules:
        raise ValueError("module_ids must not be empty.")
    plan = build_workflow(modules[0].start_contract, modules[-1].end_contract)
    positions = _module_positions(plan, modules)
    if positions != sorted(positions):
        ordered = ", ".join(item.module_id for item in modules)
        raise WorkflowDependencyError(
            f"Workflow modules are not ordered along one valid dependency path: {ordered}."
        )
    return plan


def execute_workflow(
    plan: WorkflowPlan,
    *,
    initial_evidence: Mapping[str, object],
    imported_evidence: Mapping[str, object],
    handlers: Mapping[str, WorkflowHandler],
) -> Mapping[str, object]:
    validated = WorkflowPlan.model_validate_json(plan.model_dump_json())
    _validate_imported_evidence(validated, imported_evidence)
    _validate_import_artifacts(validated, initial_evidence)
    available = dict(initial_evidence)
    if not _starts_with_import(validated):
        _require_evidence(validated.start, available)
    for node in validated.nodes:
        if node.state == "skip":
            continue
        if node.state == "imported":
            _accept_imported_node(node, imported_evidence, available)
        else:
            _run_node(node, handlers, available)
    _require_evidence(validated.end, available)
    return MappingProxyType(dict(available))


def supported_input_suffixes_for_modules(module_ids: tuple[str, ...]) -> tuple[str, ...]:
    modules = tuple(_require_known_module(item) for item in module_ids)
    if not modules:
        raise ValueError("module_ids must not be empty.")
    if not modules[0].input_suffixes:
        raise WorkflowDependencyError(
            f"Module '{modules[0].module_id}' does not accept filesystem batch inputs."
        )
    return modules[0].input_suffixes


def supported_workflow_modules() -> tuple[str, ...]:
    return tuple(item.module_id for item in _WORKFLOW_MODULE_DEFINITIONS)


def _plan_payload(
    start: str,
    end: str,
    *,
    skipped: tuple[str, ...],
    imported: tuple[str, ...],
) -> dict[str, object]:
    _require_known_contract(start, field_name="start")
    _require_known_contract(end, field_name="end")
    path = _resolve_required_path(start, end)
    _validate_explicit_states(path, skipped, imported)
    states: dict[str, WorkflowState] = {
        item.node_id: _node_state(item.node_id, path, skipped, imported)
        for item in _NODE_DEFINITIONS
    }
    return {
        "schema_version": WORKFLOW_SCHEMA_VERSION,
        "start": start,
        "end": end,
        "nodes": [_node_payload(item.node_id, states[item.node_id]) for item in _NODE_DEFINITIONS],
        "active_node_ids": [item for item in path if states[item] != "skip"],
        "output_contracts": [end],
    }


def _node_payload(node_id: str, state: WorkflowState) -> dict[str, object]:
    definition = _NODE_BY_ID.get(node_id)
    if definition is None:
        raise ValueError(f"Unknown workflow node '{node_id}'.")
    import_contracts = list(definition.produces) if state == "imported" else []
    import_artifacts = (
        [item for item in definition.requires if _CONTRACT_SPECS[item].artifact_contract]
        if state == "imported"
        else []
    )
    return {
        "node_id": definition.node_id,
        "label": definition.label,
        "state": state,
        "required_contracts": [_contract_payload(item) for item in definition.requires],
        "produced_contracts": [_contract_payload(item) for item in definition.produces],
        "required_import_contracts": import_contracts,
        "required_import_artifacts": import_artifacts,
        "missing_contract_fields": [],
    }


def _contract_payload(contract_id: str) -> dict[str, object]:
    spec = _CONTRACT_SPECS.get(contract_id)
    if spec is None:
        raise ValueError(f"Unknown data contract '{contract_id}'.")
    return {
        "contract_id": contract_id,
        "schema_version": CONTRACT_SCHEMA_VERSION,
        "model_type": spec.model_type,
        "required_fields": list(spec.required_fields),
    }


def _resolve_required_path(start: str, end: str) -> tuple[str, ...]:
    _require_known_contract(start, field_name="start")
    _require_known_contract(end, field_name="end")
    path = _path_to_contract(start, end, seen=frozenset())
    if path is None:
        raise WorkflowDependencyError(
            f"No workflow path can transform '{start}' into '{end}'. "
            f"Start fields: {', '.join(_CONTRACT_SPECS[start].required_fields)}. "
            f"Target fields: {', '.join(_CONTRACT_SPECS[end].required_fields)}."
        )
    return path


def _path_to_contract(
    start: str,
    contract: str,
    *,
    seen: frozenset[str],
) -> tuple[str, ...] | None:
    if contract == start:
        return ()
    if contract in seen:
        return None
    producer = _PRODUCER_BY_CONTRACT.get(contract)
    if producer is None:
        return None
    collected: list[str] = []
    for requirement in producer.requires:
        subpath = _path_to_contract(start, requirement, seen=seen | {contract})
        if subpath is None:
            return None
        collected.extend(item for item in subpath if item not in collected)
    collected.append(producer.node_id)
    return tuple(collected)


def _validate_explicit_states(
    path: tuple[str, ...],
    skipped: tuple[str, ...],
    imported: tuple[str, ...],
) -> None:
    inactive = (set(skipped) | set(imported)) - set(path)
    if inactive:
        names = ", ".join(sorted(inactive))
        raise ValueError(f"Explicit node states only apply to the active workflow path: {names}.")
    for node_id in skipped:
        missing = tuple(
            field
            for contract in _NODE_BY_ID[node_id].produces
            for field in _CONTRACT_SPECS[contract].required_fields
        )
        raise WorkflowDependencyError(
            f"Node '{node_id}' is skipped but downstream execution requires contract fields: "
            + ", ".join(missing)
            + "."
        )


def _node_state(
    node_id: str,
    path: tuple[str, ...],
    skipped: tuple[str, ...],
    imported: tuple[str, ...],
) -> WorkflowState:
    if node_id not in path or node_id in skipped:
        return "skip"
    return "imported" if node_id in imported else "run"


def _normalize_node_ids(value: tuple[str, ...], *, field_name: str) -> tuple[str, ...]:
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise TypeError(f"{field_name} entries must be strings.")
        normalized.append(item.strip())
    result = tuple(normalized)
    if any(not item for item in result):
        raise ValueError(f"{field_name} must not contain blank node IDs.")
    if len(set(result)) != len(result):
        raise ValueError(f"{field_name} must not contain duplicate node IDs.")
    unknown = set(result) - set(_NODE_BY_ID)
    if unknown:
        raise ValueError(f"{field_name} contains unknown node IDs: {', '.join(sorted(unknown))}.")
    return result


def _require_known_contract(value: str, *, field_name: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} contract must be a string.")
    if value not in _CONTRACT_SPECS:
        known = ", ".join(sorted(_CONTRACT_SPECS))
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


def _module_positions(
    plan: WorkflowPlan,
    modules: tuple[_WorkflowModuleDefinition, ...],
) -> list[int]:
    positions: list[int] = []
    for module in modules:
        try:
            positions.append(plan.active_node_ids.index(module.anchor_node_id))
        except ValueError as exc:
            raise WorkflowDependencyError(
                f"Workflow from '{plan.start}' to '{plan.end}' does not include "
                f"module '{module.module_id}'."
            ) from exc
    return positions


def _validate_imported_evidence(plan: WorkflowPlan, evidence: Mapping[str, object]) -> None:
    required = {contract for node in plan.nodes for contract in node.required_import_contracts}
    missing = required - set(evidence)
    if missing:
        names = ", ".join(sorted(missing))
        raise WorkflowDependencyError(f"Workflow imported evidence is missing contracts: {names}.")
    for contract in required:
        _validate_contract_value(contract, evidence[contract])


def _validate_import_artifacts(plan: WorkflowPlan, evidence: Mapping[str, object]) -> None:
    required = {artifact for node in plan.nodes for artifact in node.required_import_artifacts}
    missing = required - set(evidence)
    if missing:
        names = ", ".join(sorted(missing))
        raise WorkflowDependencyError(f"Workflow imported artifact evidence is missing: {names}.")
    for contract in required:
        _validate_contract_value(contract, evidence[contract])


def _accept_imported_node(
    node: WorkflowNode,
    imported: Mapping[str, object],
    available: dict[str, object],
) -> None:
    for contract in node.required_import_contracts:
        available[contract] = imported[contract]


def _run_node(
    node: WorkflowNode,
    handlers: Mapping[str, WorkflowHandler],
    available: dict[str, object],
) -> None:
    for contract in node.required_contract_ids:
        _require_evidence(contract, available)
    handler = handlers.get(node.node_id)
    if handler is None:
        raise WorkflowDependencyError(f"No handler was supplied for run node '{node.node_id}'.")
    outputs = handler(MappingProxyType(dict(available)))
    if not isinstance(outputs, Mapping):
        raise WorkflowDependencyError(f"Handler '{node.node_id}' must return a mapping.")
    for contract in node.produced_contract_ids:
        if contract not in outputs:
            raise WorkflowDependencyError(
                f"Handler '{node.node_id}' did not produce contract '{contract}'."
            )
        _validate_contract_value(contract, outputs[contract])
        available[contract] = outputs[contract]


def _require_evidence(contract_id: str, evidence: Mapping[str, object]) -> None:
    if contract_id not in evidence:
        raise WorkflowDependencyError(f"Workflow evidence is missing contract '{contract_id}'.")
    _validate_contract_value(contract_id, evidence[contract_id])


def _validate_contract_value(contract_id: str, value: object) -> None:
    from pharmvalidate.application.commands import DecoyAuditCommand
    from pharmvalidate.chemistry.io import MoleculeParseBatch
    from pharmvalidate.datasets.decoy_models import DecoyAuditResult
    from pharmvalidate.domain.pharmacophore import PharmacophoreImportResult
    from pharmvalidate.domain.validation import RocResult
    from pharmvalidate.jobs.models import ConformerBatchResult
    from pharmvalidate.projects.schema import ArtifactReference
    from pharmvalidate.validation.collapse import ParentPharmacophoreResult

    if contract_id in {"raw_structure_file", "pharmacophore_results_table", "report_artifact"}:
        expected: type[object] | tuple[type[object], type[object]] = ArtifactReference
    elif contract_id in {"pharmacophore_export_table", "figure_artifacts"}:
        expected = (tuple, ArtifactReference)
    elif contract_id == "prepared_molecules":
        expected = MoleculeParseBatch
    elif contract_id == "conformer_ensembles":
        expected = ConformerBatchResult
    elif contract_id == "pharmacophore_import_result":
        expected = PharmacophoreImportResult
    elif contract_id == "roc_ready_table":
        expected = (tuple, ParentPharmacophoreResult)
    elif contract_id == "roc_result":
        expected = RocResult
    elif contract_id == "active_decoy_dataset":
        expected = DecoyAuditCommand
    else:
        expected = DecoyAuditResult
    if not _matches_expected(value, expected):
        model_type = _CONTRACT_SPECS[contract_id].model_type
        raise WorkflowDependencyError(
            f"Contract '{contract_id}' requires typed {model_type} evidence."
        )


def _matches_expected(
    value: object,
    expected: type[object] | tuple[type[object], type[object]],
) -> bool:
    if isinstance(expected, tuple):
        item_type = expected[1]
        return (
            isinstance(value, tuple)
            and bool(value)
            and all(_valid_model(item, item_type) for item in value)
        )
    return _valid_model(value, expected)


def _valid_model(value: object, expected: type[object]) -> bool:
    if not isinstance(value, expected):
        return False
    if not isinstance(value, BaseModel) or not issubclass(expected, BaseModel):
        return True
    try:
        expected.model_validate(value.model_dump(mode="json", round_trip=True))
    except (TypeError, ValueError, ValidationError):
        return False
    return True


def _starts_with_import(plan: WorkflowPlan) -> bool:
    return bool(plan.active_node_ids) and plan.node(plan.active_node_ids[0]).state == "imported"


def _json_ready(value: object, *, deep: bool) -> object:
    if isinstance(value, FrozenDomainModel):
        return value.model_dump(mode="json", round_trip=True)
    return deepcopy(value) if deep else value


__all__ = [
    "CONTRACT_SCHEMA_VERSION",
    "WORKFLOW_SCHEMA_VERSION",
    "DataContract",
    "WorkflowDependencyError",
    "WorkflowHandler",
    "WorkflowNode",
    "WorkflowPlan",
    "WorkflowState",
    "build_workflow",
    "build_workflow_for_modules",
    "execute_workflow",
    "supported_input_suffixes_for_modules",
    "supported_workflow_modules",
]
