from __future__ import annotations

import csv
from pathlib import Path
from uuid import UUID

import pytest
from openpyxl import load_workbook

from pharmvalidate.adapters.smiles2docking import (
    Smiles2DockingImportMapping,
    export_smiles2docking_input,
    import_smiles2docking_results,
)
from pharmvalidate.chemistry import convert_file_to_smiles
from pharmvalidate.domain.molecules import MoleculeRecord

FIXTURES_ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "molecules"


@pytest.fixture
def conversion_results():
    neutral = convert_file_to_smiles(FIXTURES_ROOT / "acetic_acid_template.sdf").results[0]
    charged = convert_file_to_smiles(FIXTURES_ROOT / "methylammonium_charged.sdf").results[0]
    return neutral, charged


@pytest.fixture
def spreadsheet_rows(parent_uuid: UUID) -> list[dict[str, str]]:
    return [
        {
            "Parent_UUID": str(parent_uuid),
            "Microspecies_ID": "CHEMBL1__ms01",
            "SMILES": "CCO",
            "Canonical_SMILES": "CCO",
            "Isomeric_SMILES": "CCO",
            "Formal_Charge": "0",
        },
        {
            "Parent_UUID": str(parent_uuid),
            "Microspecies_ID": "CHEMBL1__ms02",
            "SMILES": "C[NH3+]",
            "Canonical_SMILES": "C[NH3+]",
            "Isomeric_SMILES": "C[NH3+]",
            "Formal_Charge": "1",
        },
    ]


@pytest.fixture
def parent_uuid() -> UUID:
    return UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")


def test_smiles2docking_csv_contains_expected_columns(
    tmp_path: Path,
    conversion_results,
) -> None:
    output = tmp_path / "input.csv"

    export_smiles2docking_input(conversion_results, output, "csv")

    rows = list(csv.DictReader(output.open(encoding="utf-8", newline="")))
    assert rows
    assert list(rows[0]) == [
        "Molecule_ID",
        "SMILES",
        "Canonical_SMILES",
        "Isomeric_SMILES",
        "Formal_Charge",
        "Parent_UUID",
    ]
    assert rows[1]["Formal_Charge"] == "1"


def test_smiles2docking_smi_uses_tabular_header_and_rows(
    tmp_path: Path,
    conversion_results,
) -> None:
    output = tmp_path / "input.smi"

    export_smiles2docking_input(conversion_results, output, "smi")

    lines = output.read_text(encoding="utf-8").splitlines()
    assert lines[0].split("\t") == [
        "Molecule_ID",
        "SMILES",
        "Canonical_SMILES",
        "Isomeric_SMILES",
        "Formal_Charge",
        "Parent_UUID",
    ]
    assert len(lines) == 3


def test_smiles2docking_xlsx_contains_readme_and_molecules_sheet(
    tmp_path: Path,
    conversion_results,
) -> None:
    output = tmp_path / "input.xlsx"

    export_smiles2docking_input(conversion_results, output, "xlsx")

    workbook = load_workbook(output)
    assert workbook.sheetnames == ["README", "Molecules"]
    assert workbook["README"]["A1"].value == "SMILES2Docking Export"
    assert [cell.value for cell in workbook["Molecules"][1]] == [
        "Molecule_ID",
        "SMILES",
        "Canonical_SMILES",
        "Isomeric_SMILES",
        "Formal_Charge",
        "Parent_UUID",
    ]


def test_export_neutralizes_formula_injection_without_touching_smiles(
    tmp_path: Path,
    conversion_results,
) -> None:
    _, charged = conversion_results
    injected = charged.model_copy(
        update={
            "record": MoleculeRecord(
                uuid=charged.record.uuid,
                user_id="=SUM(A1:A2)",
                canonical_smiles=charged.record.canonical_smiles,
                original_smiles=charged.record.original_smiles,
                isomeric_smiles=charged.record.isomeric_smiles,
            )
        }
    )

    csv_output = tmp_path / "formula.csv"
    xlsx_output = tmp_path / "formula.xlsx"

    export_smiles2docking_input([injected], csv_output, "csv")
    export_smiles2docking_input([injected], xlsx_output, "xlsx")

    csv_row = next(csv.DictReader(csv_output.open(encoding="utf-8", newline="")))
    assert csv_row["Molecule_ID"] == "'=SUM(A1:A2)"
    assert csv_row["SMILES"] == charged.isomeric_smiles

    workbook = load_workbook(xlsx_output)
    assert workbook["Molecules"]["A2"].value == "'=SUM(A1:A2)"
    assert workbook["Molecules"]["B2"].value == charged.isomeric_smiles
    assert "formula injection" in str(workbook["README"]["A4"].value).lower()


