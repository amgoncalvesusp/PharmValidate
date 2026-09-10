from __future__ import annotations

from pathlib import Path

import pytest
from rdkit import Chem

from pharmvalidate.application.molecular import MolecularConversionOutcome
from pharmvalidate.application.molecular_inputs import (
    conformer_parents_from_conversion,
    load_conformer_smiles,
)
from pharmvalidate.chemistry import convert_file_to_smiles
from pharmvalidate.chemistry.conversion import ConversionConfidence, ConversionOutcome
from pharmvalidate.chemistry.io import ParseFailure, ParseFailureCode, SourceLocator

CHEMICAL_SMILES = "[13CH3][C@H](O)[NH3+]"


@pytest.fixture
def conversion(tmp_path: Path) -> MolecularConversionOutcome:
    source = tmp_path / "input.sdf"
    molecule = Chem.MolFromSmiles(CHEMICAL_SMILES)
    assert molecule is not None
    molecule.SetProp("_Name", "ligand_01")
    source.write_text(Chem.MolToMolBlock(molecule) + "\n$$$$\n", encoding="utf-8")
    return MolecularConversionOutcome.from_batch(convert_file_to_smiles(source))


def test_conversion_preserves_parent_identity_and_chemical_lineage(
    conversion: MolecularConversionOutcome,
) -> None:
    parents = conformer_parents_from_conversion(conversion)
    assert parents == conformer_parents_from_conversion(conversion)
    assert len(parents) == 1
    parent = parents[0]
    assert parent.parent_record == conversion.result.results[0].record
    assert len(parent.variants) == 1
    variant = parent.variants[0]
    assert variant.microspecies_record.parent_uuid == parent.parent_record.uuid
    assert variant.stereoisomer_record.parent_uuid == variant.microspecies_record.uuid
    assert variant.microspecies_record.uuid.version == variant.stereoisomer_record.uuid.version == 5
    assert variant.microspecies_record.formal_charge == 1
    molecule = Chem.MolFromMolBlock(variant.structure_block)
    assert molecule is not None
    assert Chem.MolToSmiles(molecule) == Chem.MolToSmiles(Chem.MolFromSmiles(CHEMICAL_SMILES))


def test_smiles_loader_preserves_chemistry_and_generates_stable_missing_ids(tmp_path: Path) -> None:
    source = tmp_path / "molecules.smi"
    source.write_text(f"{CHEMICAL_SMILES} ligand\n\nCCO\n", encoding="utf-8")
    parents = load_conformer_smiles(source)
    assert parents == load_conformer_smiles(source)
    assert [item.parent_record.user_id for item in parents] == ["ligand", "molecule_000002"]
    assert parents[0].variants[0].microspecies_record.formal_charge == 1
    assert parents[0].parent_record.isomeric_smiles is not None
    assert "13C" in parents[0].parent_record.isomeric_smiles
    assert "@" in parents[0].parent_record.isomeric_smiles
    assert len(parents[0].variants) == len(parents[1].variants) == 1


@pytest.mark.parametrize(
    "text",
    [
        "",
        " \n",
        "invalid_smiles id\n",
        "CCO id extra\n",
        "CCO ../id\n",
        "CCO a/b\n",
        "CCO CON\n",
        "CCO id\nCCC id\n",
        "CCO A-1\nCCC A_1\n",
        "CCO Ligand\nCCC ligand\n",
        "CCO =formula\n",
        "CCO id\x00\n",
    ],
)
def test_smiles_loader_rejects_entire_invalid_input(tmp_path: Path, text: str) -> None:
    source = tmp_path / "bad.smi"
    source.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_conformer_smiles(source)


def test_smiles_input_limits_are_enforced_before_chemistry(tmp_path: Path, monkeypatch) -> None:
    import pharmvalidate.application.molecular_inputs as module

    source = tmp_path / "large.smi"
    source.write_text("CCO one\nCCC two\n", encoding="utf-8")
    monkeypatch.setattr(module, "MAX_SMILES_RECORDS", 1)
    with pytest.raises(ValueError, match="record limit"):
        load_conformer_smiles(source)
    monkeypatch.setattr(module, "MAX_SMILES_BYTES", 2)
    with pytest.raises(ValueError, match="byte limit"):
        load_conformer_smiles(source)


def test_smiles_loader_rejects_unsupported_or_invalid_utf8(tmp_path: Path) -> None:
    source = tmp_path / "data.csv"
    source.write_text("CCO id", encoding="utf-8")
    with pytest.raises(ValueError, match="extension"):
        load_conformer_smiles(source)
    source = tmp_path / "data.smi"
    source.write_bytes(b"CCO id\xff")
    with pytest.raises(ValueError, match="UTF-8"):
        load_conformer_smiles(source)


def test_conversion_rejects_partial_or_ambiguous_imports(
    conversion: MolecularConversionOutcome,
) -> None:
    locator = SourceLocator(source_path="input.sdf", record_index=2)
    failure = ConversionOutcome(
        source_locator=locator,
        failure=ParseFailure(
            code=ParseFailureCode.RECORD_PARSE_FAILED,
            message="Invalid record",
            source_locator=locator,
        ),
    )
    partial = MolecularConversionOutcome.from_batch(
        conversion.result.model_copy(
            update={
                "outcomes": (*conversion.result.outcomes, failure),
            }
        )
    )
    with pytest.raises(ValueError, match="failed"):
        conformer_parents_from_conversion(partial)
    result = conversion.result.results[0].model_copy(
        update={"confidence": ConversionConfidence.AMBIGUOUS}
    )
    ambiguous = MolecularConversionOutcome.from_batch(
        conversion.result.model_copy(
            update={
                "outcomes": (
                    ConversionOutcome(source_locator=result.source_locator, result=result),
                ),
            }
        )
    )
    with pytest.raises(ValueError, match="ambiguous"):
        conformer_parents_from_conversion(ambiguous)


