from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError
from rdkit import rdBase

import pharmvalidate.datasets as datasets_package
from pharmvalidate.datasets.overlap import (
    OverlapIssueCode,
    OverlapResult,
    OverlapStatus,
    detect_development_overlap,
)
from pharmvalidate.domain.datasets import DatasetClass, DatasetRow


def _row(molecule_id: str | None, structure: str | None, number: int) -> DatasetRow:
    return DatasetRow(
        source_row_number=number,
        molecule_id=molecule_id,
        experimental_class=DatasetClass.ACTIVE,
        structure=structure,
    )


def test_id_only_structure_only_both_and_no_overlap_are_reported_separately() -> None:
    id_only = detect_development_overlap(
        (_row(" Shared ", "CCO", 2),),
        (_row("Shared", "CCN", 10),),
    )
    assert id_only.exact_id_intersections == ("Shared",)
    assert id_only.id_evidence[0].molecule_id == "Shared"
    assert id_only.structure_intersections == ()
    assert id_only.status is OverlapStatus.OVERLAPPING

    case_variant = detect_development_overlap(
        (_row("ABC", "CCO", 2),),
        (_row("abc", "c1ccccc1", 10),),
    )
    assert case_variant.exact_id_intersections == ()
    assert case_variant.status is OverlapStatus.INDEPENDENT

    structure_only = detect_development_overlap(
        (_row("dev", "CCO", 2),),
        (_row("val", "OCC", 10),),
    )
    assert structure_only.exact_id_intersections == ()
    assert structure_only.structure_intersections == ("CCO",)
    assert structure_only.structure_evidence[0].development_records[0].molecule_id == "dev"

    both = detect_development_overlap(
        (_row("same", "CCO", 2),),
        (_row("same", "OCC", 10),),
    )
    assert both.exact_id_intersections == ("same",)
    assert both.structure_intersections == ("CCO",)
    assert any(issue.code is OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET for issue in both.issues)
    assert not both.independent

    disjoint = detect_development_overlap(
        (_row("dev", "CCO", 2),),
        (_row("val", "c1ccccc1", 10),),
    )
    assert disjoint.status is OverlapStatus.INDEPENDENT
    assert disjoint.independent


def test_canonical_isomeric_structure_preserves_stereochemical_distinctions() -> None:
    result = detect_development_overlap(
        (_row("r", "F[C@H](Cl)Br", 2),),
        (_row("s", "F[C@@H](Cl)Br", 10),),
    )
    assert result.status is OverlapStatus.INDEPENDENT
    assert result.structure_intersections == ()
    assert result.provenance.canonicalization == (
        "RDKit canonical isomeric SMILES; stereochemistry is preserved"
    )


@pytest.mark.parametrize(
    ("specified", "unspecified", "expected_stereo_type"),
    [
        ("C[C@H](F)Cl", "CC(F)Cl", "atom_tetrahedral"),
        ("F/C=C/F", "FC=CF", "bond_double"),
    ],
)
def test_unspecified_potential_atom_or_bond_stereo_is_conservatively_indeterminate(
    specified: str,
    unspecified: str,
    expected_stereo_type: str,
) -> None:
    result = detect_development_overlap(
        (_row("specified", specified, 2),),
        (_row("unspecified", unspecified, 10),),
    )
    assert result.status is OverlapStatus.INDETERMINATE
    assert not result.independent
    stereo_issue = next(
        issue
        for issue in result.issues
        if issue.code is OverlapIssueCode.UNSPECIFIED_STEREOCHEMISTRY
    )
    assert stereo_issue.stereo_types == (expected_stereo_type,)
    assert result.validation_records[0].unspecified_stereo_types == (expected_stereo_type,)


def test_overlap_wins_status_while_unspecified_stereo_remains_incomplete() -> None:
    result = detect_development_overlap(
        (_row("same", "CC(F)Cl", 2),),
        (_row("same", "CC(F)Cl", 10),),
    )
    assert result.status is OverlapStatus.OVERLAPPING
    assert {issue.code for issue in result.issues} >= {
        OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET,
        OverlapIssueCode.UNSPECIFIED_STEREOCHEMISTRY,
        OverlapIssueCode.INCOMPLETE_DETERMINATION,
    }


def test_invalid_empty_multifragment_or_missing_identifiers_make_no_overlap_indeterminate() -> None:
    result = detect_development_overlap(
        (
            _row(None, "CCO", 2),
            _row("invalid", "not smiles", 3),
            _row("empty", None, 4),
            _row("multi", "CC.O", 5),
        ),
        (_row("validation", "CCN", 10),),
    )
    assert result.status is OverlapStatus.INDETERMINATE
    assert not result.independent
    assert {issue.code for issue in result.issues} >= {
        OverlapIssueCode.MISSING_ID,
        OverlapIssueCode.INVALID_STRUCTURE,
        OverlapIssueCode.NON_SINGLE_STRUCTURE,
        OverlapIssueCode.INCOMPLETE_DETERMINATION,
    }


