from __future__ import annotations

import hashlib
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest
from openpyxl import Workbook
from pydantic import ValidationError

from pharmvalidate.adapters import (
    GenericCSVPharmacophoreAdapter,
    GenericXLSXPharmacophoreAdapter,
    HitEvidencePolicy,
    PharmacophoreResultAdapter,
)
from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    HitStatus,
    PharmacophoreImportResult,
    ResultState,
    ScoreDirection,
)


def _write_xlsx(path: Path, rows: list[list[object]], *, title: str = "Results") -> None:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = title
    for row in rows:
        sheet.append(cast(list[Any], row))
    workbook.save(path)


def _mutate_mapping(target: object, key: str, value: object) -> None:
    cast(Any, target)[key] = value


def test_csv_and_xlsx_with_different_headers_produce_equivalent_observations(
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "generic.csv"
    csv_path.write_text(
        "Parent,Micro,Stereo,Conf,Label,Metric,State\n"
        "MOL-1,MIC-1,ST-1,CONF-1,active,0,valid_score\n"
        "MOL-2,,,,decoy,,no_hit\n"
        "MOL-3,,,,,,missing_failed\n",
        encoding="utf-8",
    )
    xlsx_path = tmp_path / "generic.xlsx"
    _write_xlsx(
        xlsx_path,
        [
            ["Molecule", "Microspecies", "Stereoisomer", "Conformer", "Class", "Fit", "Result"],
            ["MOL-1", "MIC-1", "ST-1", "CONF-1", "active", 0, "valid_score"],
            ["MOL-2", None, None, None, "decoy", None, "no_hit"],
            ["MOL-3", None, None, None, None, None, "missing_failed"],
        ],
    )

    csv_result = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(
            molecule_id="Parent",
            microspecies_id="Micro",
            stereoisomer_id="Stereo",
            conformer_id="Conf",
            experimental_class="Label",
            score="Metric",
            result_state="State",
        ),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    ).read(csv_path)
    xlsx_result = GenericXLSXPharmacophoreAdapter(
        mapping=ColumnMapping(
            molecule_id="Molecule",
            microspecies_id="Microspecies",
            stereoisomer_id="Stereoisomer",
            conformer_id="Conformer",
            experimental_class="Class",
            score="Fit",
            result_state="Result",
        ),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        sheet_name="Results",
    ).read(xlsx_path)

    assert csv_result.issues == xlsx_result.issues == ()
    assert [
        observation.model_dump(exclude={"source_provenance"})
        for observation in csv_result.observations
    ] == [
        observation.model_dump(exclude={"source_provenance"})
        for observation in xlsx_result.observations
    ]
    valid, no_hit, missing = csv_result.observations
    assert valid.score == 0
    assert valid.hit_status is HitStatus.HIT
    assert valid.result_state is ResultState.VALID_SCORE
    assert valid.experimental_class is DatasetClass.ACTIVE
    assert (valid.microspecies_id, valid.stereoisomer_id, valid.conformer_id) == (
        "MIC-1",
        "ST-1",
        "CONF-1",
    )
    assert no_hit.score is None and no_hit.hit_status is HitStatus.NO_HIT
    assert missing.score is None and missing.hit_status is HitStatus.UNKNOWN
    assert missing.experimental_class is None


def test_blank_score_without_evidence_is_missing_failed_and_blank_rows_keep_physical_rows(
    tmp_path: Path,
) -> None:
    source = tmp_path / "physical.xlsx"
    _write_xlsx(
        source,
        [
            ["ID", "Score", "Marker"],
            ["MOL-1", 2.0, "hit"],
            [None, None, None],
            ["MOL-2", None, "no_hit"],
            ["MOL-3", None, None],
        ],
    )
    result = GenericXLSXPharmacophoreAdapter(
        mapping=ColumnMapping(molecule_id="ID", score="Score", hit_status="Marker"),
        score_direction=ScoreDirection.LOWER_IS_BETTER,
    ).read(source)

    assert [item.source_row_number for item in result.observations] == [2, 4, 5]
    assert [item.result_state for item in result.observations] == [
        ResultState.VALID_SCORE,
        ResultState.NO_HIT,
        ResultState.MISSING_FAILED,
    ]
    assert result.source_row_count == 3


