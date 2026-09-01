from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
from openpyxl import Workbook, load_workbook
from pydantic import ValidationError

from pharmvalidate.datasets import (
    DatasetImportError,
    DatasetTemplateKind,
    apply_column_mapping,
    audit_dataset,
    generate_dataset_template,
    generate_dataset_templates,
    preview_dataset,
)
from pharmvalidate.domain.datasets import (
    ColumnMapping,
    DatasetAuditResult,
    DatasetClass,
    DatasetIssueCode,
    DatasetIssueSeverity,
    DatasetMappingResult,
    DatasetRecord,
    DatasetRow,
)


def _write_xlsx(path: Path, rows: Sequence[Sequence[object]], *, title: str = "Data") -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = title
    for row in rows:
        sheet.append(cast(list[Any], list(row)))
    workbook.save(path)


def _attempt_mapping_mutation(target: object, key: str, value: object) -> None:
    cast(Any, target)[key] = value


def test_flexible_csv_mapping_normalizes_without_modifying_source(tmp_path: Path) -> None:
    source = tmp_path / "activity.csv"
    source.write_text(
        "Compound,Known active,Fit value,SMILES\n" "CMP-1,Active,1.25,CCO\n" "CMP-2,ACT,0.50,CCN\n",
        encoding="utf-8",
    )
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    preview = preview_dataset(source)
    mapped = apply_column_mapping(
        preview,
        ColumnMapping(
            molecule_id="Compound",
            experimental_class="Known active",
            score="Fit value",
            structure="SMILES",
            class_aliases={"ACT": DatasetClass.ACTIVE},
            class_mapping_confirmed=True,
        ),
    )

    assert [row.molecule_id for row in mapped.rows] == ["CMP-1", "CMP-2"]
    assert [row.experimental_class for row in mapped.rows] == [
        DatasetClass.ACTIVE,
        DatasetClass.ACTIVE,
    ]
    assert [row.score for row in mapped.rows] == [1.25, 0.5]
    assert [row.source_row_number for row in mapped.rows] == [2, 3]
    assert mapped.issues == ()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before == preview.source_sha256


def test_csv_preview_reports_ordered_schema_and_quality_summary(tmp_path: Path) -> None:
    source = tmp_path / "preview.csv"
    source.write_text(
        "Compound,Known active,Fit value,Notes\n"
        "CMP-1,Active,1.25,first\n"
        "CMP-1,Decoy,,\n"
        ",Decoy,0,third\n",
        encoding="utf-8",
    )

    preview = preview_dataset(source, sample_size=2)

    assert preview.row_count == 3
    assert [column.name for column in preview.columns] == [
        "Compound",
        "Known active",
        "Fit value",
        "Notes",
    ]
    assert [column.inferred_type for column in preview.columns] == [
        "string",
        "string",
        "number",
        "string",
    ]
    assert len(preview.sample_rows) == 2
    assert preview.missing_counts == {
        "Compound": 1,
        "Fit value": 1,
        "Known active": 0,
        "Notes": 1,
    }
    assert preview.duplicate_candidate_ids == ("CMP-1",)
    assert preview.unique_class_values == ("Active", "Decoy")
    assert preview.source_rows[0]["Fit value"] == "1.25"


