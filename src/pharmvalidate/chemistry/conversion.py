from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path

from pydantic import Field, field_serializer, field_validator, model_validator
from rdkit import Chem
from rdkit.Chem import AllChem
from rdkit.Chem.rdchem import BondType, Mol

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.domain.warnings import ScientificWarning, WarningCode

from .io import (
    ParsedMolecule,
    ParseFailure,
    ParseFailureCode,
    SourceFormat,
    SourceLocator,
    _load_molecule_from_block,
    parse_molecules,
)
from .stereochemistry import count_defined_stereocenters


class ConversionConfidence(str, Enum):
    HIGH = "high"
    WARNING = "warning"
    AMBIGUOUS = "ambiguous"


class CuratedBondOrderTemplate(FrozenDomainModel):
    record: MoleculeRecord
    source_format: SourceFormat
    source_locator: SourceLocator
    source_properties: Mapping[str, object] = Field(default_factory=dict)
    structure_block: str
    atom_mapped_smiles: str
    atom_count: int
    heavy_atom_count: int
    curation_details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("source_properties", "curation_details", mode="before")
    @classmethod
    def _freeze_json_mappings(cls, value: object, info) -> Mapping[str, object]:
        field_name = info.field_name or "payload"
        return freeze_json_mapping(value, field_name=field_name)

    @field_validator("source_properties", "curation_details", mode="after")
    @classmethod
    def _refreeze_json_mappings(cls, value: Mapping[str, object], info) -> Mapping[str, object]:
        field_name = info.field_name or "payload"
        return freeze_json_mapping(value, field_name=field_name)

    @field_serializer("source_properties", "curation_details")
    def _serialize_json_mappings(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    @classmethod
    def from_parsed_molecule(
        cls,
        parsed_molecule: ParsedMolecule,
        *,
        atom_mapped_smiles: str,
        curation_details: Mapping[str, object] | None = None,
    ) -> CuratedBondOrderTemplate:
        if parsed_molecule.source_format is SourceFormat.PDB:
            raise ValueError(
                "Curated bond-order templates must come from an explicit chemical format."
            )

        mapped_molecule = Chem.MolFromSmiles(atom_mapped_smiles)
        if mapped_molecule is None:
            raise ValueError("Curated bond-order template SMILES could not be parsed.")
        Chem.SanitizeMol(mapped_molecule)
        mapped_heavy_atom_molecule = Chem.RemoveHs(Chem.Mol(mapped_molecule))
        atom_map_numbers = [atom.GetAtomMapNum() for atom in mapped_heavy_atom_molecule.GetAtoms()]
        if not atom_map_numbers or any(number <= 0 for number in atom_map_numbers):
            raise ValueError(
                "Curated bond-order templates require positive atom mapping on every heavy atom."
            )
        if len(set(atom_map_numbers)) != len(atom_map_numbers):
            raise ValueError(
                "Curated bond-order templates require unique atom mapping on every heavy atom."
            )

        source_molecule = Chem.Mol(
            _load_molecule_from_block(
                parsed_molecule.structure_block,
                source_format=parsed_molecule.source_format,
            )
        )
        Chem.SanitizeMol(source_molecule)
        source_heavy_atom_molecule = Chem.RemoveHs(Chem.Mol(source_molecule))
        if _exact_graph_signature(source_heavy_atom_molecule) != _exact_graph_signature(
            mapped_heavy_atom_molecule,
        ):
            raise ValueError(
                "Curated atom mapping is incompatible with the curated source molecule."
            )

        return cls(
            record=MoleculeRecord(
                uuid=parsed_molecule.record.uuid,
                user_id=parsed_molecule.record.user_id,
                canonical_smiles=parsed_molecule.record.canonical_smiles,
                original_smiles=parsed_molecule.record.original_smiles,
                isomeric_smiles=parsed_molecule.record.isomeric_smiles,
            ),
            source_format=parsed_molecule.source_format,
            source_locator=parsed_molecule.source_locator,
            source_properties=parsed_molecule.source_properties,
            structure_block=parsed_molecule.structure_block,
            atom_mapped_smiles=atom_mapped_smiles,
            atom_count=parsed_molecule.atom_count,
            heavy_atom_count=parsed_molecule.heavy_atom_count,
            curation_details=curation_details or {},
        )

    def to_rdkit_template_molecule(self) -> Mol:
        molecule = _load_molecule_from_block(self.structure_block, source_format=self.source_format)
        Chem.SanitizeMol(molecule)
        return molecule

    def is_compatible_with_target(self, pdb_record: ParsedMolecule) -> bool:
        target_molecule = _load_molecule_from_block(
            pdb_record.structure_block,
            source_format=pdb_record.source_format,
        )
        Chem.SanitizeMol(target_molecule)
        template_molecule = self.to_rdkit_template_molecule()
        return _bond_order_agnostic_signature(template_molecule) == _bond_order_agnostic_signature(
            target_molecule
        )


class ConversionResult(FrozenDomainModel):
    record: MoleculeRecord
    source_format: SourceFormat
    source_locator: SourceLocator
    source_properties: Mapping[str, object] = Field(default_factory=dict)
    canonical_smiles: str
    isomeric_smiles: str
    confidence: ConversionConfidence
    warnings: tuple[ScientificWarning, ...] = ()
    atom_count: int
    heavy_atom_count: int
    formal_charge: int
    defined_stereocenter_count: int

    @field_validator("source_properties", mode="before")
    @classmethod
    def _freeze_source_properties(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="source_properties")

    @field_validator("source_properties", mode="after")
    @classmethod
    def _refreeze_source_properties(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="source_properties")

    @field_serializer("source_properties")
    def _serialize_source_properties(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class ConversionOutcome(FrozenDomainModel):
    source_locator: SourceLocator
    result: ConversionResult | None = None
    failure: ParseFailure | None = None

    @model_validator(mode="after")
    def _require_exactly_one_result(self) -> ConversionOutcome:
        has_result = self.result is not None
        has_failure = self.failure is not None
        if has_result == has_failure:
            raise ValueError("ConversionOutcome must contain exactly one result or failure.")
        return self


class ConversionBatchResult(FrozenDomainModel):
    source_path: str
    source_format: SourceFormat
    outcomes: tuple[ConversionOutcome, ...]

    def __len__(self) -> int:
        return len(self.results)

    def __getitem__(self, index: int) -> ConversionResult:
        return self.results[index]

    @property
    def results(self) -> tuple[ConversionResult, ...]:
        return tuple(outcome.result for outcome in self.outcomes if outcome.result is not None)

    @property
    def failures(self) -> tuple[ParseFailure, ...]:
        return tuple(outcome.failure for outcome in self.outcomes if outcome.failure is not None)

    @property
    def total_count(self) -> int:
        return len(self.outcomes)

    @property
    def success_count(self) -> int:
        return len(self.results)

    @property
    def failure_count(self) -> int:
        return len(self.failures)


def convert_file_to_smiles(
    path: Path,
    *,
    template: CuratedBondOrderTemplate | Path | str | ParsedMolecule | None = None,
    max_file_size_bytes: int = 5_000_000,
    max_records: int = 1_000,
) -> ConversionBatchResult:
    parsed_batch = parse_molecules(
        path,
        max_file_size_bytes=max_file_size_bytes,
        max_records=max_records,
    )
    outcomes: list[ConversionOutcome] = []
    for outcome in parsed_batch.outcomes:
        if outcome.failure is not None:
            outcomes.append(
                ConversionOutcome(
                    source_locator=outcome.source_locator,
                    failure=outcome.failure,
                )
            )
            continue

        assert outcome.parsed_molecule is not None
        try:
            result = convert_to_smiles(
                outcome.parsed_molecule,
                outcome.parsed_molecule.source_format,
                template=template,
            )
        except Exception as exc:  # pragma: no cover - defensive guard for RDKit edge cases.
            outcomes.append(
                ConversionOutcome(
                    source_locator=outcome.source_locator,
                    failure=ParseFailure(
                        code=ParseFailureCode.RECORD_CONVERSION_FAILED,
                        message=f"SMILES conversion failed: {exc}",
                        source_locator=outcome.source_locator,
                        details={"source_format": parsed_batch.source_format.value},
                    ),
                )
            )
            continue

        outcomes.append(ConversionOutcome(source_locator=outcome.source_locator, result=result))

    return ConversionBatchResult(
        source_path=parsed_batch.source_path,
        source_format=parsed_batch.source_format,
        outcomes=tuple(outcomes),
    )


def convert_to_smiles(
    record: ParsedMolecule,
    source_format: SourceFormat | str | None = None,
    *,
    template: CuratedBondOrderTemplate | Path | str | ParsedMolecule | None = None,
) -> ConversionResult:
    normalized_format = _normalize_source_format(source_format, fallback=record.source_format)
    if normalized_format is not record.source_format:
        raise ValueError("source_format does not match the parsed molecule source format.")

    if normalized_format is SourceFormat.PDB:
        conversion_molecule, confidence, warnings = _convert_pdb_record(record, template=template)
    else:
        conversion_molecule = _load_molecule_from_block(
            record.structure_block,
            source_format=normalized_format,
        )
        Chem.SanitizeMol(conversion_molecule)
        confidence = ConversionConfidence.HIGH
        warnings = ()

    working_molecule = Chem.Mol(conversion_molecule)
    canonical_smiles = Chem.MolToSmiles(working_molecule, canonical=True, isomericSmiles=False)
    isomeric_smiles = Chem.MolToSmiles(working_molecule, canonical=True, isomericSmiles=True)
    heavy_atom_count = Chem.RemoveHs(Chem.Mol(working_molecule)).GetNumAtoms()

    return ConversionResult(
        record=MoleculeRecord(
            uuid=record.record.uuid,
            user_id=record.record.user_id,
            canonical_smiles=canonical_smiles,
            original_smiles=record.record.original_smiles,
            isomeric_smiles=isomeric_smiles,
        ),
        source_format=record.source_format,
        source_locator=record.source_locator,
        source_properties=record.source_properties,
        canonical_smiles=canonical_smiles,
        isomeric_smiles=isomeric_smiles,
        confidence=confidence,
        warnings=warnings,
        atom_count=working_molecule.GetNumAtoms(),
        heavy_atom_count=heavy_atom_count,
        formal_charge=sum(atom.GetFormalCharge() for atom in working_molecule.GetAtoms()),
        defined_stereocenter_count=count_defined_stereocenters(working_molecule),
    )


def _convert_pdb_record(
    record: ParsedMolecule,
    *,
    template: CuratedBondOrderTemplate | Path | str | ParsedMolecule | None,
) -> tuple[Mol, ConversionConfidence, tuple[ScientificWarning, ...]]:
    pdb_molecule = _load_molecule_from_block(record.structure_block, source_format=SourceFormat.PDB)
    Chem.SanitizeMol(pdb_molecule)

    if not isinstance(template, CuratedBondOrderTemplate):
        return (
            pdb_molecule,
            ConversionConfidence.WARNING,
            (
                _build_ambiguous_bond_order_warning(
                    record,
                    reason="missing_curated_template",
                ),
            ),
        )

    if not template.is_compatible_with_target(record):
        return (
            pdb_molecule,
            ConversionConfidence.WARNING,
            (
                _build_ambiguous_bond_order_warning(
                    record,
                    reason="incompatible_curated_template",
                    template=template,
                ),
            ),
        )

    try:
        assigned_molecule = AllChem.AssignBondOrdersFromTemplate(
            Chem.RemoveHs(template.to_rdkit_template_molecule()),
            Chem.RemoveHs(pdb_molecule),
        )
        Chem.SanitizeMol(assigned_molecule)
    except Exception:  # pragma: no cover - RDKit exception family is broad.
        return (
            pdb_molecule,
            ConversionConfidence.AMBIGUOUS,
            (
                _build_ambiguous_bond_order_warning(
                    record,
                    reason="template_assignment_failed",
                    template=template,
                ),
            ),
        )

    return assigned_molecule, ConversionConfidence.HIGH, ()


def _build_ambiguous_bond_order_warning(
    record: ParsedMolecule,
    *,
    reason: str,
    template: CuratedBondOrderTemplate | None = None,
) -> ScientificWarning:
    details: dict[str, object] = {
        "reason": reason,
        "source_format": record.source_format.value,
        "source_locator": record.source_locator.model_dump(mode="json"),
    }
    if template is not None:
        details["template_source_locator"] = template.source_locator.model_dump(mode="json")
        details["template_source_format"] = template.source_format.value

    return ScientificWarning(
        code=WarningCode.AMBIGUOUS_BOND_ORDER,
        message=(
            "PDB connectivity cannot be promoted to high-confidence bond orders "
            "without a validated curated template."
        ),
        subject_id=record.record.user_id,
        details=details,
    )


def _normalize_source_format(
    source_format: SourceFormat | str | None,
    *,
    fallback: SourceFormat,
) -> SourceFormat:
    if source_format is None:
        return fallback
    if isinstance(source_format, SourceFormat):
        return source_format
    return SourceFormat(source_format.lower())


def _exact_graph_signature(molecule: Mol) -> str:
    normalized = Chem.Mol(molecule)
    for atom in normalized.GetAtoms():
        atom.SetAtomMapNum(0)
    return Chem.MolToSmiles(normalized, canonical=True, isomericSmiles=True)


def _bond_order_agnostic_signature(molecule: Mol) -> str:
    normalized = Chem.RemoveHs(Chem.Mol(molecule))
    for atom in normalized.GetAtoms():
        atom.SetAtomMapNum(0)
        atom.SetIsAromatic(False)
    for bond in normalized.GetBonds():
        bond.SetIsAromatic(False)
        bond.SetBondType(BondType.SINGLE)
    return Chem.MolToSmiles(normalized, canonical=True, isomericSmiles=True)


__all__ = [
    "ConversionBatchResult",
    "ConversionConfidence",
    "ConversionOutcome",
    "ConversionResult",
    "CuratedBondOrderTemplate",
    "convert_file_to_smiles",
    "convert_to_smiles",
]