def test_import_preserves_parent_uuid_and_creates_distinct_microspecies_uuids(
    tmp_path: Path,
    spreadsheet_rows: list[dict[str, str]],
    parent_uuid: UUID,
) -> None:
    path = tmp_path / "results.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(spreadsheet_rows[0]))
        writer.writeheader()
        writer.writerows(spreadsheet_rows)

    imported = import_smiles2docking_results(
        path,
        mapping=Smiles2DockingImportMapping(user_id_column=("Microspecies_ID",)),
    )

    assert len(imported) == 2
    assert imported.errors == ()
    assert {record.parent_uuid for record in imported.records} == {parent_uuid}
    assert [record.formal_charge for record in imported.records] == [0, 1]
    assert len({record.uuid for record in imported.records}) == 2


def test_import_reports_row_errors_without_stopping_safe_batch(
    tmp_path: Path,
    parent_uuid: UUID,
) -> None:
    path = tmp_path / "mixed_results.csv"
    rows = [
        {
            "Parent_UUID": str(parent_uuid),
            "Microspecies_ID": "CHEMBL1__ms01",
            "SMILES": "CCO",
            "Formal_Charge": "0",
        },
        {
            "Parent_UUID": str(parent_uuid),
            "Microspecies_ID": "CHEMBL1__ms01",
            "SMILES": "CCO",
            "Formal_Charge": "0",
        },
        {
            "Parent_UUID": str(parent_uuid),
            "Microspecies_ID": "CHEMBL1__ms03",
            "SMILES": "C[NH3+]",
            "Formal_Charge": "not-an-int",
        },
        {
            "Parent_UUID": str(parent_uuid),
            "Microspecies_ID": "CHEMBL1__ms04",
            "SMILES": "CCN",
            "Formal_Charge": "1",
        },
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    imported = import_smiles2docking_results(
        path,
        mapping=Smiles2DockingImportMapping(user_id_column=("Microspecies_ID",)),
    )

    assert [record.user_id for record in imported.records] == ["CHEMBL1__ms01", "CHEMBL1__ms04"]
    assert [error.row_number for error in imported.errors] == [3, 4]
    assert "Duplicate microspecies identifier" in imported.errors[0].message
    assert "Invalid formal charge" in imported.errors[1].message


def test_import_rejects_ambiguous_and_missing_column_mappings(tmp_path: Path) -> None:
    path = tmp_path / "ambiguous.csv"
    rows = [
        {
            "Parent_UUID": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            "Microspecies_ID": "CHEMBL1__ms01",
            "Molecule_ID": "CHEMBL1",
            "Formal_Charge": "0",
        }
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    with pytest.raises(ValueError, match="Ambiguous column mapping"):
        import_smiles2docking_results(path)

    missing_path = tmp_path / "missing.csv"
    with missing_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["Microspecies_ID", "Formal_Charge"],
        )
        writer.writeheader()
        writer.writerow({"Microspecies_ID": "CHEMBL1__ms01", "Formal_Charge": "0"})

    with pytest.raises(ValueError, match="Missing required column"):
        import_smiles2docking_results(
            missing_path,
            mapping=Smiles2DockingImportMapping(user_id_column=("Microspecies_ID",)),
        )


def test_import_round_trip_from_exported_csv(
    tmp_path: Path,
    conversion_results,
) -> None:
    output = tmp_path / "roundtrip.csv"

    export_smiles2docking_input(conversion_results, output, "csv")
    imported = import_smiles2docking_results(output)

    assert [record.user_id for record in imported.records] == [
        result.record.user_id for result in conversion_results
    ]
    assert [record.parent_uuid for record in imported.records] == [
        result.record.uuid for result in conversion_results
    ]
    assert [record.formal_charge for record in imported.records] == [
        result.formal_charge for result in conversion_results
    ]


def test_export_rejects_unknown_format(tmp_path: Path, conversion_results) -> None:
    with pytest.raises(ValueError, match="Unsupported SMILES2Docking export format"):
        export_smiles2docking_input(conversion_results, tmp_path / "input.txt", "txt")