def test_duplicate_ids_and_structures_are_deterministic_and_keep_evidence() -> None:
    development = (
        _row("dup", "CCO", 3),
        _row("dup", "CCN", 2),
        _row("other", "CCO", 4),
    )
    validation = (_row("v", "OCC", 10),)
    forward = detect_development_overlap(development, validation)
    reverse = detect_development_overlap(tuple(reversed(development)), validation)
    assert reverse == forward
    assert any(issue.code is OverlapIssueCode.DUPLICATE_ID for issue in forward.issues)
    assert any(issue.code is OverlapIssueCode.DUPLICATE_STRUCTURE for issue in forward.issues)
    evidence = forward.structure_evidence[0]
    assert tuple(record.source_row_number for record in evidence.development_records) == (3, 4)
    assert evidence.validation_records[0].source_row_number == 10


def test_overlap_result_round_trip_provenance_and_payload_validation() -> None:
    result = detect_development_overlap(
        (_row("dev", "CCO", 2),),
        (_row("val", "CCN", 10),),
    )
    assert OverlapResult.model_validate_json(result.model_dump_json()) == result
    assert result.provenance.rdkit_version == rdBase.rdkitVersion
    assert result.provenance.identifier_comparison == (
        "case-sensitive equality of DatasetRow molecule_id values after boundary trimming"
    )
    assert result.provenance.stereochemistry_completeness == (
        "Chem.FindPotentialStereo; unspecified atom tetrahedral or double-bond stereo "
        "makes determination incomplete"
    )

    payload = result.model_dump(mode="json")
    mutations = []
    wrong_status = deepcopy(payload)
    wrong_status["status"] = "overlapping"
    mutations.append(wrong_status)
    wrong_independence = deepcopy(payload)
    wrong_independence["independent"] = False
    mutations.append(wrong_independence)
    bad_version = deepcopy(payload)
    bad_version["provenance"]["algorithm_version"] = "2"
    mutations.append(bad_version)
    for mutation in mutations:
        with pytest.raises(ValidationError):
            OverlapResult.model_validate(mutation)

    unspecified = detect_development_overlap(
        (_row("specified", "C[C@H](F)Cl", 2),),
        (_row("unspecified", "CC(F)Cl", 10),),
    ).model_dump(mode="json")
    unspecified["issues"] = [
        issue
        for issue in unspecified["issues"]
        if issue["code"] not in {"UNSPECIFIED_STEREOCHEMISTRY", "INCOMPLETE_DETERMINATION"}
    ]
    unspecified["status"] = "independent"
    unspecified["independent"] = True
    with pytest.raises(ValidationError):
        OverlapResult.model_validate(unspecified)


def test_persisted_record_resolution_and_exact_issue_signatures_reject_hostile_mutations() -> None:
    result = detect_development_overlap(
        (
            _row(None, "CCO", 2),
            _row("invalid", "not smiles", 3),
            _row("missing", None, 4),
            _row("multi", "CC.O", 5),
            _row("stereo", "CC(F)Cl", 6),
        ),
        (_row("validation", "CCN", 10),),
    )
    assert tuple(record.structure_resolution.value for record in result.development_records) == (
        "valid",
        "invalid_structure",
        "invalid_structure",
        "non_single_structure",
        "valid",
    )
    payload = result.model_dump(mode="json")

    def mutated_issue(code: str, row: int) -> tuple[dict[str, Any], int]:
        mutation = deepcopy(payload)
        index = next(
            position
            for position, issue in enumerate(mutation["issues"])
            if issue["code"] == code and issue["source_row_numbers"] == [row]
        )
        return mutation, index

    missing_one, index = mutated_issue("INVALID_STRUCTURE", 3)
    missing_one["issues"].pop(index)
    wrong_row, index = mutated_issue("INVALID_STRUCTURE", 3)
    wrong_row["issues"][index]["source_row_numbers"] = [999]
    wrong_code, index = mutated_issue("INVALID_STRUCTURE", 3)
    wrong_code["issues"][index]["code"] = "NON_SINGLE_STRUCTURE"
    wrong_id, index = mutated_issue("INVALID_STRUCTURE", 3)
    wrong_id["issues"][index]["molecule_ids"] = ["misattributed"]
    wrong_stereo, index = mutated_issue("UNSPECIFIED_STEREOCHEMISTRY", 6)
    wrong_stereo["issues"][index]["stereo_types"] = ["bond_double"]
    wrong_aggregate = deepcopy(payload)
    aggregate = next(
        issue for issue in wrong_aggregate["issues"] if issue["code"] == "INCOMPLETE_DETERMINATION"
    )
    aggregate["source_row_numbers"] = [2]
    extra = deepcopy(payload)
    extra["issues"].append(deepcopy(extra["issues"][0]))
    invalid_resolution = deepcopy(payload)
    invalid_resolution["development_records"][1]["structure_resolution"] = "valid"
    for mutation in (
        missing_one,
        wrong_row,
        wrong_code,
        wrong_id,
        wrong_stereo,
        wrong_aggregate,
        extra,
        invalid_resolution,
    ):
        with pytest.raises(ValidationError):
            OverlapResult.model_validate(mutation)


