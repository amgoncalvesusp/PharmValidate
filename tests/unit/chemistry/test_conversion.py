from __future__ import annotations

from pathlib import Path

import pytest
from rdkit import Chem

from pharmvalidate.chemistry.conversion import ConversionConfidence, convert_file_to_smiles
from pharmvalidate.chemistry.io import (
    EmptyInputFileError,
    MoleculeParseBatch,
    ParseFailureCode,
    UnsupportedFormatError,
    parse_molecules,
)
from pharmvalidate.chemistry.stereochemistry import count_defined_stereocenters
from pharmvalidate.domain.warnings import WarningCode

FIXTURES_ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "molecules"


@pytest.fixture
def valid_sdf_path() -> Path:
    return FIXTURES_ROOT / "ethanol_explicit.sdf"


@pytest.fixture
def valid_mol_path() -> Path:
    return FIXTURES_ROOT / "ethanol_explicit.mol"


@pytest.fixture
def valid_mol2_path() -> Path:
    return FIXTURES_ROOT / "ethanol_explicit.mol2"


@pytest.fixture
def charged_sdf_path() -> Path:
    return FIXTURES_ROOT / "methylammonium_charged.sdf"


@pytest.fixture
def chiral_sdf_path() -> Path:
    return FIXTURES_ROOT / "lactic_acid_chiral.sdf"


@pytest.fixture
def ambiguous_pdb_path() -> Path:
    return FIXTURES_ROOT / "acetic_acid_ambiguous.pdb"


@pytest.fixture
def curated_template_path() -> Path:
    return FIXTURES_ROOT / "acetic_acid_template.sdf"


def test_parse_batch_preserves_success_view_and_structured_failures() -> None:
    batch = parse_molecules(FIXTURES_ROOT / "partial_invalid.sdf")

    assert isinstance(batch, MoleculeParseBatch)
    assert batch.total_count == 2
    assert batch.success_count == 1
    assert batch.failure_count == 1
    assert len(batch) == 1
    assert batch[0].user_id == "ETHANOL_SDF"

    success = batch.outcomes[0].parsed_molecule
    assert success is not None
    assert success.record.canonical_smiles == "CCO"
    assert success.source_properties["SOURCE_ID"] == "ETHANOL_SDF"
    assert success.source_properties["SERIES"] == "neutral-explicit"

    failure = batch.outcomes[1].failure
    assert failure is not None
    assert failure.code is ParseFailureCode.RECORD_PARSE_FAILED
    assert failure.source_locator.record_index == 2


def test_sdf_mol_and_mol2_to_smiles_are_high_confidence(
    valid_sdf_path: Path,
    valid_mol_path: Path,
    valid_mol2_path: Path,
) -> None:
    for path in (valid_sdf_path, valid_mol_path, valid_mol2_path):
        batch = convert_file_to_smiles(path)

        assert batch.failure_count == 0
        assert len(batch) == 1

        result = batch[0]
        assert result.confidence is ConversionConfidence.HIGH
        assert result.canonical_smiles == "CCO"
        assert result.formal_charge == 0
        assert result.atom_count == 3
        assert not any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_explicit_formats_preserve_charge_and_defined_stereochemistry(
    charged_sdf_path: Path,
    chiral_sdf_path: Path,
) -> None:
    charged_result = convert_file_to_smiles(charged_sdf_path)[0]
    charged_mol = Chem.MolFromSmiles(charged_result.isomeric_smiles)
    assert charged_mol is not None
    assert charged_result.formal_charge == 1
    assert sum(atom.GetFormalCharge() for atom in charged_mol.GetAtoms()) == 1
    assert charged_result.atom_count == 2

    chiral_batch = parse_molecules(chiral_sdf_path)
    chiral_result = convert_file_to_smiles(chiral_sdf_path)[0]
    chiral_input = chiral_batch.outcomes[0].parsed_molecule
    assert chiral_input is not None

    round_tripped = Chem.MolFromSmiles(chiral_result.isomeric_smiles)
    assert round_tripped is not None
    assert chiral_result.atom_count == chiral_input.atom_count == 6
    assert chiral_result.formal_charge == chiral_input.formal_charge == 0
    assert chiral_result.defined_stereocenter_count == 1
    assert count_defined_stereocenters(round_tripped) == 1


def test_ambiguous_pdb_never_reports_high_confidence(ambiguous_pdb_path: Path) -> None:
    result = convert_file_to_smiles(ambiguous_pdb_path)[0]

    assert result.confidence in {
        ConversionConfidence.WARNING,
        ConversionConfidence.AMBIGUOUS,
    }
    assert any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_pdb_with_curated_template_can_recover_high_confidence(
    ambiguous_pdb_path: Path,
    curated_template_path: Path,
) -> None:
    result = convert_file_to_smiles(ambiguous_pdb_path, template=curated_template_path)[0]

    assert result.confidence is ConversionConfidence.HIGH
    assert result.canonical_smiles == "CC(=O)O"
    assert not any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_parse_rejects_empty_and_unsupported_inputs(tmp_path: Path) -> None:
    empty_sdf = tmp_path / "empty.sdf"
    empty_sdf.write_text("", encoding="utf-8")

    unsupported = tmp_path / "molecule.xyz"
    unsupported.write_text("3\nxyz fixture\n", encoding="utf-8")

    with pytest.raises(EmptyInputFileError):
        parse_molecules(empty_sdf)

    with pytest.raises(UnsupportedFormatError):
        parse_molecules(unsupported)
