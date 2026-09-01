from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError
from rdkit import rdBase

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
