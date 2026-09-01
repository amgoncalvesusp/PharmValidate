from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
from pydantic import ValidationError
from rdkit import Chem

from pharmvalidate.chemistry.conversion import (
    ConversionBatchResult,
    ConversionConfidence,
    CuratedBondOrderTemplate,
    convert_file_to_smiles,
)
from pharmvalidate.chemistry.io import (
    EmptyInputFileError,
    InputLimitExceededError,
    MoleculeParseBatch,
    ParseFailure,
    ParseFailureCode,
    SourceLocator,
    parse_molecules,
)
from pharmvalidate.chemistry.stereochemistry import count_defined_stereocenters
from pharmvalidate.domain.warnings import WarningCode

FIXTURES_ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "molecules"


def _attempt_mutation(target: object, key: object, value: object) -> None:
    cast(Any, target)[key] = value


def _smiles_to_molecule_preserving_hydrogens(smiles: str) -> Chem.Mol:
    params = Chem.SmilesParserParams()
    params.removeHs = False
    molecule = Chem.MolFromSmiles(smiles, params)
    assert molecule is not None
    return molecule


def _heavy_atom_smiles(molecule: Chem.Mol) -> str:
    return Chem.MolToSmiles(
        Chem.RemoveHs(Chem.Mol(molecule)),
        canonical=True,
        isomericSmiles=True,
    )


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
    assert success.atom_count == 9
    assert success.heavy_atom_count == 3
    assert success.source_properties["SOURCE_ID"] == "ETHANOL_SDF"
    assert success.source_properties["SERIES"] == "neutral-explicit-h"

    failure = batch.outcomes[1].failure
    assert failure is not None
    assert failure.code is ParseFailureCode.RECORD_PARSE_FAILED
    assert failure.source_locator.record_index == 2


def test_sdf_mol_and_mol2_preserve_total_atom_count_and_round_trip(
    valid_sdf_path: Path,
    valid_mol_path: Path,
    valid_mol2_path: Path,
) -> None:
    for path in (valid_sdf_path, valid_mol_path, valid_mol2_path):
        parsed = parse_molecules(path).successes[0]
        result = convert_file_to_smiles(path)[0]
        round_tripped = _smiles_to_molecule_preserving_hydrogens(result.isomeric_smiles)

        assert result.confidence is ConversionConfidence.HIGH
        assert parsed.atom_count == result.atom_count == 9
        assert parsed.heavy_atom_count == result.heavy_atom_count == 3
        assert parsed.formal_charge == result.formal_charge == 0
        assert round_tripped.GetNumAtoms() == 9
        assert Chem.RemoveHs(Chem.Mol(round_tripped)).GetNumAtoms() == 3
        assert _heavy_atom_smiles(round_tripped) == "CCO"
        assert "[H]" in result.isomeric_smiles
        assert not any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_explicit_formats_preserve_charge_and_defined_stereochemistry(
    charged_sdf_path: Path,
    chiral_sdf_path: Path,
) -> None:
    charged_parsed = parse_molecules(charged_sdf_path).successes[0]
    charged_result = convert_file_to_smiles(charged_sdf_path)[0]
    charged_molecule = _smiles_to_molecule_preserving_hydrogens(charged_result.isomeric_smiles)

    assert charged_parsed.atom_count == charged_result.atom_count == 8
    assert charged_parsed.heavy_atom_count == charged_result.heavy_atom_count == 2
    assert charged_parsed.formal_charge == charged_result.formal_charge == 1
    assert charged_molecule.GetNumAtoms() == 8
    assert sum(atom.GetFormalCharge() for atom in charged_molecule.GetAtoms()) == 1

    chiral_parsed = parse_molecules(chiral_sdf_path).successes[0]
    chiral_result = convert_file_to_smiles(chiral_sdf_path)[0]
    chiral_round_trip = _smiles_to_molecule_preserving_hydrogens(chiral_result.isomeric_smiles)

    assert chiral_parsed.atom_count == chiral_result.atom_count == 12
    assert chiral_parsed.heavy_atom_count == chiral_result.heavy_atom_count == 6
    assert chiral_parsed.formal_charge == chiral_result.formal_charge == 0
    assert chiral_result.defined_stereocenter_count == 1
    assert count_defined_stereocenters(chiral_round_trip) == 1


def test_ambiguous_pdb_without_template_never_reports_high_confidence(
    ambiguous_pdb_path: Path,
) -> None:
    result = convert_file_to_smiles(ambiguous_pdb_path)[0]

    assert result.confidence in {
        ConversionConfidence.WARNING,
        ConversionConfidence.AMBIGUOUS,
    }
    assert any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_raw_smiles_template_does_not_promote_pdb_to_high_confidence(
    ambiguous_pdb_path: Path,
) -> None:
    result = convert_file_to_smiles(ambiguous_pdb_path, template="CC(=O)O")[0]

    assert result.confidence in {
        ConversionConfidence.WARNING,
        ConversionConfidence.AMBIGUOUS,
    }
    assert any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_unmapped_template_path_does_not_promote_pdb_to_high_confidence(
    ambiguous_pdb_path: Path,
    curated_template_path: Path,
) -> None:
    result = convert_file_to_smiles(ambiguous_pdb_path, template=curated_template_path)[0]

    assert result.confidence in {
        ConversionConfidence.WARNING,
        ConversionConfidence.AMBIGUOUS,
    }
    assert any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_curated_template_requires_atom_mapped_smiles(curated_template_path: Path) -> None:
    parsed_template = parse_molecules(curated_template_path).successes[0]

    with pytest.raises(ValueError, match="atom mapping"):
        CuratedBondOrderTemplate.from_parsed_molecule(
            parsed_template,
            atom_mapped_smiles="CC(=O)O",
        )