@pytest.mark.parametrize(
    ("row", "code"),
    [
        ("M1,1,no_hit,", "CONFLICTING_RESULT_EVIDENCE"),
        ("M2,,hit,", "MISSING_SCORE_FOR_HIT"),
        ("M3,not-a-number,hit,", "INVALID_SCORE"),
        ("M4,NaN,hit,", "NONFINITE_SCORE"),
        ("M5,1,hit,no_hit", "CONFLICTING_RESULT_EVIDENCE"),
        (",1,hit,", "MISSING_PARENT_ID"),
        ("M7,,maybe,", "UNKNOWN_HIT_STATUS"),
        ("M8,,,completed", "UNKNOWN_RESULT_STATE"),
        ("M9,=1+1,hit,", "INVALID_SCORE"),
    ],
)
def test_invalid_rows_become_one_typed_issue_without_synthesized_observation(
    tmp_path: Path,
    row: str,
    code: str,
) -> None:
    source = tmp_path / "invalid.csv"
    source.write_text("ID,Score,Marker,State\n" + row + "\n", encoding="utf-8")
    result = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(
            molecule_id="ID",
            score="Score",
            hit_status="Marker",
            result_state="State",
        ),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    ).read(source)

    assert result.observations == ()
    assert len(result.issues) == 1
    assert result.issues[0].code.value == code
    assert result.source_row_count == result.issue_count == 1
    assert result.issues[0].raw_values["Score"] in row.split(",")


def test_custom_hit_aliases_require_explicit_confirmation(tmp_path: Path) -> None:
    source = tmp_path / "aliases.csv"
    source.write_text("ID,Score,Found\nA,3,YES\nB,,NONE\n", encoding="utf-8")
    mapping = ColumnMapping(molecule_id="ID", score="Score", hit_status="Found")

    with pytest.raises(ValidationError, match="confirmation"):
        HitEvidencePolicy(aliases={"YES": HitStatus.HIT, "NONE": HitStatus.NO_HIT})

    result = GenericCSVPharmacophoreAdapter(
        mapping=mapping,
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        evidence_policy=HitEvidencePolicy(
            aliases={"YES": HitStatus.HIT, "NONE": HitStatus.NO_HIT},
            aliases_confirmed=True,
        ),
    ).read(source)
    assert [observation.result_state for observation in result.observations] == [
        ResultState.VALID_SCORE,
        ResultState.NO_HIT,
    ]
    assert isinstance(result.provenance.metadata["hit_aliases"], MappingProxyType)
    assert isinstance(result.observations[0].source_provenance.metadata, MappingProxyType)
    with pytest.raises(TypeError):
        _mutate_mapping(result.provenance.metadata["hit_aliases"], "MAYBE", "unknown")


@pytest.mark.parametrize("suffix", ["csv", "xlsx"])
def test_explicit_unknown_marker_cannot_be_promoted_by_conclusive_state(
    tmp_path: Path,
    suffix: str,
) -> None:
    source = tmp_path / f"unknown-marker.{suffix}"
    rows: list[list[object]] = [
        ["ID", "Score", "Marker", "State"],
        ["A", None, "unknown", "no_hit"],
        ["B", 1, "unknown", "valid_score"],
        ["C", None, "unknown", "missing_failed"],
        ["D", None, None, "no_hit"],
        ["E", 2, None, "valid_score"],
    ]
    if suffix == "csv":
        source.write_text(
            "ID,Score,Marker,State\n"
            "A,,unknown,no_hit\n"
            "B,1,unknown,valid_score\n"
            "C,,unknown,missing_failed\n"
            "D,,,no_hit\n"
            "E,2,,valid_score\n",
            encoding="utf-8",
        )
        adapter: PharmacophoreResultAdapter = GenericCSVPharmacophoreAdapter(
            mapping=ColumnMapping(
                molecule_id="ID",
                score="Score",
                hit_status="Marker",
                result_state="State",
            ),
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
        )
    else:
        _write_xlsx(source, rows)
        adapter = GenericXLSXPharmacophoreAdapter(
            mapping=ColumnMapping(
                molecule_id="ID",
                score="Score",
                hit_status="Marker",
                result_state="State",
            ),
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
        )

    result = adapter.read(source)

    assert [item.parent_molecule_id for item in result.observations] == ["C", "D", "E"]
    assert [item.result_state for item in result.observations] == [
        ResultState.MISSING_FAILED,
        ResultState.NO_HIT,
        ResultState.VALID_SCORE,
    ]
    assert [issue.code.value for issue in result.issues] == [
        "CONFLICTING_RESULT_EVIDENCE",
        "CONFLICTING_RESULT_EVIDENCE",
    ]
    assert [issue.source_row_number for issue in result.issues] == [2, 3]


