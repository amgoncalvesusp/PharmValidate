from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from enum import Enum
from typing import Literal

from pydantic import Field, field_validator, model_validator
from rdkit import Chem, rdBase

from pharmvalidate.domain.datasets import DatasetAuditResult, DatasetMappingResult, DatasetRow
from pharmvalidate.domain.ids import FrozenDomainModel

from .overlap_validation import validate_issue_evidence, validate_overlap_evidence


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
    UNSPECIFIED_STEREOCHEMISTRY = "UNSPECIFIED_STEREOCHEMISTRY"
    INCOMPLETE_DETERMINATION = "INCOMPLETE_DETERMINATION"


StereoTypeName = Literal["atom_tetrahedral", "bond_double"]


class StructureResolution(str, Enum):
    VALID = "valid"
    INVALID_STRUCTURE = "invalid_structure"
    NON_SINGLE_STRUCTURE = "non_single_structure"


class OverlapRecordEvidence(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    molecule_id: str | None
    structure_resolution: StructureResolution
    canonical_structure: str | None
    unspecified_stereo_types: tuple[StereoTypeName, ...] = ()

    @field_validator("source_row_number", mode="before")
    @classmethod
    def _strict_row_number(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("source_row_number must be a true integer.")
        return value

    @field_validator("molecule_id", "canonical_structure")
    @classmethod
    def _canonical_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value or value != value.strip():
            raise ValueError("Evidence text must be nonblank and boundary-trimmed.")
        return value

    @field_validator("unspecified_stereo_types")
    @classmethod
    def _unique_stereo_types(cls, value: tuple[StereoTypeName, ...]) -> tuple[StereoTypeName, ...]:
        if tuple(sorted(set(value))) != value:
            raise ValueError("Unspecified stereo types must be sorted and unique.")
        return value

    @model_validator(mode="after")
    def _resolution_consistency(self) -> OverlapRecordEvidence:
        is_valid = self.structure_resolution is StructureResolution.VALID
        if is_valid != (self.canonical_structure is not None):
            raise ValueError("Only valid structure evidence has a canonical structure.")
        if self.unspecified_stereo_types and not is_valid:
            raise ValueError("Only valid structures can carry unspecified stereo evidence.")
        return self


class IdOverlapEvidence(FrozenDomainModel):
    molecule_id: str
    development_records: tuple[OverlapRecordEvidence, ...]
    validation_records: tuple[OverlapRecordEvidence, ...]

    @field_validator("molecule_id")
    @classmethod
    def _canonical_id(cls, value: str) -> str:
        if not value or value != value.strip():
            raise ValueError("Exact overlap IDs must be nonblank and boundary-trimmed.")
        return value

    @model_validator(mode="after")
    def _records_match_identifier(self) -> IdOverlapEvidence:
        if not self.molecule_id:
            raise ValueError("ID overlap evidence requires a nonblank molecule_id.")
        records = (*self.development_records, *self.validation_records)
        if not self.development_records or not self.validation_records:
            raise ValueError("ID overlap evidence requires records from both sets.")
        if any(record.molecule_id != self.molecule_id for record in records):
            raise ValueError("ID overlap evidence records must match molecule_id exactly.")
        return self


class StructureOverlapEvidence(FrozenDomainModel):
    canonical_structure: str
    development_records: tuple[OverlapRecordEvidence, ...]
    validation_records: tuple[OverlapRecordEvidence, ...]

    @field_validator("canonical_structure")
    @classmethod
    def _nonblank_structure(cls, value: str) -> str:
        if not value:
            raise ValueError("Canonical overlap structures must not be blank.")
        return value

    @model_validator(mode="after")
    def _records_match_structure(self) -> StructureOverlapEvidence:
        if not self.canonical_structure:
            raise ValueError("Structure overlap evidence requires a nonblank structure.")
        records = (*self.development_records, *self.validation_records)
        if not self.development_records or not self.validation_records:
            raise ValueError("Structure overlap evidence requires records from both sets.")
        if any(record.canonical_structure != self.canonical_structure for record in records):
            raise ValueError(
                "Structure overlap evidence records must match the canonical structure."
            )
        return self


class OverlapIssue(FrozenDomainModel):
    code: OverlapIssueCode
    severity: OverlapIssueSeverity
    message: str
    dataset: Literal["development", "validation", "both"]
    source_row_numbers: tuple[int, ...] = ()
    molecule_ids: tuple[str, ...] = ()
    stereo_types: tuple[StereoTypeName, ...] = ()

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

    @field_validator("molecule_ids")
    @classmethod
    def _valid_molecule_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item or item != item.strip() for item in value):
            raise ValueError("Issue molecule IDs must be nonblank and boundary-trimmed.")
        if tuple(sorted(set(value))) != value:
            raise ValueError("Issue molecule IDs must be sorted and unique.")
        return value

    @field_validator("stereo_types")
    @classmethod
    def _valid_stereo_types(cls, value: tuple[StereoTypeName, ...]) -> tuple[StereoTypeName, ...]:
        if tuple(sorted(set(value))) != value:
            raise ValueError("Issue stereo types must be sorted and unique.")
        return value

    @model_validator(mode="after")
    def _stereo_issue_consistency(self) -> OverlapIssue:
        is_stereo_issue = self.code is OverlapIssueCode.UNSPECIFIED_STEREOCHEMISTRY
        if is_stereo_issue != bool(self.stereo_types):
            raise ValueError("Only unspecified-stereochemistry issues carry stereo types.")
        warning_codes = {
            OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET,
            OverlapIssueCode.DUPLICATE_ID,
            OverlapIssueCode.DUPLICATE_STRUCTURE,
        }
        expected_severity = (
            OverlapIssueSeverity.WARNING
            if self.code in warning_codes
            else OverlapIssueSeverity.ERROR
        )
        if self.severity is not expected_severity:
            raise ValueError("Overlap issue severity must match its issue code.")
        if (
            self.code
            in {
                OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET,
                OverlapIssueCode.INCOMPLETE_DETERMINATION,
            }
            and self.dataset != "both"
        ):
            raise ValueError("Aggregate overlap issues must identify both datasets.")
        return self


class OverlapProvenance(FrozenDomainModel):
    algorithm: Literal["PharmValidate development-validation overlap audit"] = (
        "PharmValidate development-validation overlap audit"
    )
    algorithm_version: Literal["1"] = "1"
    rdkit_version: str
    identifier_comparison: Literal[
        "case-sensitive equality of DatasetRow molecule_id values after boundary trimming"
    ] = "case-sensitive equality of DatasetRow molecule_id values after boundary trimming"
    canonicalization: Literal["RDKit canonical isomeric SMILES; stereochemistry is preserved"] = (
        "RDKit canonical isomeric SMILES; stereochemistry is preserved"
    )
    fragment_policy: Literal["exactly one molecular fragment required"] = (
        "exactly one molecular fragment required"
    )
    stereochemistry_completeness: Literal[
        "Chem.FindPotentialStereo; unspecified atom tetrahedral or double-bond stereo "
        "makes determination incomplete"
    ] = (
        "Chem.FindPotentialStereo; unspecified atom tetrahedral or double-bond stereo "
        "makes determination incomplete"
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
    exact_id_intersections: tuple[str, ...]
    structure_intersections: tuple[str, ...]
    id_evidence: tuple[IdOverlapEvidence, ...]
    structure_evidence: tuple[StructureOverlapEvidence, ...]
    development_records: tuple[OverlapRecordEvidence, ...]
    validation_records: tuple[OverlapRecordEvidence, ...]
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
        development_row_numbers = [record.source_row_number for record in self.development_records]
        validation_row_numbers = [record.source_row_number for record in self.validation_records]
        if len(development_row_numbers) != len(set(development_row_numbers)):
            raise ValueError("development_records source rows must be unique.")
        if len(validation_row_numbers) != len(set(validation_row_numbers)):
            raise ValueError("validation_records source rows must be unique.")
        development_ids = {
            record.molecule_id
            for record in self.development_records
            if record.molecule_id is not None
        }
        validation_ids = {
            record.molecule_id
            for record in self.validation_records
            if record.molecule_id is not None
        }
        expected_exact_ids = tuple(sorted(development_ids & validation_ids))
        development_structures = {
            record.canonical_structure
            for record in self.development_records
            if record.canonical_structure is not None
        }
        validation_structures = {
            record.canonical_structure
            for record in self.validation_records
            if record.canonical_structure is not None
        }
        expected_structures = tuple(sorted(development_structures & validation_structures))
        if self.exact_id_intersections != expected_exact_ids:
            raise ValueError("Exact ID intersections must be derived from persisted records.")
        if self.structure_intersections != expected_structures:
            raise ValueError("Structure intersections must be derived from persisted records.")
        if tuple(sorted(set(self.exact_id_intersections))) != self.exact_id_intersections:
            raise ValueError("Exact ID intersections must be sorted and unique.")
        if tuple(sorted(set(self.structure_intersections))) != self.structure_intersections:
            raise ValueError("Structure intersections must be sorted and unique.")
        has_overlap = bool(self.exact_id_intersections or self.structure_intersections)
        incomplete_issue_count = sum(
            issue.code is OverlapIssueCode.INCOMPLETE_DETERMINATION for issue in self.issues
        )
        has_incomplete = incomplete_issue_count > 0
        all_records = (*self.development_records, *self.validation_records)
        unresolved_from_evidence = any(
            record.molecule_id is None
            or record.canonical_structure is None
            or bool(record.unspecified_stereo_types)
            for record in all_records
        )
        if incomplete_issue_count != int(unresolved_from_evidence):
            raise ValueError("Exactly one incomplete issue must match unresolved record evidence.")
        has_unspecified_stereo = any(record.unspecified_stereo_types for record in all_records)
        has_stereo_issue = any(
            issue.code is OverlapIssueCode.UNSPECIFIED_STEREOCHEMISTRY for issue in self.issues
        )
        if has_stereo_issue != has_unspecified_stereo:
            raise ValueError("Stereo issues must match unspecified-stereo record evidence.")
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
        if self.development_input_count != len(self.development_records):
            raise ValueError("development_input_count must match development_records.")
        if self.validation_input_count != len(self.validation_records):
            raise ValueError("validation_input_count must match validation_records.")
        if self.exact_id_intersections != tuple(
            evidence.molecule_id for evidence in self.id_evidence
        ):
            raise ValueError("ID intersections and evidence must agree.")
        if self.structure_intersections != tuple(
            evidence.canonical_structure for evidence in self.structure_evidence
        ):
            raise ValueError("Structure intersections and evidence must agree.")
        validate_overlap_evidence(self)
        for evidence in self.id_evidence:
            if any(
                record not in self.development_records for record in evidence.development_records
            ):
                raise ValueError("ID development evidence must reference development_records.")
            if any(record not in self.validation_records for record in evidence.validation_records):
                raise ValueError("ID validation evidence must reference validation_records.")
        for evidence in self.structure_evidence:
            if any(
                record not in self.development_records for record in evidence.development_records
            ):
                raise ValueError(
                    "Structure development evidence must reference development_records."
                )
            if any(record not in self.validation_records for record in evidence.validation_records):
                raise ValueError("Structure validation evidence must reference validation_records.")
        overlap_warnings = sum(
            issue.code is OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET for issue in self.issues
        )
        if overlap_warnings != int(has_overlap):
            raise ValueError("Exactly one overlap warning is required when overlap exists.")
        validate_issue_evidence(self)
        return self


def detect_development_overlap(
    development: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
    validation: DatasetAuditResult | DatasetMappingResult | Iterable[DatasetRow],
) -> OverlapResult:
    """Compare exact identifiers and canonical isomeric structures separately."""

    development_rows = _rows(development)
    validation_rows = _rows(validation)
    _require_unique_source_rows(development_rows, "development")
    _require_unique_source_rows(validation_rows, "validation")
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
            molecule_id=molecule_id,
            development_records=development_ids[molecule_id],
            validation_records=validation_ids[molecule_id],
        )
        for molecule_id in id_intersections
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
        overlap_records = tuple(
            record
            for record in (*development_evidence, *validation_evidence)
            if record.molecule_id in id_intersections
            or record.canonical_structure in structure_intersections
        )
        issues.append(
            OverlapIssue(
                code=OverlapIssueCode.OVERLAPPING_DEVELOPMENT_SET,
                severity=OverlapIssueSeverity.WARNING,
                message=(
                    "Development and validation sets overlap by exact identifier, "
                    "canonical isomeric structure, or both; they are not independent."
                ),
                dataset="both",
                source_row_numbers=tuple(
                    sorted({record.source_row_number for record in overlap_records})
                ),
                molecule_ids=tuple(
                    sorted(
                        {
                            record.molecule_id
                            for record in overlap_records
                            if record.molecule_id is not None
                        }
                    )
                ),
            )
        )
    incomplete = development_incomplete or validation_incomplete
    if incomplete:
        unresolved_records = tuple(
            record
            for record in (*development_evidence, *validation_evidence)
            if record.molecule_id is None
            or record.structure_resolution is not StructureResolution.VALID
            or record.unspecified_stereo_types
        )
        issues.append(
            OverlapIssue(
                code=OverlapIssueCode.INCOMPLETE_DETERMINATION,
                severity=OverlapIssueSeverity.ERROR,
                message=(
                    "At least one unresolved ID, structure, or potential stereochemical "
                    "assignment prevents a complete independence determination."
                ),
                dataset="both",
                source_row_numbers=tuple(
                    sorted({record.source_row_number for record in unresolved_records})
                ),
                molecule_ids=tuple(
                    sorted(
                        {
                            record.molecule_id
                            for record in unresolved_records
                            if record.molecule_id is not None
                        }
                    )
                ),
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
        exact_id_intersections=id_intersections,
        structure_intersections=structure_intersections,
        id_evidence=id_evidence,
        structure_evidence=structure_evidence,
        development_records=development_evidence,
        validation_records=validation_evidence,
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


def _require_unique_source_rows(
    rows: tuple[DatasetRow, ...],
    dataset: Literal["development", "validation"],
) -> None:
    row_numbers = [row.source_row_number for row in rows]
    if len(row_numbers) != len(set(row_numbers)):
        raise ValueError(f"{dataset} source_row_number values must be unique.")


def _prepare(
    rows: tuple[DatasetRow, ...], dataset: Literal["development", "validation"]
) -> tuple[tuple[OverlapRecordEvidence, ...], list[OverlapIssue], bool]:
    issues: list[OverlapIssue] = []
    evidence: list[OverlapRecordEvidence] = []
    id_counts = Counter(row.molecule_id for row in rows if row.molecule_id is not None)
    incomplete = False
    for row in rows:
        unspecified_stereo_types: tuple[StereoTypeName, ...] = ()
        structure_resolution = StructureResolution.INVALID_STRUCTURE
        if row.molecule_id is None:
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
                structure_resolution = StructureResolution.NON_SINGLE_STRUCTURE
                issues.append(
                    _issue(
                        row,
                        dataset,
                        OverlapIssueCode.NON_SINGLE_STRUCTURE,
                        "Overlap canonicalization requires exactly one molecular fragment.",
                    )
                )
            else:
                working = Chem.Mol(molecule)
                structure_resolution = StructureResolution.VALID
                unspecified_stereo_types = _unspecified_stereo_types(working)
                if unspecified_stereo_types:
                    incomplete = True
                    issues.append(
                        _issue(
                            row,
                            dataset,
                            OverlapIssueCode.UNSPECIFIED_STEREOCHEMISTRY,
                            (
                                "The structure has potential atom or double-bond "
                                "stereochemistry that is not specified."
                            ),
                            stereo_types=unspecified_stereo_types,
                        )
                    )
                canonical = Chem.MolToSmiles(
                    working,
                    canonical=True,
                    isomericSmiles=True,
                )
        evidence.append(
            OverlapRecordEvidence(
                source_row_number=row.source_row_number,
                molecule_id=row.molecule_id,
                structure_resolution=structure_resolution,
                canonical_structure=canonical,
                unspecified_stereo_types=unspecified_stereo_types,
            )
        )

    for molecule_id, count in sorted(id_counts.items()):
        if count > 1:
            members = tuple(item for item in evidence if item.molecule_id == molecule_id)
            issues.append(
                OverlapIssue(
                    code=OverlapIssueCode.DUPLICATE_ID,
                    severity=OverlapIssueSeverity.WARNING,
                    message="An exact identifier occurs more than once within a set.",
                    dataset=dataset,
                    source_row_numbers=tuple(sorted({item.source_row_number for item in members})),
                    molecule_ids=tuple(
                        sorted({item.molecule_id for item in members if item.molecule_id})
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
                        sorted({item.molecule_id for item in members if item.molecule_id})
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


def _group_by_id(
    evidence: tuple[OverlapRecordEvidence, ...],
) -> dict[str, tuple[OverlapRecordEvidence, ...]]:
    grouped: dict[str, list[OverlapRecordEvidence]] = defaultdict(list)
    for record in evidence:
        if record.molecule_id is not None:
            grouped[record.molecule_id].append(record)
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


def _unspecified_stereo_types(molecule: Chem.Mol) -> tuple[StereoTypeName, ...]:
    detected: set[StereoTypeName] = set()
    for stereo in Chem.FindPotentialStereo(
        Chem.Mol(molecule),
        cleanIt=True,
        flagPossible=True,
    ):
        if stereo.specified != Chem.StereoSpecified.Unspecified:
            continue
        if stereo.type == Chem.StereoType.Atom_Tetrahedral:
            detected.add("atom_tetrahedral")
        elif stereo.type == Chem.StereoType.Bond_Double:
            detected.add("bond_double")
    return tuple(sorted(detected))


def _issue(
    row: DatasetRow,
    dataset: Literal["development", "validation"],
    code: OverlapIssueCode,
    message: str,
    *,
    stereo_types: tuple[StereoTypeName, ...] = (),
) -> OverlapIssue:
    return OverlapIssue(
        code=code,
        severity=OverlapIssueSeverity.ERROR,
        message=message,
        dataset=dataset,
        source_row_numbers=(row.source_row_number,),
        molecule_ids=(row.molecule_id,) if row.molecule_id is not None else (),
        stereo_types=stereo_types,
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
    "StructureResolution",
    "detect_development_overlap",
]