def test_xlsx_preview_supports_sheet_and_header_selection_without_source_changes(
    tmp_path: Path,
) -> None:
    source = tmp_path / "workbook.xlsx"
    workbook = Workbook()
    instructions = workbook.active
    assert instructions is not None
    instructions.title = "Instructions"
    instructions.append(["Read me"])
    data = workbook.create_sheet("Activity")
    data.append(["metadata", None, None])
    data.append(["Molecule_ID", "Class", "Score"])
    data.append(["CMP-1", "active", 2.5])
    data.append(["CMP-2", "decoy", None])
    workbook.save(source)
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    preview = preview_dataset(source, sheet_name="Activity", header_row=2)

    assert preview.sheet_name == "Activity"
    assert preview.row_count == 2
    assert [column.inferred_type for column in preview.columns] == [
        "string",
        "string",
        "number",
    ]
    assert preview.missing_counts["Score"] == 1
    assert preview.unique_class_values == ("active", "decoy")
    assert preview.source_row_numbers == (3, 4)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_xlsx_preview_ignores_blank_rows_and_preserves_physical_row_numbers(
    tmp_path: Path,
) -> None:
    source = tmp_path / "blank_rows.xlsx"
    _write_xlsx(
        source,
        [
            ["Molecule_ID", "Class", "Score"],
            ["CMP-1", "active", 2.5],
            [None, None, None],
            ["   ", "", None],
            ["CMP-2", "decoy", 1.0],
            ["   ", "", None],
        ],
    )

    preview = preview_dataset(source, max_rows=2)
    mapped = apply_column_mapping(
        preview,
        ColumnMapping(molecule_id="Molecule_ID", experimental_class="Class", score="Score"),
    )

    assert preview.row_count == 2
    assert preview.source_row_numbers == (2, 5)
    assert [row.source_row_number for row in mapped.rows] == [2, 5]
    with pytest.raises(DatasetImportError, match="row limit"):
        preview_dataset(source, max_rows=1)
    with pytest.raises(DatasetImportError, match="source-row scan limit"):
        preview_dataset(source, max_rows=2, max_source_rows_scanned=2)


def test_xlsx_preview_rejects_populated_cell_beyond_declared_header_width(
    tmp_path: Path,
) -> None:
    source = tmp_path / "extra_data_column.xlsx"
    # Header validation discovers the worksheet's full used width before rows are sliced.
    _write_xlsx(
        source,
        [
            ["Molecule_ID", "Class", "Score"],
            ["CMP-1", "active", 2.5, "UNDECLARED_VALUE"],
        ],
    )

    with pytest.raises(DatasetImportError, match="blank header at column 4"):
        preview_dataset(source)


def test_header_only_xlsx_returns_empty_bounded_preview(tmp_path: Path) -> None:
    source = tmp_path / "header_only.xlsx"
    _write_xlsx(source, [["Molecule_ID", "Class", "Score"]])

    preview = preview_dataset(source)

    assert preview.row_count == 0
    assert preview.source_rows == ()
    assert preview.source_row_numbers == ()


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        (["Molecule_ID", "", "Score"], "blank header"),
        (["Molecule_ID", "Class", "Molecule_ID"], "duplicate header"),
    ],
)
@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
def test_preview_rejects_blank_and_duplicate_headers(
    tmp_path: Path,
    headers: list[str],
    message: str,
    suffix: str,
) -> None:
    source = tmp_path / f"invalid.{suffix}"
    if suffix == "csv":
        source.write_text(",".join(headers) + "\nA,active,1\n", encoding="utf-8")
    else:
        _write_xlsx(source, [headers, ["A", "active", 1]])

    with pytest.raises(DatasetImportError, match=message):
        preview_dataset(source)


def test_preview_validates_path_suffix_sheet_header_and_limits(tmp_path: Path) -> None:
    with pytest.raises(DatasetImportError, match="regular file"):
        preview_dataset(tmp_path)

    unsupported = tmp_path / "input.txt"
    unsupported.write_text("Molecule_ID\nCMP-1\n", encoding="utf-8")
    with pytest.raises(DatasetImportError, match="Unsupported dataset format"):
        preview_dataset(unsupported)

    source = tmp_path / "limited.csv"
    source.write_text("Molecule_ID,Class\nA,active\nB,decoy\n", encoding="utf-8")
    with pytest.raises(DatasetImportError, match="row limit"):
        preview_dataset(source, max_rows=1)
    with pytest.raises(DatasetImportError, match="size limit"):
        preview_dataset(source, max_file_size_bytes=1)
    with pytest.raises(ValueError, match="header_row"):
        preview_dataset(source, header_row=0)

    workbook_path = tmp_path / "sheets.xlsx"
    _write_xlsx(workbook_path, [["Molecule_ID"], ["A"]], title="Available")
    with pytest.raises(DatasetImportError, match="worksheet"):
        preview_dataset(workbook_path, sheet_name="Missing")