def test_unknown_marker_alias_whitespace_and_noncanonical_casing_remain_conservative(
    tmp_path: Path,
) -> None:
    source = tmp_path / "unknown-variants.csv"
    source.write_text(
        "ID,Score,Marker,State\n"
        "ALIAS,,INCONCLUSIVE,no_hit\n"
        "SPACES,,  unknown  ,no_hit\n"
        "TITLE,,Unknown,no_hit\n"
        "UPPER,,UNKNOWN,no_hit\n",
        encoding="utf-8",
    )
    result = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(
            molecule_id="ID",
            score="Score",
            hit_status="Marker",
            result_state="State",
        ),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        evidence_policy=HitEvidencePolicy(
            aliases={"INCONCLUSIVE": HitStatus.UNKNOWN},
            aliases_confirmed=True,
        ),
    ).read(source)

    assert result.observations == ()
    assert [issue.code.value for issue in result.issues] == [
        "CONFLICTING_RESULT_EVIDENCE",
        "CONFLICTING_RESULT_EVIDENCE",
        "UNKNOWN_HIT_STATUS",
        "UNKNOWN_HIT_STATUS",
    ]
    assert [issue.source_row_number for issue in result.issues] == [2, 3, 4, 5]


def test_direction_can_be_fixed_or_mapped_but_is_never_inferred_or_transformed(
    tmp_path: Path,
) -> None:
    fixed_source = tmp_path / "fixed.csv"
    fixed_source.write_text("ID,Score,State\nA,-4.5,valid_score\n", encoding="utf-8")
    fixed = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(molecule_id="ID", score="Score", result_state="State"),
        score_direction=ScoreDirection.LOWER_IS_BETTER,
    ).read(fixed_source)
    assert fixed.observations[0].score == -4.5
    assert fixed.observations[0].score_direction is ScoreDirection.LOWER_IS_BETTER
    assert fixed.provenance.score_transform == "none"

    mapped_source = tmp_path / "mapped.csv"
    mapped_source.write_text(
        "ID,RMSD,State,Direction\n"
        "A,0,valid_score,lower_is_better\n"
        "B,1,valid_score,lower_is_better\n",
        encoding="utf-8",
    )
    mapped = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(
            molecule_id="ID",
            score="RMSD",
            result_state="State",
            score_direction="Direction",
        )
    ).read(mapped_source)
    assert [item.score for item in mapped.observations] == [0, 1]
    assert mapped.provenance.score_direction is ScoreDirection.LOWER_IS_BETTER

    with pytest.raises(ValidationError, match="explicit score direction"):
        GenericCSVPharmacophoreAdapter(
            mapping=ColumnMapping(molecule_id="ID", score="RMSD", result_state="State")
        )


def test_unknown_and_mixed_directions_are_row_issues_with_partial_success(tmp_path: Path) -> None:
    source = tmp_path / "directions.csv"
    source.write_text(
        "ID,Score,State,Direction\n"
        "A,1,valid_score,higher_is_better\n"
        "B,2,valid_score,sideways\n"
        "C,3,valid_score,lower_is_better\n",
        encoding="utf-8",
    )
    result = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(
            molecule_id="ID",
            score="Score",
            result_state="State",
            score_direction="Direction",
        )
    ).read(source)

    assert [item.parent_molecule_id for item in result.observations] == ["A"]
    assert [issue.code.value for issue in result.issues] == [
        "UNKNOWN_SCORE_DIRECTION",
        "MIXED_SCORE_DIRECTION",
    ]
    assert [issue.source_row_number for issue in result.issues] == [3, 4]


