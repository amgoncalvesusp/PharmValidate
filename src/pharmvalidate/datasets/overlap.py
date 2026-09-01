from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from enum import Enum
from typing import Literal

from pydantic import Field, field_validator, model_validator
from rdkit import Chem, rdBase

from pharmvalidate.domain.datasets import DatasetAuditResult, DatasetMappingResult, DatasetRow
from pharmvalidate.domain.ids import FrozenDomainModel


class OverlapStatus(str, Enum):
    INDEPENDENT = "independent"
    OVERLAPPING = "overlapping"
    INDETERMINATE = "indeterminate"


class OverlapIssueSeverity(str, Enum):
    WARNING = "warning"
    ERROR = "error"


class OverlapIssueCode(str, Enum):
    OVERLAPPING_DEVELOPMENT_SET = "OVERLAPPING_DEVELOPMENT_SET"
    MISSING_ID = "MISSING_ID"
    DUPLICATE_ID = "DUPLICATE_ID"
    INVALID_STRUCTURE = "INVALID_STRUCTURE"
    NON_SINGLE_STRUCTURE = "NON_SINGLE_STRUCTURE"
    DUPLICATE_STRUCTURE = "DUPLICATE_STRUCTURE"
    INCOMPLETE_DETERMINATION = "INCOMPLETE_DETERMINATION"


