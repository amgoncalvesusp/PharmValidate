"""Validated molecular input adapters for the desktop conformer job boundary."""

from __future__ import annotations

import os
import re
import stat
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from rdkit import Chem, rdBase
from rdkit.Chem.rdchem import Mol

from pharmvalidate.chemistry.conversion import ConversionConfidence, ConversionResult
from pharmvalidate.domain.molecules import MoleculeRecord
from pharmvalidate.jobs.models import ConformerBatchParent, sanitize_parent_prefix
from pharmvalidate.projects import validate_relative_locator

from .molecular import (
    MolecularConversionCommand,
    MolecularConversionOutcome,
    MolecularWorkflowService,
)

MAX_SMILES_BYTES = 5_000_000
MAX_SMILES_RECORDS = 1_000
MAX_SMILES_LENGTH = 16_384
MAX_INPUT_ATOMS = 5_000
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_SUFFIXES = frozenset({".smi", ".smiles", ".txt"})


def load_conformer_molecular(path: Path) -> MolecularConversionOutcome:
    """Load structures with full QC; caller must validate parents before dispatch.

    Conversion evidence is returned even for partial failure so the standalone
    conformer page can explain and export it. Source geometry is not retained.
    """
    return MolecularWorkflowService().convert(
        MolecularConversionCommand(
            source_path=str(path),
            max_file_size_bytes=MAX_SMILES_BYTES,
            max_records=MAX_SMILES_RECORDS,
        )
    )


def conformer_parents_from_conversion(
    outcome: MolecularConversionOutcome,
) -> tuple[ConformerBatchParent, ...]:
    """Retain converted parent identity; do not silently omit failed records."""
    if not isinstance(outcome, MolecularConversionOutcome):
        raise TypeError("A typed MolecularConversionOutcome is required.")
    if outcome.result.failures:
        raise ValueError("Resolve failed conversion records before preparing a conformer job.")
    results = outcome.result.results
    if not results:
        raise ValueError("Conversion contains no successful molecular records.")
    if len(results) > MAX_SMILES_RECORDS:
        raise ValueError("Converted molecules exceed the conformer input record limit.")
    _validate_unique_records(tuple(item.record for item in results))
    return tuple(_converted_parent(result) for result in results)


def load_conformer_smiles(path: Path) -> tuple[ConformerBatchParent, ...]:
    """Read strict UTF-8 SMILES [ID] rows, producing one supplied variant per parent.

    Blank lines are ignored. Headers, comments, extra fields, duplicate/colliding
    IDs, and invalid structures are rejected. Missing IDs use record order.
    """
    payload = _read_smiles_bytes(Path(path))
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("SMILES input must be UTF-8 text.") from error
    if any(ord(character) < 32 and character not in "\t\r\n" for character in text):
        raise ValueError("SMILES input contains invalid control characters.")
    rows = tuple(
        (number, line.strip()) for number, line in enumerate(text.splitlines(), 1) if line.strip()
    )
    if not rows:
        raise ValueError("SMILES input contains no molecular records.")
    if len(rows) > MAX_SMILES_RECORDS:
        raise ValueError("SMILES input exceeds the record limit.")
    source_digest = sha256(payload).hexdigest()
    records = tuple(_smiles_record(row, index, source_digest) for index, row in enumerate(rows, 1))
    _validate_unique_records(tuple(record for record, _molecule in records))
    return tuple(_parent(record, molecule) for record, molecule in records)


def _converted_parent(result: ConversionResult) -> ConformerBatchParent:
    if result.confidence is ConversionConfidence.AMBIGUOUS:
        raise ValueError("Resolve ambiguous molecular conversion before conformer generation.")
    molecule = _parse_smiles(result.isomeric_smiles)
    if (
        Chem.GetFormalCharge(molecule) != result.formal_charge
        or result.record.isomeric_smiles != result.isomeric_smiles
        or result.record.canonical_smiles != result.canonical_smiles
        or Chem.MolToSmiles(molecule, isomericSmiles=False) != result.canonical_smiles
    ):
        raise ValueError("Converted molecular structure and recorded chemical identity disagree.")
    return _parent(result.record, molecule)