def test_conversion_rejects_duplicate_identity(conversion: MolecularConversionOutcome) -> None:
    duplicate = MolecularConversionOutcome.from_batch(
        conversion.result.model_copy(
            update={
                "outcomes": conversion.result.outcomes * 2,
            }
        )
    )
    with pytest.raises(ValueError, match="Duplicate"):
        conformer_parents_from_conversion(duplicate)


def test_conversion_rejects_inconsistent_charge_but_preserves_warning_confidence(
    conversion: MolecularConversionOutcome,
) -> None:
    original = conversion.result.results[0]
    for charge, confidence, accepted in (
        (original.formal_charge, ConversionConfidence.WARNING, True),
        (0, ConversionConfidence.HIGH, False),
    ):
        result = original.model_copy(update={"formal_charge": charge, "confidence": confidence})
        changed = MolecularConversionOutcome.from_batch(
            conversion.result.model_copy(
                update={
                    "outcomes": (
                        ConversionOutcome(source_locator=result.source_locator, result=result),
                    ),
                }
            )
        )
        if accepted:
            assert conformer_parents_from_conversion(changed)[0].parent_record == original.record
        else:
            with pytest.raises(ValueError, match="disagree"):
                conformer_parents_from_conversion(changed)


def test_conversion_rejects_empty_and_untyped_outcomes(
    conversion: MolecularConversionOutcome,
) -> None:
    with pytest.raises(TypeError, match="typed"):
        conformer_parents_from_conversion(None)  # type: ignore[arg-type]
    empty = MolecularConversionOutcome.from_batch(
        conversion.result.model_copy(update={"outcomes": ()})
    )
    with pytest.raises(ValueError, match="no successful"):
        conformer_parents_from_conversion(empty)


def test_smiles_loader_bounds_line_and_atom_work(tmp_path: Path, monkeypatch) -> None:
    import pharmvalidate.application.molecular_inputs as module

    source = tmp_path / "bounded.smi"
    source.write_text("CCO molecule", encoding="utf-8")
    monkeypatch.setattr(module, "MAX_SMILES_LENGTH", 4)
    with pytest.raises(ValueError, match="line length"):
        load_conformer_smiles(source)
    monkeypatch.setattr(module, "MAX_SMILES_LENGTH", 100)
    monkeypatch.setattr(module, "MAX_INPUT_ATOMS", 2)
    with pytest.raises(ValueError, match="unsupported structure"):
        load_conformer_smiles(source)


def test_smiles_loader_rejects_missing_or_nonregular_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="could not be read"):
        load_conformer_smiles(tmp_path / "missing.smi")
    folder = tmp_path / "folder.smi"
    folder.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        load_conformer_smiles(folder)


@pytest.mark.parametrize("name", ["ethanol_explicit.sdf", "ethanol_explicit.mol2"])
def test_direct_structure_loader_preserves_conversion_evidence(name: str) -> None:
    from pharmvalidate.application.molecular_inputs import load_conformer_molecular

    source = Path(__file__).parents[2] / "fixtures" / "molecules" / name
    outcome = load_conformer_molecular(source)
    parents = conformer_parents_from_conversion(outcome)
    assert len(parents) == 1
    assert parents[0].parent_record == outcome.result.results[0].record
    assert outcome.result.source_path == str(source)
    assert outcome.result.results[0].source_locator.source_path == str(source)


def test_direct_structure_loader_retains_failures_for_qc() -> None:
    from pharmvalidate.application.molecular_inputs import load_conformer_molecular

    source = Path(__file__).parents[2] / "fixtures" / "molecules" / "partial_invalid.sdf"
    outcome = load_conformer_molecular(source)
    assert outcome.result.failures
    with pytest.raises(ValueError, match="failed"):
        conformer_parents_from_conversion(outcome)


@pytest.mark.parametrize("extension", ("sdf", "mol2"))
def test_direct_structure_loader_keeps_every_record(tmp_path: Path, extension: str) -> None:
    from pharmvalidate.application.molecular_inputs import load_conformer_molecular

    fixture = Path(__file__).parents[2] / "fixtures" / "molecules" / f"ethanol_explicit.{extension}"
    content = fixture.read_text(encoding="utf-8")
    source = tmp_path / f"batch.{extension}"
    source.write_text(
        content.rstrip() + "\n" + content.replace("ETHANOL_SDF", "ETHANOL_SECOND"), encoding="utf-8"
    )
    outcome = load_conformer_molecular(source)
    assert len(outcome.result.results) == 2
    parents = conformer_parents_from_conversion(outcome)
    assert len(parents) == 2
    assert parents[0].parent_record.uuid != parents[1].parent_record.uuid


def test_direct_structure_loader_applies_conformer_limits(tmp_path: Path, monkeypatch) -> None:
    import pharmvalidate.application.molecular_inputs as module

    source = tmp_path / "bounded.sdf"
    source.write_text("too large", encoding="utf-8")
    monkeypatch.setattr(module, "MAX_SMILES_BYTES", 2)
    with pytest.raises(ValueError):
        module.load_conformer_molecular(source)