class OverlapRecordEvidence(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    molecule_id: str | None
    normalized_id: str | None
    canonical_structure: str | None

    @field_validator("source_row_number", mode="before")
    @classmethod
    def _strict_row_number(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("source_row_number must be a true integer.")
        return value


class IdOverlapEvidence(FrozenDomainModel):
    normalized_id: str
    development_records: tuple[OverlapRecordEvidence, ...]
    validation_records: tuple[OverlapRecordEvidence, ...]


class StructureOverlapEvidence(FrozenDomainModel):
    canonical_structure: str
    development_records: tuple[OverlapRecordEvidence, ...]
    validation_records: tuple[OverlapRecordEvidence, ...]


class OverlapIssue(FrozenDomainModel):
    code: OverlapIssueCode
    severity: OverlapIssueSeverity
    message: str
    dataset: Literal["development", "validation", "both"]
    source_row_numbers: tuple[int, ...] = ()
    molecule_ids: tuple[str, ...] = ()

    @field_validator("message")
    @classmethod
    def _nonblank_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Overlap issue messages must not be blank.")
        return value.strip()

    @field_validator("source_row_numbers")
    @classmethod
    def _valid_row_numbers(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if any(type(item) is not int or item <= 0 for item in value):
            raise ValueError("Overlap issue row numbers must be positive true integers.")
        if tuple(sorted(set(value))) != value:
            raise ValueError("Overlap issue row numbers must be sorted and unique.")
        return value


class OverlapProvenance(FrozenDomainModel):
    algorithm: Literal["PharmValidate development-validation overlap audit"] = (
        "PharmValidate development-validation overlap audit"
    )
    algorithm_version: Literal["1"] = "1"
    rdkit_version: str
    identifier_normalization: Literal["Unicode NFKC, strip, casefold"] = (
        "Unicode NFKC, strip, casefold"
    )
    canonicalization: Literal["RDKit canonical isomeric SMILES; stereochemistry is preserved"] = (
        "RDKit canonical isomeric SMILES; stereochemistry is preserved"
    )
    fragment_policy: Literal["exactly one molecular fragment required"] = (
        "exactly one molecular fragment required"
    )

    @field_validator("rdkit_version")
    @classmethod
    def _nonblank_version(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("rdkit_version must not be blank.")
        return value.strip()


class OverlapResult(FrozenDomainModel):
    status: OverlapStatus
    independent: bool
    normalized_id_intersections: tuple[str, ...]
    structure_intersections: tuple[str, ...]
    id_evidence: tuple[IdOverlapEvidence, ...]
    structure_evidence: tuple[StructureOverlapEvidence, ...]
    issues: tuple[OverlapIssue, ...]
    development_input_count: int = Field(ge=0)
    validation_input_count: int = Field(ge=0)
    provenance: OverlapProvenance

    @field_validator("independent", mode="before")
    @classmethod
    def _strict_boolean(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("independent must be a true boolean.")
        return value

    @field_validator("development_input_count", "validation_input_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Input counts must be true integers.")
        return value

    @model_validator(mode="after")
    def _consistent_status(self) -> OverlapResult:
        has_overlap = bool(self.normalized_id_intersections or self.structure_intersections)
        has_incomplete = any(
            issue.code is OverlapIssueCode.INCOMPLETE_DETERMINATION for issue in self.issues
        )
        expected = (
            OverlapStatus.OVERLAPPING
            if has_overlap
            else OverlapStatus.INDETERMINATE
            if has_incomplete
            else OverlapStatus.INDEPENDENT
        )
        if self.status is not expected:
            raise ValueError("status must reflect overlap and completeness evidence.")
        if self.independent != (self.status is OverlapStatus.INDEPENDENT):
            raise ValueError("independent is true only for a complete disjoint determination.")
        if self.normalized_id_intersections != tuple(
            evidence.normalized_id for evidence in self.id_evidence
        ):
            raise ValueError("ID intersections and evidence must agree.")
        if self.structure_intersections != tuple(
            evidence.canonical_structure for evidence in self.structure_evidence
        ):
            raise ValueError("Structure intersections and evidence must agree.")
        overlap_warnings = sum(
            issue.code is OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET for issue in self.issues
        )
        if overlap_warnings != int(has_overlap):
            raise ValueError("Exactly one overlap warning is required when overlap exists.")
        return self


def detect_development_overlap(
    development: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
    validation: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
) -> OverlapResult:
    """Compare normalized identifiers and canonical isomeric structures separately."""

    development_rows = _rows(development)
    validation_rows = _rows(validation)
    development_evidence, development_issues, development_incomplete = _prepare(
        development_rows, "development"
    )
    validation_evidence, validation_issues, validation_incomplete = _prepare(
        validation_rows, "validation"
    )

    development_ids = _group_by_id(development_evidence)
    validation_ids = _group_by_id(validation_evidence)
    id_intersections = tuple(sorted(set(development_ids) & set(validation_ids)))
    id_evidence = tuple(
        IdOverlapEvidence(
            normalized_id=normalized_id,
            development_records=development_ids[normalized_id],
            validation_records=validation_ids[normalized_id],
        )
        for normalized_id in id_intersections
    )

    development_structures = _group_by_structure(development_evidence)
    validation_structures = _group_by_structure(validation_evidence)
    structure_intersections = tuple(
        sorted(set(development_structures) & set(validation_structures))
    )
    structure_evidence = tuple(
        StructureOverlapEvidence(
            canonical_structure=canonical,
            development_records=development_structures[canonical],
            validation_records=validation_structures[canonical],
        )
        for canonical in structure_intersections
    )

    issues = [*development_issues, *validation_issues]
    has_overlap = bool(id_intersections or structure_intersections)
    if has_overlap:
        issues.append(
            OverlapIssue(
                code=OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET,
                severity=OverlapIssueSeverity.WARNING,
                message=(
                    "Development and validation sets overlap by normalized identifier, "
                    "canonical isomeric structure, or both; they are not independent."
                ),
                dataset="both",
                molecule_ids=tuple(
                    sorted(
                        {
                            record.molecule_id
                            for evidence in (*id_evidence, *structure_evidence)
                            for record in (
                                *evidence.development_records,
                                *evidence.validation_records,
                            )
                            if record.molecule_id is not None
                        }
                    )
                ),
            )
        )
    incomplete = development_incomplete or validation_incomplete
    if incomplete:
        issues.append(
            OverlapIssue(
                code=OverlapIssueCode.INCOMPLETE_DETERMINATION,
                severity=OverlapIssueSeverity.ERROR,
                message=(
                    "At least one unresolved ID or structure prevents a complete independence "
                    "determination."
                ),
                dataset="both",
            )
        )
    status = (
        OverlapStatus.OVERLAPPING
        if has_overlap
        else OverlapStatus.INDETERMINATE
        if incomplete
        else OverlapStatus.INDEPENDENT
    )
    return OverlapResult(
        status=status,
        independent=status is OverlapStatus.INDEPENDENT,
        normalized_id_intersections=id_intersections,
        structure_intersections=structure_intersections,
        id_evidence=id_evidence,
        structure_evidence=structure_evidence,
        issues=tuple(sorted(issues, key=_issue_key)),
        development_input_count=len(development_rows),
        validation_input_count=len(validation_rows),
        provenance=OverlapProvenance(rdkit_version=rdBase.rdkitVersion),
    )


def _rows(
    dataset: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
) -> tuple[DatasetRow, ...]:
    rows = (
        dataset.rows
        if isinstance(dataset, DatasetAuditResult | DatasetMappingResult)
        else tuple(dataset)
    )
    return tuple(
        sorted(
            rows,
            key=lambda row: (row.molecule_id or "", row.structure or "", row.source_row_number),
        )
    )


def _prepare(
    rows: tuple[DatasetRow, ...], dataset: Literal["development", "validation"]
) -> tuple[tuple[OverlapRecordEvidence, ...], list[OverlapIssue], bool]:
    issues: list[OverlapIssue] = []
    evidence: list[OverlapRecordEvidence] = []
    id_counts = Counter(
        _normalize_id(row.molecule_id) for row in rows if _normalize_id(row.molecule_id) is not None
    )
    incomplete = False
    for row in rows:
        normalized_id = _normalize_id(row.molecule_id)
        if normalized_id is None:
            incomplete = True
            issues.append(
                _issue(row, dataset, OverlapIssueCode.MISSING_ID, "A nonblank ID is required.")
            )
        if row.structure is None:
            incomplete = True
            canonical = None
            issues.append(
                _issue(
                    row,
                    dataset,
                    OverlapIssueCode.INVALID_STRUCTURE,
                    "A structure is required for structure-overlap determination.",
                )
            )
        else:
            with rdBase.BlockLogs():
                molecule = Chem.MolFromSmiles(row.structure)
            if molecule is None or molecule.GetNumAtoms() == 0:
                incomplete = True
                canonical = None
                issues.append(
                    _issue(
                        row,
                        dataset,
                        OverlapIssueCode.INVALID_STRUCTURE,
                        "The structure is invalid or empty.",
                    )
                )
            elif len(Chem.GetMolFrags(molecule)) != 1:
                incomplete = True
                canonical = None
                issues.append(
                    _issue(
                        row,
                        dataset,
                        OverlapIssueCode.NON_SINGLE_STRUCTURE,
                        "Overlap canonicalization requires exactly one molecular fragment.",
                    )
                )
            else:
                canonical = Chem.MolToSmiles(
                    Chem.Mol(molecule), canonical=True, isomericSmiles=True
                )
        evidence.append(
            OverlapRecordEvidence(
                source_row_number=row.source_row_number,
                molecule_id=row.molecule_id,
                normalized_id=normalized_id,
                canonical_structure=canonical,
            )
        )

    for normalized_id, count in sorted(id_counts.items()):
        if count > 1:
            members = tuple(item for item in evidence if item.normalized_id == normalized_id)
            issues.append(
                OverlapIssue(
                    code=OverlapIssueCode.DUPLICATE_ID,
                    severity=OverlapIssueSeverity.WARNING,
                    message="A normalized identifier occurs more than once within a set.",
                    dataset=dataset,
                    source_row_numbers=tuple(sorted({item.source_row_number for item in members})),
                    molecule_ids=tuple(
                        sorted(item.molecule_id for item in members if item.molecule_id)
                    ),
                )
            )
    structure_counts = Counter(
        item.canonical_structure for item in evidence if item.canonical_structure is not None
    )
    for canonical, count in sorted(structure_counts.items()):
        if count > 1:
            members = tuple(item for item in evidence if item.canonical_structure == canonical)
            issues.append(
                OverlapIssue(
                    code=OverlapIssueCode.DUPLICATE_STRUCTURE,
                    severity=OverlapIssueSeverity.WARNING,
                    message="A canonical isomeric structure occurs more than once within a set.",
                    dataset=dataset,
                    source_row_numbers=tuple(sorted({item.source_row_number for item in members})),
                    molecule_ids=tuple(
                        sorted(item.molecule_id for item in members if item.molecule_id)
                    ),
                )
            )
    return (
        tuple(
            sorted(
                evidence,
                key=lambda item: (
                    item.source_row_number,
                    item.molecule_id or "",
                    item.canonical_structure or "",
                ),
            )
        ),
        issues,
        incomplete,
    )


def _normalize_id(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = unicodedata.normalize("NFKC", value).strip().casefold()
    return normalized or None


def _group_by_id(
    evidence: tuple[OverlapRecordEvidence, ...],
) -> dict[str, tuple[OverlapRecordEvidence, ...]]:
    grouped: dict[str, list[OverlapRecordEvidence]] = defaultdict(list)
    for record in evidence:
        if record.normalized_id is not None:
            grouped[record.normalized_id].append(record)
    return {
        key: tuple(sorted(value, key=lambda item: (item.source_row_number, item.molecule_id or "")))
        for key, value in grouped.items()
    }


def _group_by_structure(
    evidence: tuple[OverlapRecordEvidence, ...],
) -> dict[str, tuple[OverlapRecordEvidence, ...]]:
    grouped: dict[str, list[OverlapRecordEvidence]] = defaultdict(list)
    for record in evidence:
        if record.canonical_structure is not None:
            grouped[record.canonical_structure].append(record)
    return {
        key: tuple(sorted(value, key=lambda item: (item.source_row_number, item.molecule_id or "")))
        for key, value in grouped.items()
    }


def _issue(
    row: DatasetRow,
    dataset: Literal["development", "validation"],
    code: OverlapIssueCode,
    message: str,
) -> OverlapIssue:
    return OverlapIssue(
        code=code,
        severity=OverlapIssueSeverity.ERROR,
        message=message,
        dataset=dataset,
        source_row_numbers=(row.source_row_number,),
        molecule_ids=(row.molecule_id,) if row.molecule_id is not None else (),
    )


def _issue_key(issue: OverlapIssue) -> tuple[str, str, tuple[int, ...]]:
    return (issue.code.value, issue.dataset, issue.source_row_numbers)


__all__ = [
    "IdOverlapEvidence",
    "OverlapIssue",
    "OverlapIssueCode",
    "OverlapIssueSeverity",
    "OverlapProvenance",
    "OverlapRecordEvidence",
    "OverlapResult",
    "OverlapStatus",
    "StructureOverlapEvidence",
    "detect_development_overlap",
]