def _smiles_record(
    row: tuple[int, str],
    index: int,
    source_digest: str,
) -> tuple[MoleculeRecord, Mol]:
    line_number, line = row
    if len(line) > MAX_SMILES_LENGTH:
        raise ValueError(f"SMILES row {line_number} exceeds the line length limit.")
    fields = line.split()
    if len(fields) not in {1, 2}:
        raise ValueError(f"SMILES row {line_number} must contain SMILES and an optional ID.")
    identifier = fields[1] if len(fields) == 2 else f"molecule_{index:06d}"
    _validate_identifier(identifier)
    try:
        molecule = _parse_smiles(fields[0])
    except ValueError as error:
        raise ValueError(
            f"SMILES row {line_number} contains an invalid or unsupported structure."
        ) from error
    return MoleculeRecord(
        uuid=uuid5(NAMESPACE_URL, f"pharmvalidate:smiles:v1:{source_digest}:{index}:{identifier}"),
        user_id=identifier,
        canonical_smiles=Chem.MolToSmiles(molecule, isomericSmiles=False),
        isomeric_smiles=Chem.MolToSmiles(molecule, isomericSmiles=True),
        original_smiles=fields[0],
    ), molecule


def _parse_smiles(value: str) -> Mol:
    if not isinstance(value, str) or not value or len(value) > MAX_SMILES_LENGTH:
        raise ValueError("SMILES must be a nonempty bounded string.")
    parameters = Chem.SmilesParserParams()
    parameters.removeHs = False
    parameters.parseName = False
    parameters.allowCXSMILES = False
    with rdBase.BlockLogs():
        molecule = Chem.MolFromSmiles(value, parameters)
    if molecule is None or not 0 < molecule.GetNumAtoms() <= MAX_INPUT_ATOMS:
        raise ValueError("SMILES structure is invalid or exceeds the atom limit.")
    return molecule


def _parent(record: MoleculeRecord, molecule: Mol) -> ConformerBatchParent:
    prefix = sanitize_parent_prefix(record.user_id)
    structure_identity = Chem.MolToSmiles(molecule, isomericSmiles=True)
    microspecies_uuid = uuid5(record.uuid, f"supplied-microspecies:v1:{structure_identity}")
    return ConformerBatchParent.from_structure(
        parent_record=record,
        microspecies_uuid=microspecies_uuid,
        microspecies_id=f"{prefix}__ms01",
        microspecies_index=1,
        formal_charge=Chem.GetFormalCharge(molecule),
        stereoisomer_uuid=uuid5(
            microspecies_uuid, f"supplied-stereoisomer:v1:{structure_identity}"
        ),
        stereoisomer_id=f"{prefix}__ms01__st01",
        stereoisomer_index=1,
        molecule=molecule,
    )


def _validate_unique_records(records: tuple[MoleculeRecord, ...]) -> None:
    identities: set[UUID] = set()
    names: set[str] = set()
    for record in records:
        _validate_identifier(record.user_id)
        canonical = sanitize_parent_prefix(record.user_id).casefold()
        if record.uuid in identities or canonical in names:
            raise ValueError("Duplicate molecular UUID or colliding canonical molecule ID.")
        identities.add(record.uuid)
        names.add(canonical)


def _validate_identifier(value: str) -> None:
    if _IDENTIFIER.fullmatch(value) is None or value.endswith("."):
        raise ValueError(
            "Molecule ID must use 1-96 safe letters, digits, dots, hyphens or underscores."
        )
    try:
        validate_relative_locator(value)
    except ValueError as error:
        raise ValueError("Molecule ID is not portable or contains an unsafe path.") from error


def _read_smiles_bytes(path: Path) -> bytes:
    if path.suffix.casefold() not in _SUFFIXES:
        raise ValueError("SMILES input extension must be .smi, .smiles, or .txt.")
    try:
        metadata = path.stat(follow_symlinks=False)
        attributes = getattr(metadata, "st_file_attributes", 0)
        if not stat.S_ISREG(metadata.st_mode) or attributes & 0x400:
            raise ValueError("SMILES input must be a regular file without links or reparse points.")
        if metadata.st_size > MAX_SMILES_BYTES:
            raise ValueError("SMILES input exceeds the byte limit.")
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(metadata, opened):
                raise ValueError("SMILES input changed while being opened.")
            payload = stream.read(MAX_SMILES_BYTES + 1)
        if len(payload) > MAX_SMILES_BYTES:
            raise ValueError("SMILES input exceeds the byte limit.")
        return payload
    except OSError as error:
        raise ValueError("SMILES input could not be read.") from error


__all__ = [
    "conformer_parents_from_conversion",
    "load_conformer_molecular",
    "load_conformer_smiles",
]
