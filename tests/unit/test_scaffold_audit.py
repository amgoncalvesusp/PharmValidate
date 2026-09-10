import json

import pytest

from pharmvalidate.application.scaffold_audit import (
    ScaffoldAuditCommand,
    execute_scaffold_audit,
)
from pharmvalidate.datasets.importers import preview_dataset
from pharmvalidate.domain.datasets import ColumnMapping


def command(tmp_path, rows):
    path = tmp_path / "molecules.csv"
    path.write_text("id,class,smiles\n" + rows, encoding="utf-8")
    return ScaffoldAuditCommand(
        dataset=preview_dataset(path),
        mapping=ColumnMapping(
            molecule_id="id",
            structure="smiles",
            experimental_class="class",
            class_mapping_confirmed=True,
        ),
    )


def test_shared_ring_scaffold_and_acyclic_molecules_are_distinct(tmp_path):
    request = command(
        tmp_path, "a,active,c1ccccc1O\nd,decoy,c1ccccc1C\nx,active,CCO\ny,decoy,CCC\n"
    )
    result = execute_scaffold_audit(request)
    assert result.cyclic_count == 2
    assert result.acyclic_count == 2
    assert result.shared_scaffold_count == 1
    assert len(result.scaffolds) == 1
    assert result.scaffolds[0].scaffold_smiles == "c1ccccc1"
    assert result.scaffolds[0].active_ids == ("a",)
    assert result.scaffolds[0].decoy_ids == ("d",)
    assert [row.status for row in result.rows] == ["cyclic", "cyclic", "acyclic", "acyclic"]
    assert all(row.scaffold_smiles is None for row in result.rows[2:])
    assert result.source_sha256 == request.dataset.source_sha256
    assert result.rdkit_version
    assert "not" in result.limitations[0].lower()
    assert execute_scaffold_audit(request) == result


def test_duplicate_parent_rows_all_excluded_and_reasons_retained(tmp_path):
    result = execute_scaffold_audit(
        command(
            tmp_path,
            "same,active,c1ccccc1\nsame,decoy,c1ccccc1\n"
            "bad,active,invalid\n,active,CCO\nunknown,unknown,CCO\nsalt,active,CCO.Cl\n",
        )
    )
    assert result.excluded_count == 6
    assert result.shared_scaffold_count == 0
    assert [row.reason for row in result.rows] == [
        "duplicate_parent_id",
        "duplicate_parent_id",
        "invalid_smiles",
        "missing_parent_id",
        "missing_or_unknown_class",
        "multiple_fragments",
    ]
    assert [row.source_row_number for row in result.rows] == list(range(2, 8))


@pytest.mark.parametrize(
    "smiles,reason",
    [
        ("", "missing_structure"),
        ("CCO annotation", "invalid_smiles"),
        ("C" * 2049, "structure_too_long"),
    ],
)
def test_invalid_structures_never_become_acyclic(tmp_path, smiles, reason):
    result = execute_scaffold_audit(command(tmp_path, f"a,active,{smiles}\n"))
    assert result.rows[0].status == "excluded"
    assert result.rows[0].reason == reason
    assert result.acyclic_count == 0


def test_class_confirmation_required_even_for_standard_labels(tmp_path):
    request = command(tmp_path, "a,active,CCO\n")
    with pytest.raises(ValueError, match="confirm"):
        ScaffoldAuditCommand(
            dataset=request.dataset,
            mapping=request.mapping.model_copy(update={"class_mapping_confirmed": False}),
        )


def test_deterministic_group_order_and_concentration(tmp_path):
    result = execute_scaffold_audit(
        command(tmp_path, "a,active,C1CCCCC1\nb,decoy,c1ccccc1\nc,active,c1ccccc1O\n")
    )
    assert [group.scaffold_smiles for group in result.scaffolds] == sorted(
        group.scaffold_smiles for group in result.scaffolds
    )
    assert sorted(group.fraction_of_cyclic_parents for group in result.scaffolds) == [1 / 3, 2 / 3]
    data = json.loads(result.model_dump_json())
    assert data["mapping"]["structure"] == "smiles"
    assert data["algorithm"] == "RDKit Bemis-Murcko scaffold"
    assert data["include_chirality"] is False


@pytest.mark.parametrize("row_count", [0, 10001])
def test_bounds_are_enforced_before_work(tmp_path, row_count):
    request = command(tmp_path, "a,active,CCO\n")
    rows = request.dataset.source_rows * row_count
    dataset = request.dataset.model_copy(
        update={
            "row_count": row_count,
            "source_rows": rows,
            "source_row_numbers": tuple(range(2, row_count + 2)),
            "sample_rows": rows[:5],
        }
    )
    with pytest.raises(ValueError, match="1 to 10000"):
        ScaffoldAuditCommand(
            dataset=dataset,
            mapping=request.mapping,
        )


def test_structure_mapping_required(tmp_path):
    request = command(tmp_path, "a,active,CCO\n")
    with pytest.raises(ValueError, match="SMILES"):
        ScaffoldAuditCommand(
            dataset=request.dataset, mapping=request.mapping.model_copy(update={"structure": None})
        )


def test_atom_limit_excludes_oversized_molecule(tmp_path):
    result = execute_scaffold_audit(command(tmp_path, "a,active," + "C" * 1001 + "\n"))
    assert result.rows[0].reason == "too_many_atoms"