def test_incompatible_curated_template_does_not_promote_high_confidence(
    valid_sdf_path: Path,
    ambiguous_pdb_path: Path,
) -> None:
    ethanol_template = CuratedBondOrderTemplate.from_parsed_molecule(
        parse_molecules(valid_sdf_path).successes[0],
        atom_mapped_smiles="[CH3:1][CH2:2][OH:3]",
    )

    result = convert_file_to_smiles(ambiguous_pdb_path, template=ethanol_template)[0]

    assert result.confidence in {
        ConversionConfidence.WARNING,
        ConversionConfidence.AMBIGUOUS,
    }
    assert any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_valid_curated_template_can_recover_high_confidence(
    ambiguous_pdb_path: Path,
    curated_template_path: Path,
) -> None:
    parsed_template = parse_molecules(curated_template_path).successes[0]
    template = CuratedBondOrderTemplate.from_parsed_molecule(
        parsed_template,
        atom_mapped_smiles="[CH3:1][C:2](=[O:3])[OH:4]",
        curation_details={"curator": "fixture", "version": 1},
    )

    result = convert_file_to_smiles(ambiguous_pdb_path, template=template)[0]

    assert result.confidence is ConversionConfidence.HIGH
    assert result.canonical_smiles == "CC(=O)O"
    assert result.atom_count == 4
    assert result.heavy_atom_count == 4
    assert not any(w.code is WarningCode.AMBIGUOUS_BOND_ORDER for w in result.warnings)


def test_parse_rejects_empty_and_unsupported_inputs(tmp_path: Path) -> None:
    empty_sdf = tmp_path / "empty.sdf"
    empty_sdf.write_text("", encoding="utf-8")

    unsupported = tmp_path / "molecule.xyz"
    unsupported.write_text("3\nxyz fixture\n", encoding="utf-8")

    with pytest.raises(EmptyInputFileError):
        parse_molecules(empty_sdf)

    with pytest.raises(ValueError, match="Unsupported molecule format"):
        parse_molecules(unsupported)


def test_parse_respects_file_size_and_record_count_boundaries(valid_sdf_path: Path) -> None:
    valid_size = valid_sdf_path.stat().st_size
    batch = parse_molecules(valid_sdf_path, max_file_size_bytes=valid_size, max_records=1)
    assert batch.success_count == 1

    with pytest.raises(InputLimitExceededError, match="byte limit"):
        parse_molecules(valid_sdf_path, max_file_size_bytes=valid_size - 1)

    partial_batch = parse_molecules(FIXTURES_ROOT / "partial_invalid.sdf", max_records=2)
    assert partial_batch.total_count == 2

    with pytest.raises(InputLimitExceededError, match="record limit"):
        parse_molecules(FIXTURES_ROOT / "partial_invalid.sdf", max_records=1)


def test_parse_and_conversion_results_are_json_safe_immutable_and_round_trip(
    valid_sdf_path: Path,
    curated_template_path: Path,
) -> None:
    parsed_batch = parse_molecules(valid_sdf_path)
    conversion_batch = convert_file_to_smiles(valid_sdf_path)
    parsed = parsed_batch.successes[0]
    conversion = conversion_batch[0]
    template = CuratedBondOrderTemplate.from_parsed_molecule(
        parse_molecules(curated_template_path).successes[0],
        atom_mapped_smiles="[CH3:1][C:2](=[O:3])[OH:4]",
        curation_details={"labels": ["trusted"], "metrics": {"score": 1.0}},
    )

    assert isinstance(parsed.source_properties, MappingProxyType)
    assert isinstance(conversion.source_properties, MappingProxyType)
    assert isinstance(template.source_properties, MappingProxyType)
    assert isinstance(template.curation_details, MappingProxyType)
    assert isinstance(template.curation_details["labels"], tuple)
    assert isinstance(template.curation_details["metrics"], MappingProxyType)

    with pytest.raises(TypeError):
        _attempt_mutation(parsed.source_properties, "SOURCE_ID", "OTHER")

    with pytest.raises(TypeError):
        _attempt_mutation(conversion.source_properties, "SERIES", "changed")

    with pytest.raises(TypeError):
        _attempt_mutation(template.curation_details["metrics"], "score", 2.0)

    assert MoleculeParseBatch.model_validate_json(parsed_batch.model_dump_json()) == parsed_batch
    assert (
        ConversionBatchResult.model_validate_json(conversion_batch.model_dump_json())
        == conversion_batch
    )
    assert CuratedBondOrderTemplate.model_validate_json(template.model_dump_json()) == template


@pytest.mark.parametrize("invalid_float", [float("nan"), float("inf"), float("-inf")])
def test_persisted_results_reject_non_json_payloads_and_non_finite_numbers(
    invalid_float: float,
    valid_sdf_path: Path,
) -> None:
    with pytest.raises(ValidationError):
        ParseFailure(
            code=ParseFailureCode.RECORD_PARSE_FAILED,
            message="bad payload",
            source_locator=SourceLocator(source_path="fixture.sdf", record_index=1),
            details={"bad": object()},
        )

    parsed = parse_molecules(valid_sdf_path).successes[0]

    with pytest.raises(ValidationError, match="finite JSON numbers"):
        CuratedBondOrderTemplate.from_parsed_molecule(
            parsed,
            atom_mapped_smiles="[CH3:1][CH2:2][OH:3]",
            curation_details={"score": invalid_float},
        )