def test_csv_preview_rejects_row_width_mismatch_instead_of_shifting_values(
    tmp_path: Path,
) -> None:
    source = tmp_path / "shifted.csv"
    source.write_text(
        "Molecule_ID,Class,Score\nCMP-1,active,1.0,UNEXPECTED\n",
        encoding="utf-8",
    )

    with pytest.raises(DatasetImportError, match="4 fields; expected 3"):
        preview_dataset(source)


def test_class_aliases_require_confirmation_and_reject_normalized_conflicts(
    tmp_path: Path,
) -> None:
    source = tmp_path / "aliases.csv"
    source.write_text("Compound,Known active\nA,ACT\nB,TRUE\nC,1\n", encoding="utf-8")
    preview = preview_dataset(source)

    unconfirmed = apply_column_mapping(
        preview,
        ColumnMapping(
            molecule_id="Compound",
            experimental_class="Known active",
            class_aliases={
                "ACT": DatasetClass.ACTIVE,
                "1": DatasetClass.ACTIVE,
                "TRUE": DatasetClass.ACTIVE,
            },
        ),
    )
    assert unconfirmed.rows[0].experimental_class is None
    assert {issue.code for issue in unconfirmed.issues} == {
        DatasetIssueCode.AMBIGUOUS_CLASS_MAPPING
    }

    confirmed = apply_column_mapping(
        preview,
        ColumnMapping(
            molecule_id="Compound",
            experimental_class="Known active",
            class_aliases={
                "ACT": DatasetClass.ACTIVE,
                "1": DatasetClass.ACTIVE,
                "TRUE": DatasetClass.ACTIVE,
            },
            class_mapping_confirmed=True,
        ),
    )
    assert [row.experimental_class for row in confirmed.rows] == [
        DatasetClass.ACTIVE,
        DatasetClass.ACTIVE,
        DatasetClass.ACTIVE,
    ]

    with pytest.raises(ValidationError, match="conflicting class aliases"):
        ColumnMapping(
            molecule_id="Compound",
            experimental_class="Known active",
            class_aliases={"ACT": DatasetClass.ACTIVE, " act ": DatasetClass.DECOY},
            class_mapping_confirmed=True,
        )

    with pytest.raises(ValidationError, match="conflicting class aliases"):
        ColumnMapping(
            molecule_id="Compound",
            experimental_class="Known active",
            class_aliases={"active": DatasetClass.DECOY},
            class_mapping_confirmed=True,
        )


def test_mapping_reports_missing_nonfinite_and_invalid_scores(tmp_path: Path) -> None:
    source = tmp_path / "scores.csv"
    source.write_text(
        "Molecule_ID,Class,Score\n"
        "A,active,\n"
        "B,decoy,NaN\n"
        "C,decoy,infinity\n"
        "D,active,not-a-number\n",
        encoding="utf-8",
    )
    mapped = apply_column_mapping(
        preview_dataset(source),
        ColumnMapping(molecule_id="Molecule_ID", experimental_class="Class", score="Score"),
    )

    assert all(row.score is None for row in mapped.rows)
    assert [issue.code for issue in mapped.issues] == [
        DatasetIssueCode.MISSING_SCORE,
        DatasetIssueCode.NONFINITE_SCORE,
        DatasetIssueCode.NONFINITE_SCORE,
        DatasetIssueCode.INVALID_SCORE,
    ]
    assert mapped.model_dump_json(serialize_as_any=True)

    audited = audit_dataset(mapped)
    audited_score_issues = [
        issue
        for issue in audited.issues
        if issue.code
        in {
            DatasetIssueCode.MISSING_SCORE,
            DatasetIssueCode.NONFINITE_SCORE,
            DatasetIssueCode.INVALID_SCORE,
        }
    ]
    assert [(issue.code, issue.source_row_numbers) for issue in audited_score_issues] == [
        (DatasetIssueCode.MISSING_SCORE, (2,)),
        (DatasetIssueCode.NONFINITE_SCORE, (3,)),
        (DatasetIssueCode.NONFINITE_SCORE, (4,)),
        (DatasetIssueCode.INVALID_SCORE, (5,)),
    ]