def test_mapping_validates_missing_and_reused_optional_roles(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="assigned to multiple roles"):
        ColumnMapping(molecule_id="ID", score="Value", conformer_id="Value")

    source = tmp_path / "missing.csv"
    source.write_text("ID,Score,State\nA,1,valid_score\n", encoding="utf-8")
    result_adapter = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(
            molecule_id="ID",
            score="Score",
            result_state="State",
            microspecies_id="Absent",
        ),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    )
    with pytest.raises(ValueError, match="Microspecies_ID='Absent'"):
        result_adapter.read(source)


def test_source_is_unchanged_hash_bound_and_adapter_protocol_runtime_checkable(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.csv"
    source.write_text("ID,Score,State\nA,1.5,valid_score\n", encoding="utf-8")
    before = source.read_bytes()
    adapter = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(molecule_id="ID", score="Score", result_state="State"),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
        header_row=1,
    )

    assert isinstance(adapter, PharmacophoreResultAdapter)
    result = adapter.read(source)
    assert source.read_bytes() == before
    assert result.provenance.source_sha256 == hashlib.sha256(before).hexdigest()
    assert result.provenance.source_path == str(source.resolve())
    assert result.provenance.header_row == 1
    assert result.provenance.adapter_schema_version
    assert result.provenance.adapter_version
    assert result.provenance.column_mapping == adapter.mapping
    assert result.observations[0].source_provenance.source_sha256 == result.provenance.source_sha256


def test_generic_adapters_reject_the_other_tabular_format(tmp_path: Path) -> None:
    csv_path = tmp_path / "result.csv"
    csv_path.write_text("ID,Score,State\nA,1,valid_score\n", encoding="utf-8")
    xlsx_path = tmp_path / "result.xlsx"
    _write_xlsx(xlsx_path, [["ID", "Score", "State"], ["A", 1, "valid_score"]])
    mapping = ColumnMapping(molecule_id="ID", score="Score", result_state="State")

    csv_adapter = GenericCSVPharmacophoreAdapter(
        mapping=mapping,
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    )
    xlsx_adapter = GenericXLSXPharmacophoreAdapter(
        mapping=mapping,
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    )

    with pytest.raises(ValueError, match="CSV adapter"):
        csv_adapter.read(xlsx_path)
    with pytest.raises(ValueError, match="XLSX adapter"):
        xlsx_adapter.read(csv_path)


def test_models_are_deeply_immutable_json_safe_and_reject_mutated_contradictions(
    tmp_path: Path,
) -> None:
    source = tmp_path / "roundtrip.csv"
    source.write_text("ID,Score,State\nA,0,valid_score\n", encoding="utf-8")
    result = GenericCSVPharmacophoreAdapter(
        mapping=ColumnMapping(molecule_id="ID", score="Score", result_state="State"),
        score_direction=ScoreDirection.HIGHER_IS_BETTER,
    ).read(source)

    assert (
        result.observations[0].source_provenance.column_mapping == result.provenance.column_mapping
    )
    assert isinstance(result.issues, tuple)
    assert isinstance(result.provenance.metadata, MappingProxyType)
    with pytest.raises(TypeError):
        _mutate_mapping(result.provenance.metadata, "unsafe", True)
    restored = PharmacophoreImportResult.model_validate_json(result.model_dump_json())
    assert restored == result

    payload = result.model_dump(mode="json")
    payload["observation_count"] = 99
    with pytest.raises(ValidationError, match="observation_count"):
        PharmacophoreImportResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["observations"][0]["result_state"] = "no_hit"
    with pytest.raises(ValidationError, match="no_hit"):
        PharmacophoreImportResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["observations"][0]["source_provenance"]["source_sha256"] = "0" * 64
    with pytest.raises(ValidationError, match="source provenance"):
        PharmacophoreImportResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["provenance"]["score_direction"] = "lower_is_better"
    with pytest.raises(ValidationError, match="score direction"):
        PharmacophoreImportResult.model_validate(payload)
