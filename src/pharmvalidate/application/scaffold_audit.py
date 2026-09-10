"""Bounded, parent-level Bemis-Murcko audit of confirmed spreadsheet evidence."""

from collections import Counter
from typing import Literal, Self

from pydantic import model_validator
from rdkit import Chem, rdBase
from rdkit.Chem.Scaffolds import MurckoScaffold

from pharmvalidate.datasets.mapping import apply_column_mapping
from pharmvalidate.domain.datasets import ColumnMapping, DatasetRecord, DatasetRow
from pharmvalidate.domain.ids import FrozenDomainModel

MAX_ROWS = 10_000
MAX_SMILES_LENGTH = 2_048


class ScaffoldAuditCommand(FrozenDomainModel):
    dataset: DatasetRecord
    mapping: ColumnMapping

    @model_validator(mode="after")
    def validate_input(self) -> Self:
        if not self.mapping.class_mapping_confirmed or self.mapping.experimental_class is None:
            raise ValueError("Explicitly confirm experimental classes before scaffold audit.")
        if self.mapping.structure is None:
            raise ValueError("Map a SMILES structure column before scaffold audit.")
        if not 0 < self.dataset.row_count <= MAX_ROWS:
            raise ValueError(f"Scaffold audit requires 1 to {MAX_ROWS} rows.")
        return self


class ScaffoldRow(FrozenDomainModel):
    source_row_number: int
    molecule_id: str | None
    experimental_class: str | None
    input_smiles: str | None
    canonical_smiles: str | None = None
    scaffold_smiles: str | None = None
    status: Literal["cyclic", "acyclic", "excluded"]
    reason: str | None = None


class ScaffoldGroup(FrozenDomainModel):
    scaffold_smiles: str
    active_ids: tuple[str, ...]
    decoy_ids: tuple[str, ...]
    parent_count: int
    fraction_of_cyclic_parents: float
    shared_between_classes: bool


class ScaffoldAuditResult(FrozenDomainModel):
    source_sha256: str
    source_path: str
    mapping: ColumnMapping
    rdkit_version: str
    input_dataset: DatasetRecord | None = None
    algorithm: Literal["RDKit Bemis-Murcko scaffold"] = "RDKit Bemis-Murcko scaffold"
    algorithm_version: Literal["1"] = "1"
    include_chirality: Literal[False] = False
    duplicate_policy: Literal["exclude every repeated parent ID"] = (
        "exclude every repeated parent ID"
    )
    rows: tuple[ScaffoldRow, ...]
    scaffolds: tuple[ScaffoldGroup, ...]
    cyclic_count: int
    acyclic_count: int
    excluded_count: int
    shared_scaffold_count: int
    limitations: tuple[str, ...] = (
        "Shared active/decoy scaffolds do not by themselves establish "
        "data leakage or generalization.",
        "Acyclic molecules have no Murcko ring scaffold "
        "and are not grouped into a shared scaffold.",
        "One confirmed parent ID is one observation; all repeated IDs are excluded for review.",
        "Atom and bond types are retained; chirality is omitted from scaffold grouping. "
        "No tautomer, protonation or salt standardization is performed; mixtures are excluded.",
    )

    def export_snapshot(self):
        from .result_exports import ResultExportSnapshot

        return ResultExportSnapshot.from_payload(
            kind="scaffold_audit",
            payload=self.model_dump(mode="json"),
            metadata={
                "source_sha256": self.source_sha256,
                "source_path": self.source_path,
                "mapping": self.mapping.model_dump(mode="json"),
                "rdkit_version": self.rdkit_version,
                "algorithm": self.algorithm,
                "algorithm_version": self.algorithm_version,
                "include_chirality": self.include_chirality,
                "duplicate_policy": self.duplicate_policy,
                "limitations": self.limitations,
            },
            tables={
                "input_rows": (
                    tuple(dict(row) for row in self.input_dataset.source_rows)
                    if self.input_dataset is not None
                    else ()
                ),
                "parent_rows": tuple(row.model_dump(mode="json") for row in self.rows),
                "scaffolds": tuple(group.model_dump(mode="json") for group in self.scaffolds),
            },
        )