def test_duplicate_and_aggregate_warning_evidence_is_bound_to_persisted_records() -> None:
    result = detect_development_overlap(
        (
            _row("dup", "CCO", 2),
            _row("dup", "CCO", 3),
        ),
        (_row("dup", "OCC", 10),),
    )
    payload = result.model_dump(mode="json")

    duplicate_id = deepcopy(payload)
    issue = next(item for item in duplicate_id["issues"] if item["code"] == "DUPLICATE_ID")
    issue["source_row_numbers"] = [2]
    duplicate_structure = deepcopy(payload)
    issue = next(
        item for item in duplicate_structure["issues"] if item["code"] == "DUPLICATE_STRUCTURE"
    )
    issue["molecule_ids"] = ["wrong"]
    overlap = deepcopy(payload)
    issue = next(
        item for item in overlap["issues"] if item["code"] == "OVERLAPPING_DEVELOPMENT_SET"
    )
    issue["source_row_numbers"] = [999]
    for mutation in (duplicate_id, duplicate_structure, overlap):
        with pytest.raises(ValidationError):
            OverlapResult.model_validate(mutation)


def test_older_rdkit_overlap_artifact_round_trips_without_recalculation(monkeypatch) -> None:
    result = detect_development_overlap(
        (_row("dev", "C[C@H](F)Cl", 2),),
        (_row("val", "C[C@@H](F)Cl", 10),),
    )
    payload = result.model_dump(mode="json")
    payload["provenance"]["rdkit_version"] = "2020.09.1"

    def fail_if_recalculated(*_args, **_kwargs):
        raise AssertionError("Persisted overlap validation must not invoke RDKit stereo analysis.")

    monkeypatch.setattr(
        "pharmvalidate.datasets.overlap.Chem.FindPotentialStereo", fail_if_recalculated
    )
    restored = OverlapResult.model_validate(payload)
    assert restored.provenance.rdkit_version == "2020.09.1"


def test_persisted_overlap_evidence_must_equal_complete_deterministic_groups() -> None:
    result = detect_development_overlap(
        (
            _row("same", "CCO", 2),
            _row("same", "CCO", 3),
            _row("second", "CCN", 4),
        ),
        (
            _row("same", "OCC", 10),
            _row("other", "NCC", 11),
        ),
    )
    payload = result.model_dump(mode="json")

    truncated = deepcopy(payload)
    truncated["id_evidence"][0]["development_records"] = truncated["id_evidence"][0][
        "development_records"
    ][:1]
    duplicated = deepcopy(payload)
    duplicated["id_evidence"][0]["development_records"].append(
        deepcopy(duplicated["id_evidence"][0]["development_records"][0])
    )
    reordered = deepcopy(payload)
    reordered["id_evidence"][0]["development_records"].reverse()
    extra = deepcopy(payload)
    extra["structure_evidence"][0]["development_records"].append(
        deepcopy(extra["development_records"][2])
    )
    cross_group = deepcopy(payload)
    cross_group["structure_evidence"][0]["validation_records"] = deepcopy(
        cross_group["structure_evidence"][1]["validation_records"]
    )
    for mutation in (truncated, duplicated, reordered, extra, cross_group):
        with pytest.raises(ValidationError):
            OverlapResult.model_validate(mutation)


def test_source_row_number_is_unique_per_dataset_but_may_match_across_datasets() -> None:
    with pytest.raises(ValueError, match="development source_row_number values must be unique"):
        detect_development_overlap(
            (_row("a", "CCO", 2), _row("b", "CCN", 2)),
            (_row("v", "c1ccccc1", 10),),
        )
    with pytest.raises(ValueError, match="validation source_row_number values must be unique"):
        detect_development_overlap(
            (_row("a", "CCO", 2),),
            (_row("v1", "CCN", 10), _row("v2", "CCC", 10)),
        )

    allowed = detect_development_overlap(
        (_row("dev", "CCO", 2),),
        (_row("val", "c1ccccc1", 2),),
    )
    assert allowed.status is OverlapStatus.INDEPENDENT


@pytest.mark.parametrize(
    ("record_field", "message"),
    (
        ("development_records", "development_records source rows must be unique"),
        ("validation_records", "validation_records source rows must be unique"),
    ),
)
def test_persisted_record_source_rows_are_unique_within_each_dataset(
    record_field: str,
    message: str,
) -> None:
    result = detect_development_overlap(
        (_row("a", "CCO", 2), _row("b", "CCN", 3)),
        (_row("v", "c1ccccc1", 2), _row("w", "C1CCCCC1", 3)),
    )
    payload = result.model_dump(mode="json")
    payload[record_field][1]["source_row_number"] = payload[record_field][0]["source_row_number"]
    with pytest.raises(ValidationError, match=message):
        OverlapResult.model_validate(payload)

    assert OverlapResult.model_validate(result.model_dump(mode="json")) == result


def test_structure_resolution_is_reexported_from_datasets_package() -> None:
    assert datasets_package.StructureResolution is type(
        detect_development_overlap(
            (_row("dev", "CCO", 2),),
            (_row("val", "CCN", 10),),
        )
        .development_records[0]
        .structure_resolution
    )
    assert "StructureResolution" in datasets_package.__all__