def test_classless_pharmacophore_template_maps_without_inventing_class_issues(
    tmp_path: Path,
) -> None:
    template = tmp_path / "pharmacophore_results.xlsx"
    generate_dataset_template(DatasetTemplateKind.PHARMACOPHORE_RESULTS, template)
    preview = preview_dataset(template, sheet_name="Pharmacophore_Results")
    mapping = ColumnMapping(
        molecule_id="Molecule_ID",
        score="Score",
        result_state="Result_State",
    )

    mapped = apply_column_mapping(preview, mapping)

    assert all(row.experimental_class is None for row in mapped.rows)
    assert not {
        DatasetIssueCode.UNKNOWN_CLASS,
        DatasetIssueCode.AMBIGUOUS_CLASS_MAPPING,
        DatasetIssueCode.MISSING_CLASS,
    }.intersection(issue.code for issue in mapped.issues)
    assert DatasetMappingResult.model_validate_json(mapped.model_dump_json()) == mapped


def test_raw_row_audit_preserves_score_problem_distinctions_and_deduplicates() -> None:
    rows = (
        DatasetRow(
            source_row_number=2,
            molecule_id="A",
            experimental_class=DatasetClass.ACTIVE,
            score=None,
            raw_score=None,
        ),
        DatasetRow(
            source_row_number=3,
            molecule_id="B",
            experimental_class=DatasetClass.ACTIVE,
            score=None,
            raw_score="not-a-number",
        ),
        DatasetRow(
            source_row_number=4,
            molecule_id="C",
            experimental_class=DatasetClass.DECOY,
            score=None,
            raw_score="NaN",
        ),
        DatasetRow(
            source_row_number=5,
            molecule_id="D",
            experimental_class=DatasetClass.DECOY,
            score=None,
            raw_score="infinity",
        ),
    )

    audited = audit_dataset(rows)
    score_issues = [
        issue
        for issue in audited.issues
        if issue.code
        in {
            DatasetIssueCode.MISSING_SCORE,
            DatasetIssueCode.INVALID_SCORE,
            DatasetIssueCode.NONFINITE_SCORE,
        }
    ]

    assert [(issue.code, issue.source_row_numbers) for issue in score_issues] == [
        (DatasetIssueCode.MISSING_SCORE, (2,)),
        (DatasetIssueCode.INVALID_SCORE, (3,)),
        (DatasetIssueCode.NONFINITE_SCORE, (4,)),
        (DatasetIssueCode.NONFINITE_SCORE, (5,)),
    ]
    assert len({(issue.code, issue.source_row_numbers) for issue in score_issues}) == 4


def test_audit_detects_duplicates_structure_conflicts_missing_values_and_ratio(
    tmp_path: Path,
) -> None:
    source = tmp_path / "audit.csv"
    source.write_text(
        "Molecule_ID,Class,Score,SMILES\n"
        "DUP,active,1.0,CCO\n"
        "DUP,active,2.0,CCN\n"
        "OTHER,decoy,3.0,OCC\n"
        "MISSING,,4.0,CCC\n"
        "NO-SCORE,decoy,,not_smiles\n",
        encoding="utf-8",
    )
    mapped = apply_column_mapping(
        preview_dataset(source),
        ColumnMapping(
            molecule_id="Molecule_ID",
            experimental_class="Class",
            score="Score",
            structure="SMILES",
        ),
    )

    audited = audit_dataset(mapped, expected_active_to_decoy_ratio=(0.05, 0.5))
    codes = {issue.code for issue in audited.issues}

    assert DatasetIssueCode.DUPLICATE_ID in codes
    assert DatasetIssueCode.DUPLICATE_STRUCTURE in codes
    assert DatasetIssueCode.CLASS_CONFLICT in codes
    assert DatasetIssueCode.MISSING_CLASS in codes
    assert DatasetIssueCode.MISSING_SCORE in codes
    assert DatasetIssueCode.INVALID_STRUCTURE in codes
    ratio_issue = next(
        issue for issue in audited.issues if issue.code is DatasetIssueCode.UNEXPECTED_CLASS_RATIO
    )
    assert ratio_issue.severity is DatasetIssueSeverity.WARNING
    assert audited.error_count > 0
    assert audited.warning_count > 0
    assert audited.is_valid is False
    assert audited.canonical_structure_by_id["DUP"] in {"CCO", "CCN"}


