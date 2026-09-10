from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import cast

from pydantic import Field, field_serializer, field_validator, model_validator
from rdkit import Chem
from rdkit.Chem.rdchem import Mol

from pharmvalidate.chemistry.stereochemistry import count_defined_stereocenters
from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.molecules import MoleculeRecord


class SourceFormat(str, Enum):
    SDF = "sdf"
    MOL = "mol"
    MOL2 = "mol2"
    PDB = "pdb"


class ParseFailureCode(str, Enum):
    RECORD_PARSE_FAILED = "RECORD_PARSE_FAILED"
    RECORD_SANITIZATION_FAILED = "RECORD_SANITIZATION_FAILED"
    RECORD_CONVERSION_FAILED = "RECORD_CONVERSION_FAILED"


class ChemistryInputError(ValueError):
    def __init__(self, path: Path, message: str) -> None:
        self.path = path
        super().__init__(message)


class EmptyInputFileError(ChemistryInputError):
    pass


class UnsupportedFormatError(ChemistryInputError):
    pass


class InputLimitExceededError(ChemistryInputError):
    pass


class SourceLocator(FrozenDomainModel):
    source_path: str
    record_index: int
    record_name: str | None = None


class ParsedMolecule(FrozenDomainModel):
    record: MoleculeRecord
    source_format: SourceFormat
    source_locator: SourceLocator
    source_properties: Mapping[str, object] = Field(default_factory=dict)
    structure_block: str
    atom_count: int
    heavy_atom_count: int
    formal_charge: int
    defined_stereocenter_count: int

    @field_validator("source_properties", mode="before")
    @classmethod
    def _freeze_source_properties(
        cls,
        value: object,
    ) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="source_properties")

    @field_validator("source_properties", mode="after")
    @classmethod
    def _refreeze_source_properties(
        cls,
        value: Mapping[str, object],
    ) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="source_properties")

    @field_serializer("source_properties")
    def _serialize_source_properties(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class ParseFailure(FrozenDomainModel):
    code: ParseFailureCode
    message: str
    source_locator: SourceLocator
    details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("details", mode="before")
    @classmethod
    def _freeze_details(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_validator("details", mode="after")
    @classmethod
    def _refreeze_details(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_serializer("details")
    def _serialize_details(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class ParseOutcome(FrozenDomainModel):
    source_locator: SourceLocator
    parsed_molecule: ParsedMolecule | None = None
    failure: ParseFailure | None = None

    @model_validator(mode="after")
    def _require_exactly_one_result(self) -> ParseOutcome:
        has_parsed = self.parsed_molecule is not None
        has_failure = self.failure is not None
        if has_parsed == has_failure:
            raise ValueError("ParseOutcome must contain exactly one parsed molecule or failure.")
        return self


class MoleculeParseBatch(FrozenDomainModel):
    source_path: str
    source_format: SourceFormat
    outcomes: tuple[ParseOutcome, ...]

    def __len__(self) -> int:
        return len(self.records)

    def __getitem__(self, index: int) -> MoleculeRecord:
        return self.records[index]

    @property
    def records(self) -> tuple[MoleculeRecord, ...]:
        return tuple(
            outcome.parsed_molecule.record
            for outcome in self.outcomes
            if outcome.parsed_molecule is not None
        )

    @property
    def successful_records(self) -> tuple[MoleculeRecord, ...]:
        return self.records

    @property
    def successes(self) -> tuple[ParsedMolecule, ...]:
        return tuple(
            outcome.parsed_molecule
            for outcome in self.outcomes
            if outcome.parsed_molecule is not None
        )

    @property
    def failures(self) -> tuple[ParseFailure, ...]:
        return tuple(outcome.failure for outcome in self.outcomes if outcome.failure is not None)

    @property
    def total_count(self) -> int:
        return len(self.outcomes)

    @property
    def success_count(self) -> int:
        return len(self.successes)

    @property
    def failure_count(self) -> int:
        return len(self.failures)


def detect_source_format(path: Path) -> SourceFormat:
    suffix = path.suffix.lower()
    if suffix == ".sdf":
        return SourceFormat.SDF
    if suffix == ".mol":
        return SourceFormat.MOL
    if suffix == ".mol2":
        return SourceFormat.MOL2
    if suffix == ".pdb":
        return SourceFormat.PDB
    raise UnsupportedFormatError(path, f"Unsupported molecule format for '{path.name}'.")


def parse_molecules(
    path: Path,
    *,
    max_file_size_bytes: int = 5_000_000,
    max_records: int = 1_000,
    max_atoms_per_record: int = 1_000,
) -> MoleculeParseBatch:
    source_path = path.resolve()
    detect_source_format(source_path)
    if min(max_file_size_bytes, max_records, max_atoms_per_record) < 1:
        raise ValueError("Molecular input limits must be positive.")
    with source_path.open("rb") as handle:
        payload = handle.read(max_file_size_bytes + 1)
    return parse_molecule_payload(
        source_path,
        payload,
        max_file_size_bytes=max_file_size_bytes,
        max_records=max_records,
        max_atoms_per_record=max_atoms_per_record,
    )


def parse_molecule_payload(
    path: Path,
    payload: bytes,
    *,
    max_file_size_bytes: int = 5_000_000,
    max_records: int = 1_000,
    max_atoms_per_record: int = 1_000,
) -> MoleculeParseBatch:
    """Parse an exact bounded byte snapshot; provenance refers to the supplied path."""
    if min(max_file_size_bytes, max_records, max_atoms_per_record) < 1:
        raise ValueError("Molecular input limits must be positive.")
    source_path = path.resolve()
    source_format = detect_source_format(source_path)
    file_size = len(payload)
    if file_size == 0:
        raise EmptyInputFileError(source_path, f"Input file '{source_path.name}' is empty.")
    if file_size > max_file_size_bytes:
        raise InputLimitExceededError(
            source_path,
            f"Input file '{source_path.name}' exceeds the {max_file_size_bytes} byte limit.",
        )

    try:
        file_text = payload.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError as exc:
        raise ChemistryInputError(source_path, "Molecular input must be UTF-8 encoded.") from exc
    if not file_text.strip():
        raise EmptyInputFileError(source_path, f"Input file '{source_path.name}' is empty.")

    records = tuple(_iter_structure_blocks(source_path, source_format, file_text))
    if not records:
        raise EmptyInputFileError(source_path, f"Input file '{source_path.name}' is empty.")
    if len(records) > max_records:
        raise InputLimitExceededError(
            source_path,
            f"Input file '{source_path.name}' exceeds the {max_records} record limit.",
        )

    for index, block in enumerate(records, start=1):
        _preflight_structure_block(
            source_path,
            block,
            source_format,
            index,
            max_atoms_per_record,
        )

    outcomes = tuple(
        _parse_structure_block(
            path=source_path,
            source_format=source_format,
            structure_block=structure_block,
            record_index=record_index,
            max_atoms_per_record=max_atoms_per_record,
        )
        for record_index, structure_block in enumerate(records, start=1)
    )
    return MoleculeParseBatch(
        source_path=str(source_path),
        source_format=source_format,
        outcomes=outcomes,
    )


def _iter_structure_blocks(
    path: Path,
    source_format: SourceFormat,
    file_text: str,
) -> Iterator[str]:
    if source_format is SourceFormat.SDF:
        # The blank title is one of the molfile's three positional header lines.
        # Consume the separator's own newline, preserving every record header.
        blocks = re.split(r"(?m)^\$\$\$\$[ \t]*\r?(?:\n|$)", file_text)
        for index, block in enumerate(blocks):
            if block.strip():
                yield block
            elif index < len(blocks) - 1:
                raise ChemistryInputError(path, f"SDF contains an empty record {index + 1}.")
        return

    if source_format is SourceFormat.MOL2:
        markers = list(re.finditer(r"(?m)^@<TRIPOS>MOLECULE\s*$", file_text))
        if not markers:
            raise ChemistryInputError(path, "MOL2 contains no MOLECULE record marker.")
        preamble = file_text[: markers[0].start()]
        if any(
            line.strip() and not line.lstrip().startswith("#") for line in preamble.splitlines()
        ):
            raise ChemistryInputError(path, "MOL2 contains unexpected data before record 1.")
        for index, marker in enumerate(markers):
            end = markers[index + 1].start() if index + 1 < len(markers) else len(file_text)
            yield file_text[marker.start() : end]
        return

    yield file_text


def _preflight_structure_block(
    path: Path,
    block: str,
    source_format: SourceFormat,
    index: int,
    max_atoms: int,
) -> None:
    if len(block.encode("utf-8")) > 1_000_000:
        raise InputLimitExceededError(
            path, f"Molecular record {index} exceeds the 1000000 byte limit."
        )
    lines = block.splitlines()
    declared_atoms = 0
    try:
        if source_format in {SourceFormat.SDF, SourceFormat.MOL} and len(lines) > 3:
            if "V3000" in lines[3]:
                counts = re.search(r"(?m)^M  V30 COUNTS\s+(\d+)", block)
                declared_atoms = int(counts.group(1)) if counts else 0
            else:
                declared_atoms = int(lines[3][:3])
        elif source_format is SourceFormat.MOL2 and len(lines) > 2:
            declared_atoms = int(lines[2].split()[0])
        elif source_format is SourceFormat.PDB:
            declared_atoms = sum(line.startswith(("ATOM  ", "HETATM")) for line in lines)
    except (ValueError, IndexError):
        # The parser will report malformed counts as a record-specific failure.
        pass
    if declared_atoms > max_atoms:
        raise InputLimitExceededError(
            path, f"Molecular record {index} exceeds the {max_atoms} atom limit."
        )
    if source_format is SourceFormat.SDF:
        try:
            _extract_sdf_properties(block)
        except ValueError as exc:
            raise ChemistryInputError(path, f"SDF record {index}: {exc}") from exc


def _parse_structure_block(
    *,
    path: Path,
    source_format: SourceFormat,
    structure_block: str,
    record_index: int,
    max_atoms_per_record: int = 1_000,
) -> ParseOutcome:
    locator = SourceLocator(source_path=str(path), record_index=record_index)
    try:
        molecule = _load_molecule_from_block(structure_block, source_format=source_format)
        if molecule.GetNumAtoms() > max_atoms_per_record:
            raise ValueError(f"Record exceeds the {max_atoms_per_record} atom limit.")
    except ValueError as exc:
        return ParseOutcome(
            source_locator=locator,
            failure=ParseFailure(
                code=ParseFailureCode.RECORD_PARSE_FAILED,
                message=str(exc),
                source_locator=locator,
                details={"source_format": source_format.value},
            ),
        )

    try:
        Chem.SanitizeMol(molecule)
    except Exception as exc:  # pragma: no cover - RDKit raises several exception types.
        return ParseOutcome(
            source_locator=locator,
            failure=ParseFailure(
                code=ParseFailureCode.RECORD_SANITIZATION_FAILED,
                message=f"RDKit sanitization failed: {exc}",
                source_locator=locator,
                details={"source_format": source_format.value},
            ),
        )

    record_name = _extract_record_name(molecule)
    hydrated_locator = SourceLocator(
        source_path=str(path),
        record_index=record_index,
        record_name=record_name,
    )
    properties = _extract_source_properties(
        molecule,
        structure_block=structure_block,
        source_format=source_format,
    )
    user_id = _resolve_user_id(
        properties=properties,
        record_name=record_name,
        path=path,
        index=record_index,
    )
    working_molecule = Chem.Mol(molecule)
    canonical_smiles = Chem.MolToSmiles(working_molecule, canonical=True, isomericSmiles=False)
    isomeric_smiles = Chem.MolToSmiles(working_molecule, canonical=True, isomericSmiles=True)
    heavy_atom_count = Chem.RemoveHs(Chem.Mol(working_molecule)).GetNumAtoms()

    return ParseOutcome(
        source_locator=hydrated_locator,
        parsed_molecule=ParsedMolecule(
            record=MoleculeRecord(
                user_id=user_id,
                canonical_smiles=canonical_smiles,
                original_smiles=None,
                isomeric_smiles=isomeric_smiles,
            ),
            source_format=source_format,
            source_locator=hydrated_locator,
            source_properties=properties,
            structure_block=structure_block,
            atom_count=working_molecule.GetNumAtoms(),
            heavy_atom_count=heavy_atom_count,
            formal_charge=sum(atom.GetFormalCharge() for atom in working_molecule.GetAtoms()),
            defined_stereocenter_count=count_defined_stereocenters(working_molecule),
        ),
    )


def _load_molecule_from_block(
    structure_block: str,
    *,
    source_format: SourceFormat,
) -> Mol:
    molecule: Mol | None
    if source_format in {SourceFormat.SDF, SourceFormat.MOL}:
        molecule = Chem.MolFromMolBlock(
            structure_block,
            sanitize=False,
            removeHs=False,
            strictParsing=True,
        )
    elif source_format is SourceFormat.MOL2:
        molecule = Chem.MolFromMol2Block(
            structure_block,
            sanitize=False,
            removeHs=False,
        )
    elif source_format is SourceFormat.PDB:
        molecule = Chem.MolFromPDBBlock(
            structure_block,
            sanitize=False,
            removeHs=False,
            proximityBonding=False,
        )
    else:  # pragma: no cover - detect_source_format constrains the public call path.
        molecule = None

    if molecule is None:
        raise ValueError(f"RDKit could not parse record as {source_format.value}.")
    return molecule


def _extract_record_name(molecule: Mol) -> str | None:
    if molecule.HasProp("_Name"):
        name = molecule.GetProp("_Name").strip()
        if name:
            return name
    return None


def _extract_source_properties(
    molecule: Mol,
    *,
    structure_block: str,
    source_format: SourceFormat,
) -> Mapping[str, object]:
    properties = cast(
        Mapping[str, object],
        molecule.GetPropsAsDict(includePrivate=False, includeComputed=False),
    )
    normalized = dict(properties)
    if source_format is SourceFormat.SDF:
        normalized.update(_extract_sdf_properties(structure_block))
    record_name = _extract_record_name(molecule)
    if record_name and "_Name" not in normalized:
        normalized["_Name"] = record_name
    return cast(Mapping[str, object], MappingProxyType(dict(sorted(normalized.items()))))


def _extract_sdf_properties(structure_block: str) -> dict[str, str]:
    properties: dict[str, str] = {}
    lines = structure_block.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if stripped.startswith(">") and not ("<" in stripped and ">" in stripped[1:]):
            raise ValueError("malformed SDF property header.")
        if not (stripped.startswith(">") and "<" in stripped and ">" in stripped[1:]):
            index += 1
            continue

        start = stripped.find("<")
        end = stripped.find(">", start + 1)
        if start == -1 or end == -1:
            index += 1
            continue

        raw_property_name = stripped[start + 1 : end]
        property_name = raw_property_name.strip()
        if not property_name:
            raise ValueError("blank SDF property name.")
        if raw_property_name != property_name:
            raise ValueError("SDF property names must not have surrounding whitespace.")
        if property_name in properties:
            raise ValueError(f"duplicate SDF property {property_name!r}.")
        if len(properties) >= 256 or len(property_name) > 256:
            raise ValueError(
                "SDF property limit exceeded (256 properties; 256 characters per name)."
            )
        index += 1
        value_lines: list[str] = []
        while index < len(lines) and lines[index].strip() != "":
            value_lines.append(lines[index])
            index += 1
        properties[property_name] = "\n".join(value_lines)
        index += 1
    return properties


def _resolve_user_id(
    *,
    properties: Mapping[str, object],
    record_name: str | None,
    path: Path,
    index: int,
) -> str:
    for key in ("SOURCE_ID", "source_id", "ID", "id"):
        candidate = properties.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    if record_name:
        return record_name
    if path.suffix.lower() == ".sdf":
        return f"{path.stem}__record_{index:04d}"
    return path.stem


__all__ = [
    "ChemistryInputError",
    "EmptyInputFileError",
    "InputLimitExceededError",
    "MoleculeParseBatch",
    "ParseFailure",
    "ParseFailureCode",
    "ParseOutcome",
    "ParsedMolecule",
    "SourceFormat",
    "SourceLocator",
    "UnsupportedFormatError",
    "detect_source_format",
    "parse_molecules",
    "parse_molecule_payload",
]