def execute_scaffold_audit(command: ScaffoldAuditCommand) -> ScaffoldAuditResult:
    command = ScaffoldAuditCommand.model_validate(command.model_dump(mode="json"))
    mapped = apply_column_mapping(command.dataset, command.mapping)
    counts = Counter(row.molecule_id for row in mapped.rows if row.molecule_id is not None)
    rows = tuple(_audit_row(row, counts) for row in mapped.rows)
    cyclic = tuple(row for row in rows if row.status == "cyclic")
    groups: dict[str, list[ScaffoldRow]] = {}
    for row in cyclic:
        assert row.scaffold_smiles is not None
        groups.setdefault(row.scaffold_smiles, []).append(row)
    scaffolds = tuple(
        _group(smiles, members, len(cyclic)) for smiles, members in sorted(groups.items())
    )
    return ScaffoldAuditResult(
        input_dataset=command.dataset,
        source_sha256=command.dataset.source_sha256,
        source_path=command.dataset.source_path,
        mapping=command.mapping,
        rdkit_version=rdBase.rdkitVersion,
        rows=rows,
        scaffolds=scaffolds,
        cyclic_count=len(cyclic),
        acyclic_count=sum(row.status == "acyclic" for row in rows),
        excluded_count=sum(row.status == "excluded" for row in rows),
        shared_scaffold_count=sum(group.shared_between_classes for group in scaffolds),
    )


def _audit_row(row: DatasetRow, counts: Counter) -> ScaffoldRow:
    data = {
        "source_row_number": row.source_row_number,
        "molecule_id": row.molecule_id,
        "experimental_class": None
        if row.experimental_class is None
        else row.experimental_class.value,
        "input_smiles": row.structure,
    }
    reason = _exclusion_reason(row, counts)
    if reason is not None:
        return ScaffoldRow(**data, status="excluded", reason=reason)
    parameters = Chem.SmilesParserParams()
    parameters.parseName = False
    parameters.allowCXSMILES = False
    molecule = Chem.MolFromSmiles(row.structure, parameters)
    if molecule is None or molecule.GetNumAtoms() == 0:
        return ScaffoldRow(**data, status="excluded", reason="invalid_smiles")
    if len(Chem.GetMolFrags(molecule)) != 1:
        return ScaffoldRow(**data, status="excluded", reason="multiple_fragments")
    if molecule.GetNumAtoms() > 1_000:
        return ScaffoldRow(**data, status="excluded", reason="too_many_atoms")
    canonical = Chem.MolToSmiles(molecule, isomericSmiles=True)
    scaffold = MurckoScaffold.MurckoScaffoldSmiles(mol=molecule, includeChirality=False)
    return ScaffoldRow(
        **data,
        canonical_smiles=canonical,
        scaffold_smiles=scaffold or None,
        status="cyclic" if scaffold else "acyclic",
    )


def _exclusion_reason(row: DatasetRow, counts: Counter) -> str | None:
    if row.molecule_id is None:
        return "missing_parent_id"
    if counts[row.molecule_id] > 1:
        return "duplicate_parent_id"
    if row.experimental_class is None:
        return "missing_or_unknown_class"
    if row.structure is None:
        return "missing_structure"
    if len(row.structure) > MAX_SMILES_LENGTH:
        return "structure_too_long"
    return None


def _group(smiles: str, rows: list[ScaffoldRow], total: int) -> ScaffoldGroup:
    active = tuple(
        sorted(
            row.molecule_id
            for row in rows
            if row.experimental_class == "active" and row.molecule_id is not None
        )
    )
    decoy = tuple(
        sorted(
            row.molecule_id
            for row in rows
            if row.experimental_class == "decoy" and row.molecule_id is not None
        )
    )
    return ScaffoldGroup(
        scaffold_smiles=smiles,
        active_ids=active,
        decoy_ids=decoy,
        parent_count=len(rows),
        fraction_of_cyclic_parents=len(rows) / total,
        shared_between_classes=bool(active and decoy),
    )
