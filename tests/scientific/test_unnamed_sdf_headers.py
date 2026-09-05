"""Blank molfile title lines are structural SDF content, including later records."""

from pathlib import Path

import pytest
from rdkit import Chem

from pharmvalidate.application.molecular import MolecularConversionCommand, MolecularWorkflowService
from pharmvalidate.chemistry.io import parse_molecules


@pytest.mark.parametrize("line_ending", ("\n", "\r\n"))
def test_unnamed_sdf_records_preserve_headers_identity_charge_and_stereo(
    tmp_path: Path, line_ending: str
) -> None:
    source = tmp_path / "unnamed.sdf"
    first = Chem.MolFromSmiles("C[C@H](O)CC")
    second = Chem.MolFromSmiles("[NH3+]CC")
    assert first is not None and second is not None
    assert not first.HasProp("_Name") and not second.HasProp("_Name")
    first.SetProp("COMMENT", "original first record")
    second.SetProp("COMMENT", "original second record")
    with Chem.SDWriter(str(source)) as writer:
        writer.write(first)
        writer.write(second)
    original = source.read_text(encoding="utf-8")
    assert original.startswith("\n")
    source.write_text(original.replace("\n", line_ending), encoding="utf-8", newline="")
    independent = list(Chem.SDMolSupplier(str(source)))
    assert len(independent) == 2 and all(molecule is not None for molecule in independent)

    batch = parse_molecules(source)
    assert batch.success_count == 2, batch.failures
    assert not batch.failures
    records = tuple(item.parsed_molecule for item in batch.outcomes)
    assert all(record is not None for record in records)
    for index, record in enumerate(records, start=1):
        assert record is not None
        assert record.structure_block.startswith("\n")
        assert record.source_locator.record_index == index
        assert record.source_locator.record_name is None
        assert record.record.user_id == f"unnamed__record_{index:04d}"
        assert (
            record.source_properties["COMMENT"]
            == f"original {'first' if index == 1 else 'second'} record"
        )
    assert records[0] is not None and records[1] is not None
    assert records[0].defined_stereocenter_count == 1
    assert records[0].record.isomeric_smiles is not None
    assert "@" in records[0].record.isomeric_smiles
    assert records[1].formal_charge == 1
    outcome = MolecularWorkflowService().convert(
        MolecularConversionCommand(source_path=str(source))
    )
    assert outcome.result.success_count == 2
