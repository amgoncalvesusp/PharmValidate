from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .overlap import (
        OverlapIssue,
        OverlapIssueCode,
        OverlapRecordEvidence,
        OverlapResult,
        StereoTypeName,
    )

IssueSignature = tuple[
    str,
    str,
    str,
    tuple[int, ...],
    tuple[str, ...],
    tuple["StereoTypeName", ...],
]


def validate_overlap_evidence(result: OverlapResult) -> None:
    from .overlap import (
        IdOverlapEvidence,
        StructureOverlapEvidence,
        _group_by_id,
        _group_by_structure,
    )

    development_ids = _group_by_id(result.development_records)
    validation_ids = _group_by_id(result.validation_records)
    expected_ids = tuple(
        IdOverlapEvidence(
            molecule_id=molecule_id,
            development_records=development_ids[molecule_id],
            validation_records=validation_ids[molecule_id],
        )
        for molecule_id in sorted(set(development_ids) & set(validation_ids))
    )
    if result.id_evidence != expected_ids:
        raise ValueError("ID overlap evidence must equal the complete deterministic groups.")

    development_structures = _group_by_structure(result.development_records)
    validation_structures = _group_by_structure(result.validation_records)
    expected_structures = tuple(
        StructureOverlapEvidence(
            canonical_structure=canonical_structure,
            development_records=development_structures[canonical_structure],
            validation_records=validation_structures[canonical_structure],
        )
        for canonical_structure in sorted(set(development_structures) & set(validation_structures))
    )
    if result.structure_evidence != expected_structures:
        raise ValueError("Structure overlap evidence must equal the complete deterministic groups.")


def validate_issue_evidence(result: OverlapResult) -> None:
    if Counter(_issue_signature(issue) for issue in result.issues) != Counter(
        _expected_issue_signatures(result)
    ):
        raise ValueError("Issues must exactly match persisted per-record and group evidence.")


def _issue_signature(issue: OverlapIssue) -> IssueSignature:
    return (
        issue.code.value,
        issue.severity.value,
        issue.dataset,
        issue.source_row_numbers,
        issue.molecule_ids,
        issue.stereo_types,
    )


def _signature(
    code: OverlapIssueCode,
    dataset: Literal["development", "validation", "both"],
    source_row_numbers: tuple[int, ...],
    molecule_ids: tuple[str, ...],
    stereo_types: tuple[StereoTypeName, ...] = (),
) -> IssueSignature:
    from .overlap import OverlapIssueCode, OverlapIssueSeverity

    warning_codes = {
        OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET,
        OverlapIssueCode.DUPLICATE_ID,
        OverlapIssueCode.DUPLICATE_STRUCTURE,
    }
    severity = OverlapIssueSeverity.WARNING if code in warning_codes else OverlapIssueSeverity.ERROR
    return (
        code.value,
        severity.value,
        dataset,
        source_row_numbers,
        molecule_ids,
        stereo_types,
    )


def _expected_issue_signatures(result: OverlapResult) -> tuple[IssueSignature, ...]:
    from .overlap import OverlapIssueCode, StructureResolution

    expected: list[IssueSignature] = []
    dataset_records: tuple[
        tuple[
            Literal["development", "validation"],
            tuple[OverlapRecordEvidence, ...],
        ],
        ...,
    ] = (
        ("development", result.development_records),
        ("validation", result.validation_records),
    )
    for dataset, records in dataset_records:
        for record in records:
            row_numbers = (record.source_row_number,)
            molecule_ids = (record.molecule_id,) if record.molecule_id is not None else ()
            if record.molecule_id is None:
                expected.append(_signature(OverlapIssueCode.MISSING_ID, dataset, row_numbers, ()))
            if record.structure_resolution is StructureResolution.INVALID_STRUCTURE:
                expected.append(
                    _signature(
                        OverlapIssueCode.INVALID_STRUCTURE,
                        dataset,
                        row_numbers,
                        molecule_ids,
                    )
                )
            elif record.structure_resolution is StructureResolution.NON_SINGLE_STRUCTURE:
                expected.append(
                    _signature(
                        OverlapIssueCode.NON_SINGLE_STRUCTURE,
                        dataset,
                        row_numbers,
                        molecule_ids,
                    )
                )
            if record.unspecified_stereo_types:
                expected.append(
                    _signature(
                        OverlapIssueCode.UNSPECIFIED_STEREOCHEMISTRY,
                        dataset,
                        row_numbers,
                        molecule_ids,
                        record.unspecified_stereo_types,
                    )
                )
        expected.extend(_expected_duplicate_signatures(dataset, records))

    all_records = (*result.development_records, *result.validation_records)
    unresolved = tuple(
        record
        for record in all_records
        if record.molecule_id is None
        or record.structure_resolution is not StructureResolution.VALID
        or bool(record.unspecified_stereo_types)
    )
    if unresolved:
        expected.append(
            _signature(
                OverlapIssueCode.INCOMPLETE_DETERMINATION,
                "both",
                tuple(sorted({record.source_row_number for record in unresolved})),
                tuple(
                    sorted(
                        {
                            record.molecule_id
                            for record in unresolved
                            if record.molecule_id is not None
                        }
                    )
                ),
            )
        )
    overlapping = tuple(
        record
        for record in all_records
        if record.molecule_id in result.exact_id_intersections
        or record.canonical_structure in result.structure_intersections
    )
    if overlapping:
        expected.append(
            _signature(
                OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET,
                "both",
                tuple(sorted({record.source_row_number for record in overlapping})),
                tuple(
                    sorted(
                        {
                            record.molecule_id
                            for record in overlapping
                            if record.molecule_id is not None
                        }
                    )
                ),
            )
        )
    return tuple(expected)


def _expected_duplicate_signatures(
    dataset: Literal["development", "validation"],
    records: tuple[OverlapRecordEvidence, ...],
) -> tuple[IssueSignature, ...]:
    from .overlap import OverlapIssueCode, _group_by_id, _group_by_structure

    expected: list[IssueSignature] = []
    for molecule_id, members in sorted(_group_by_id(records).items()):
        if len(members) > 1:
            expected.append(
                _signature(
                    OverlapIssueCode.DUPLICATE_ID,
                    dataset,
                    tuple(sorted({record.source_row_number for record in members})),
                    (molecule_id,),
                )
            )
    for _, members in sorted(_group_by_structure(records).items()):
        if len(members) > 1:
            expected.append(
                _signature(
                    OverlapIssueCode.DUPLICATE_STRUCTURE,
                    dataset,
                    tuple(sorted({record.source_row_number for record in members})),
                    tuple(
                        sorted(
                            {
                                record.molecule_id
                                for record in members
                                if record.molecule_id is not None
                            }
                        )
                    ),
                )
            )
    return tuple(expected)


__all__ = ["validate_issue_evidence", "validate_overlap_evidence"]