def test_dataset_models_are_deeply_immutable_and_json_round_trip_safe(tmp_path: Path) -> None:
    source = tmp_path / "immutable.csv"
    source.write_text("Molecule_ID,Class,Score\nA,active,1.0\n", encoding="utf-8")
    preview = preview_dataset(source)

    assert isinstance(preview.missing_counts, MappingProxyType)
    assert isinstance(preview.source_rows[0], MappingProxyType)
    with pytest.raises(TypeError):
        _attempt_mapping_mutation(preview.missing_counts, "Score", 99)
    with pytest.raises(TypeError):
        _attempt_mapping_mutation(preview.source_rows[0], "Score", "99")
    with pytest.raises(ValidationError):
        preview.row_count = 99

    restored = DatasetRecord.model_validate_json(preview.model_dump_json())
    assert restored == preview

    mapped = apply_column_mapping(
        preview,
        ColumnMapping(molecule_id="Molecule_ID", experimental_class="Class", score="Score"),
    )
    restored_mapping = DatasetMappingResult.model_validate_json(mapped.model_dump_json())
    assert restored_mapping == mapped
    audited = audit_dataset(mapped)
    restored_audit = DatasetAuditResult.model_validate_json(audited.model_dump_json())
    assert restored_audit == audited


def test_template_generators_create_documented_formula_safe_workbooks(tmp_path: Path) -> None:
    output_dir = tmp_path / "templates"
    generated = generate_dataset_templates(output_dir)

    assert {path.name for path in generated} == {
        "roc_input_template.xlsx",
        "activity_dataset_template.xlsx",
        "actives_decoys_template.xlsx",
        "pharmacophore_results_template.xlsx",
    }
    for path in generated:
        workbook = load_workbook(path, data_only=False)
        assert workbook.sheetnames[0] == "README"
        assert len(workbook.sheetnames) == 2
        assert "example" in str(workbook["README"]["A4"].value).lower()
        data_sheet = workbook[workbook.sheetnames[1]]
        assert data_sheet.max_row >= 2

    pharmacophore = load_workbook(output_dir / "pharmacophore_results_template.xlsx")
    results = pharmacophore["Pharmacophore_Results"]
    assert [cell.value for cell in results[1]] == [
        "Molecule_ID",
        "Conformer_ID",
        "Score",
        "Result_State",
        "Result_Evidence",
    ]
    assert [results.cell(row=row, column=4).value for row in range(2, 5)] == [
        "valid_score",
        "no_hit",
        "missing_failed",
    ]
    readme_text = "\n".join(
        str(pharmacophore["README"].cell(row=row, column=1).value)
        for row in range(1, pharmacophore["README"].max_row + 1)
    )
    assert "valid_score" in readme_text
    assert "no_hit" in readme_text
    assert "missing_failed" in readme_text
    assert "formula" in readme_text.lower()

    custom = tmp_path / "formula_safe.xlsx"
    generate_dataset_template(
        DatasetTemplateKind.ROC_INPUT,
        custom,
        example_rows=[
            {
                "Molecule_ID": '=HYPERLINK("https://example.invalid")',
                "Class": "active",
                "Score": 1.0,
            }
        ],
    )
    workbook = load_workbook(custom, data_only=False)
    data_sheet = workbook["ROC_Input"]
    assert data_sheet["A2"].value == '\'=HYPERLINK("https://example.invalid")'
    assert data_sheet["A2"].data_type != "f"


def test_column_mapping_rejects_reused_role_columns() -> None:
    with pytest.raises(ValidationError, match="assigned to multiple roles"):
        ColumnMapping(
            molecule_id="Identifier",
            experimental_class="Identifier",
        )

    with pytest.raises(ValidationError, match="assigned to multiple roles"):
        ColumnMapping(
            molecule_id="Identifier",
            score="Observation",
            result_state="Observation",
        )


def test_optional_class_mapping_is_immutable_and_json_round_trip_safe() -> None:
    mapping = ColumnMapping(
        molecule_id="Molecule_ID",
        score="Score",
        result_state="Result_State",
    )

    assert mapping.experimental_class is None
    assert ColumnMapping.model_validate_json(mapping.model_dump_json()) == mapping
    with pytest.raises(ValidationError):
        mapping.result_state = "Other"
