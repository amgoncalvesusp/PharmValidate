from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path

from pydantic import Field, field_serializer, field_validator, model_validator
from rdkit import Chem
from rdkit.Chem import AllChem
from rdkit.Chem.rdchem import Mol

from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.domain.warnings import ScientificWarning, WarningCode

from .io import (
    MoleculeParseBatch,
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
    template: Path | str | ParsedMolecule | None = None,
    max_file_size_bytes: int = 5_000_000,
    max_records: int = 1_000,
) -> ConversionBatchResult:
    parsed_batch = parse_molecules(
        path,
        max_file_size_bytes=max_file_size_bytes,
        max_records=max_records,
    )
    outcomes = []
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
    template: Path | str | ParsedMolecule | None = None,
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

    working_molecule = Chem.RemoveHs(Chem.Mol(conversion_molecule))
    canonical_smiles = Chem.MolToSmiles(working_molecule, canonical=True, isomericSmiles=False)
    isomeric_smiles = Chem.MolToSmiles(working_molecule, canonical=True, isomericSmiles=True)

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
        formal_charge=sum(atom.GetFormalCharge() for atom in working_molecule.GetAtoms()),
        defined_stereocenter_count=count_defined_stereocenters(working_molecule),
    )


def _convert_pdb_record(
    record: ParsedMolecule,
    *,
    template: Path | str | ParsedMolecule | None,
) -> tuple[Mol, ConversionConfidence, tuple[ScientificWarning, ...]]:
    pdb_molecule = _load_molecule_from_block(record.structure_block, source_format=SourceFormat.PDB)
    Chem.SanitizeMol(pdb_molecule)
    if template is None:
        warning = ScientificWarning(
            code=WarningCode.AMBIGUOUS_BOND_ORDER,
            message=(
                "PDB connectivity was converted without an explicit curated template; "
                "bond-order confidence remains ambiguous."
            ),
            subject_id=record.record.user_id,
            details={
                "source_format": record.source_format.value,
                "source_locator": record.source_locator.model_dump(mode="json"),
            },
        )
        return pdb_molecule, ConversionConfidence.WARNING, (warning,)

    template_molecule = _load_template_molecule(template)
    assigned_molecule = AllChem.AssignBondOrdersFromTemplate(
        Chem.RemoveHs(template_molecule),
        Chem.RemoveHs(pdb_molecule),
    )
    Chem.SanitizeMol(assigned_molecule)
    return assigned_molecule, ConversionConfidence.HIGH, ()


def _load_template_molecule(template: Path | str | ParsedMolecule) -> Mol:
    if isinstance(template, ParsedMolecule):
        molecule = _load_molecule_from_block(
            template.structure_block,
            source_format=template.source_format,
        )
        Chem.SanitizeMol(molecule)
        return molecule

    if isinstance(template, Path):
        return _load_template_from_path(template)

    template_path = Path(template)
    if template_path.exists():
        return _load_template_from_path(template_path)

    molecule = Chem.MolFromSmiles(template)
    if molecule is None:
        raise ValueError("Template SMILES could not be parsed.")
    Chem.SanitizeMol(molecule)
    return molecule


def _load_template_from_path(path: Path) -> Mol:
    batch: MoleculeParseBatch = parse_molecules(path)
    if batch.success_count == 0:
        raise ValueError(f"Template path '{path.name}' did not contain a parseable molecule.")
    return _load_molecule_from_block(
        batch.successes[0].structure_block,
        source_format=batch.successes[0].source_format,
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


__all__ = [
    "ConversionBatchResult",
    "ConversionConfidence",
    "ConversionOutcome",
    "ConversionResult",
    "convert_file_to_smiles",
    "convert_to_smiles",
]
