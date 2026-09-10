"""Standalone dataset operations over a confirmed, immutable spreadsheet snapshot."""

from dataclasses import dataclass
from typing import Literal, Self

from pydantic import Field, model_validator

from pharmvalidate.datasets.active_selection import (
    ActiveSelectionConfig,
    ActiveSelectionResult,
    select_actives,
)
from pharmvalidate.datasets.audit import audit_dataset
from pharmvalidate.datasets.decoy_models import DecoyAuditConfig, DecoyAuditResult
from pharmvalidate.datasets.mapping import apply_column_mapping
from pharmvalidate.domain.datasets import (
    ColumnMapping,
    DatasetAuditResult,
    DatasetClass,
    DatasetRecord,
)
from pharmvalidate.domain.ids import FrozenDomainModel

from .commands import DecoyAuditCommand, run_decoy_audit_command
from .result_exports import ResultExportSnapshot


class DatasetToolCommand(FrozenDomainModel):
    dataset: DatasetRecord
    mapping: ColumnMapping
    action: Literal["audit", "select_actives", "decoys"]
    active_policy: ActiveSelectionConfig = Field(default_factory=ActiveSelectionConfig)
    decoy_policy: DecoyAuditConfig = Field(default_factory=DecoyAuditConfig)
    expected_active_to_decoy_ratio: tuple[float, float] = (0.01, 1.0)

    @model_validator(mode="after")
    def require_confirmed_structure_dataset(self) -> Self:
        if not self.mapping.class_mapping_confirmed or self.mapping.experimental_class is None:
            raise ValueError(
                "Explicitly confirm experimental class mapping before running this tool."
            )
        if self.mapping.structure is None:
            raise ValueError("Map a SMILES structure column before running this tool.")
        return self


@dataclass(frozen=True, slots=True)
class DatasetToolOutcome:
    audit: DatasetAuditResult
    selection: ActiveSelectionResult | None = None
    decoys: DecoyAuditResult | None = None


def execute_dataset_tool(command: DatasetToolCommand) -> DatasetToolOutcome:
    command = DatasetToolCommand.model_validate(command.model_dump(mode="json"))
    mapped = apply_column_mapping(command.dataset, command.mapping)
    audit = audit_dataset(
        mapped, expected_active_to_decoy_ratio=command.expected_active_to_decoy_ratio
    )
    if command.action == "audit":
        return DatasetToolOutcome(audit)
    if any(row.experimental_class is None for row in mapped.rows):
        raise ValueError(
            "Resolve every missing or unknown experimental class in the dataset audit."
        )
    if command.action == "select_actives":
        return DatasetToolOutcome(audit, selection=select_actives(mapped, command.active_policy))
    actives = tuple(row for row in mapped.rows if row.experimental_class is DatasetClass.ACTIVE)
    decoys = tuple(row for row in mapped.rows if row.experimental_class is DatasetClass.DECOY)
    result = run_decoy_audit_command(
        DecoyAuditCommand(
            actives=actives,
            decoys=decoys,
            config=command.decoy_policy,
        )
    )
    return DatasetToolOutcome(audit, decoys=result.result)


def dataset_result_snapshot(
    command: DatasetToolCommand, result: DatasetToolOutcome
) -> ResultExportSnapshot:
    """Retain executed configuration and every row, including rejection reasons."""
    payload = {
        "input_dataset": command.dataset.model_dump(mode="json"),
        "audit": result.audit.model_dump(mode="json"),
        "selection": result.selection.model_dump(mode="json") if result.selection else None,
        "decoys": result.decoys.model_dump(mode="json") if result.decoys else None,
    }
    tables = {
        "input_rows": [dict(row) for row in command.dataset.source_rows],
        "audit_rows": [row.model_dump(mode="json") for row in result.audit.rows],
        "audit_issues": [item.model_dump(mode="json") for item in result.audit.issues],
    }
    if result.selection is not None:
        tables["selection_trace"] = [row.model_dump(mode="json") for row in result.selection.trace]
        tables["selection_warnings"] = [
            item.model_dump(mode="json") for item in result.selection.warnings
        ]
    if result.decoys is not None:
        tables["decoy_properties"] = [
            item.model_dump(mode="json") for item in result.decoys.properties.values()
        ]
        tables["decoy_issues"] = [item.model_dump(mode="json") for item in result.decoys.issues]
    return ResultExportSnapshot.from_payload(
        kind=command.action,
        payload=payload,
        tables=tables,
        metadata={
            "source_sha256": command.dataset.source_sha256,
            "source_path": command.dataset.source_path,
            "configuration": command.model_dump(mode="json", exclude={"dataset"}),
            "source_format": command.dataset.source_format.value,
            "sheet_name": command.dataset.sheet_name,
            "header_row": command.dataset.header_row,
        },
    )
