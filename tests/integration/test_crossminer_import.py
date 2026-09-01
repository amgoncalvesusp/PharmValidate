from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import pytest
from openpyxl import Workbook

from pharmvalidate.adapters import CrossMinerAdapter, CrossMinerScoreField
from pharmvalidate.domain import ColumnMapping, ResultState, ScoreDirection

FIXTURE = (
    Path(__file__).parents[1] / "fixtures" / "crossminer" / "project_generated_fit_results.csv"
)


def _write_xlsx(path: Path, rows: Sequence[Sequence[object]]) -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "CrossMiner Results"
    for row in rows:
        sheet.append(cast(list[Any], list(row)))
    workbook.save(path)


def test_project_generated_crossminer_fit_export_imports_canonical_observations() -> None:
    payload = FIXTURE.read_bytes()
    result = CrossMinerAdapter(score_field=CrossMinerScoreField.FIT).read(FIXTURE)

    assert result.issues == ()
    assert result.source_row_numbers == (2, 3, 4)
    assert [item.result_state for item in result.observations] == [
        ResultState.VALID_SCORE,
        ResultState.NO_HIT,
        ResultState.MISSING_FAILED,
    ]
    valid = result.observations[0]
    assert valid.score == 8.25
    assert valid.score_direction is ScoreDirection.HIGHER_IS_BETTER
    assert valid.parent_molecule_id == "ACTIVE-001"
    assert valid.conformer_id == "ACTIVE-001-ms01-st01-conf0001"
    assert result.provenance.adapter_name == "crossminer"
    assert result.provenance.source_sha256 == hashlib.sha256(payload).hexdigest()
    assert result.provenance.column_mapping.score == "Fit"
    assert result.provenance.metadata["crossminer_score_field"] == "Fit"
    assert result.provenance.metadata["score_direction_basis"] == "recognized_crossminer_field"
    assert FIXTURE.read_bytes() == payload


@pytest.mark.parametrize(
    ("score_field", "expected_direction"),
    [
        (CrossMinerScoreField.FIT, ScoreDirection.HIGHER_IS_BETTER),
        (CrossMinerScoreField.RMSD, ScoreDirection.LOWER_IS_BETTER),
    ],
)
def test_recognized_crossminer_fields_have_exact_documented_direction(
    tmp_path: Path,
    score_field: CrossMinerScoreField,
    expected_direction: ScoreDirection,
) -> None:
    source = tmp_path / "result.csv"
    source.write_text(
        "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,"
        f"{score_field.value},Result_State\n"
        "M1,MS1,ST1,C1,active,0,valid_score\n",
        encoding="utf-8",
    )

    result = CrossMinerAdapter(score_field=score_field).read(source)

    assert result.observations[0].score == 0
    assert result.provenance.score_direction is expected_direction
    assert result.provenance.score_transform == "none"


def test_unknown_metric_requires_explicit_user_mapping_and_direction(tmp_path: Path) -> None:
    source = tmp_path / "unknown.csv"
    source.write_text(
        "Compound,Pose,CustomMetric,Status\nM1,C1,-3.5,valid_score\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="recognized score_field or an explicit mapping"):
        CrossMinerAdapter().read(source)

    adapter = CrossMinerAdapter(
        mapping=ColumnMapping(
            molecule_id="Compound",
            conformer_id="Pose",
            score="CustomMetric",
            result_state="Status",
        ),
        score_direction=ScoreDirection.LOWER_IS_BETTER,
    )
    result = adapter.read(source)
    assert result.observations[0].score == -3.5
    assert result.observations[0].score_direction is ScoreDirection.LOWER_IS_BETTER
    assert result.provenance.metadata["score_direction_basis"] == "explicit_user_mapping"


def test_crossminer_never_guesses_near_match_or_conflicting_direction(tmp_path: Path) -> None:
    near_match = tmp_path / "near.csv"
    near_match.write_text(
        "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,fit score,"
        "Result_State\nM1,MS1,ST1,C1,active,1,valid_score\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Score='Fit'"):
        CrossMinerAdapter(score_field=CrossMinerScoreField.FIT).read(near_match)

    with pytest.raises(ValueError, match="recognized Fit field"):
        CrossMinerAdapter(
            mapping=ColumnMapping(
                molecule_id="Molecule_ID",
                score="Fit",
                result_state="Result_State",
            ),
            score_direction=ScoreDirection.LOWER_IS_BETTER,
        )


def test_crossminer_formula_score_is_a_typed_issue_and_non_csv_is_rejected(
    tmp_path: Path,
) -> None:
    source = tmp_path / "formula.csv"
    source.write_text(
        "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,"
        "Result_State\nM1,MS1,ST1,C1,active,=1+1,valid_score\n",
        encoding="utf-8",
    )
    result = CrossMinerAdapter(score_field=CrossMinerScoreField.FIT).read(source)
    assert result.observations == ()
    assert [issue.code.value for issue in result.issues] == ["INVALID_SCORE"]

    unsupported = tmp_path / "result.txt"
    unsupported.write_text("not a supported export", encoding="utf-8")
    with pytest.raises(ValueError, match="CSV or XLSX"):
        CrossMinerAdapter(score_field=CrossMinerScoreField.FIT).read(unsupported)


def test_crossminer_xlsx_path_preserves_values_and_never_executes_formulas(tmp_path: Path) -> None:
    source = tmp_path / "result.xlsx"
    headers = [
        "Molecule_ID",
        "Microspecies_ID",
        "Stereoisomer_ID",
        "Conformer_ID",
        "Class",
        "RMSD",
        "Result_State",
    ]
    _write_xlsx(
        source,
        [
            headers,
            ["M1", "MS1", "ST1", "C1", "active", 0.75, "valid_score"],
            ["M2", "MS2", "ST2", "C2", "decoy", "=1+1", "valid_score"],
        ],
    )

    result = CrossMinerAdapter(
        score_field=CrossMinerScoreField.RMSD,
        sheet_name="CrossMiner Results",
    ).read(source)

    assert [(item.parent_molecule_id, item.score) for item in result.observations] == [("M1", 0.75)]
    assert result.observations[0].score_direction is ScoreDirection.LOWER_IS_BETTER
    assert [issue.code.value for issue in result.issues] == ["INVALID_SCORE"]
    assert result.issues[0].raw_values["RMSD"] == "=1+1"
    assert result.source_row_numbers == (2, 3)
