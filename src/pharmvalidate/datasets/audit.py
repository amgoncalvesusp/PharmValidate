from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable

from rdkit import Chem, rdBase

from pharmvalidate.domain.datasets import (
    DatasetAuditResult,
    DatasetClass,
    DatasetIssue,
    DatasetIssueCode,
    DatasetIssueSeverity,
    DatasetMappingResult,
    DatasetRow,
)


def audit_dataset(
    dataset: DatasetMappingResult | Iterable[DatasetRow],
    *,
    expected_active_to_decoy_ratio: tuple[float, float] = (0.01, 1.0),
) -> DatasetAuditResult:
    """Audit canonical rows, preserving mapping issues and returning normalized copies."""

    minimum_ratio, maximum_ratio = expected_active_to_decoy_ratio
    if (
        not math.isfinite(minimum_ratio)
        or not math.isfinite(maximum_ratio)
        or minimum_ratio < 0
        or maximum_ratio <= minimum_ratio
    ):
        raise ValueError(
            "expected_active_to_decoy_ratio must be a nonnegative increasing interval."
        )

    if isinstance(dataset, DatasetMappingResult):
        source_rows = dataset.rows
        issues = list(dataset.issues)
    else:
        source_rows = tuple(dataset)
        issues = []

    normalized_rows, canonical_by_id, canonical_groups, structure_issues = _canonicalize_structures(
        source_rows
    )
    issues.extend(structure_issues)
    issues.extend(_missing_value_issues(normalized_rows, existing=issues))
    issues.extend(_duplicate_id_issues(normalized_rows))
    issues.extend(_structure_group_issues(normalized_rows, canonical_groups))

    active_count = sum(row.experimental_class is DatasetClass.ACTIVE for row in normalized_rows)
    decoy_count = sum(row.experimental_class is DatasetClass.DECOY for row in normalized_rows)
    ratio_issue = _class_ratio_issue(
        active_count,
        decoy_count,
        minimum_ratio=minimum_ratio,
        maximum_ratio=maximum_ratio,
    )
    if ratio_issue is not None:
        issues.append(ratio_issue)

    deduplicated_issues = _deduplicate_issues(issues)
    error_count = sum(issue.severity is DatasetIssueSeverity.ERROR for issue in deduplicated_issues)
    warning_count = sum(
        issue.severity is DatasetIssueSeverity.WARNING for issue in deduplicated_issues
    )
    return DatasetAuditResult(
        rows=normalized_rows,
        issues=deduplicated_issues,
        canonical_structure_by_id=canonical_by_id,
        active_count=active_count,
        decoy_count=decoy_count,
        error_count=error_count,
        warning_count=warning_count,
        is_valid=error_count == 0,
    )


def _canonicalize_structures(
    rows: tuple[DatasetRow, ...],
) -> tuple[
    tuple[DatasetRow, ...],
    dict[str, str],
    dict[str, tuple[int, ...]],
    tuple[DatasetIssue, ...],
]:
    normalized: list[DatasetRow] = []
    canonical_by_id: dict[str, str] = {}
    group_indices: dict[str, list[int]] = defaultdict(list)
    issues: list[DatasetIssue] = []

    for index, row in enumerate(rows):
        canonical: str | None = None
        if row.structure is not None:
            with rdBase.BlockLogs():
                molecule = Chem.MolFromSmiles(row.structure)
            if molecule is None:
                issues.append(
                    _issue_for_rows(
                        code=DatasetIssueCode.INVALID_STRUCTURE,
                        severity=DatasetIssueSeverity.ERROR,
                        message=f"Structure {row.structure!r} could not be parsed by RDKit.",
                        rows=(row,),
                        details={"structure": row.structure},
                    )
                )
            else:
                canonical = Chem.MolToSmiles(
                    molecule,
                    canonical=True,
                    isomericSmiles=True,
                )
                group_indices[canonical].append(index)
                if row.molecule_id is not None:
                    canonical_by_id.setdefault(row.molecule_id, canonical)
        normalized.append(row.model_copy(update={"canonical_structure": canonical}))

    return (
        tuple(normalized),
        canonical_by_id,
        {structure: tuple(indices) for structure, indices in group_indices.items()},
        tuple(issues),
    )


def _missing_value_issues(
    rows: tuple[DatasetRow, ...],
    *,
    existing: list[DatasetIssue],
) -> tuple[DatasetIssue, ...]:
    issues: list[DatasetIssue] = []
    existing_score_problem_rows = {
        row_number
        for issue in existing
        if issue.code
        in {
            DatasetIssueCode.MISSING_SCORE,
            DatasetIssueCode.NONFINITE_SCORE,
            DatasetIssueCode.INVALID_SCORE,
        }
        for row_number in issue.source_row_numbers
    }
    for row in rows:
        if row.molecule_id is None:
            issues.append(
                _issue_for_rows(
                    code=DatasetIssueCode.MISSING_ID,
                    severity=DatasetIssueSeverity.ERROR,
                    message="Molecule identifier is missing.",
                    rows=(row,),
                )
            )
        if row.experimental_class is None:
            issues.append(
                _issue_for_rows(
                    code=DatasetIssueCode.MISSING_CLASS,
                    severity=DatasetIssueSeverity.ERROR,
                    message="Experimental class is missing or unresolved.",
                    rows=(row,),
                )
            )
        if row.score is None and row.source_row_number not in existing_score_problem_rows:
            issues.append(_raw_score_issue(row))
    return tuple(issues)


def _raw_score_issue(row: DatasetRow) -> DatasetIssue:
    raw_score = row.raw_score
    if raw_score is None:
        code = DatasetIssueCode.MISSING_SCORE
        message = "Score is missing."
    else:
        try:
            parsed_score = float(raw_score)
        except ValueError:
            code = DatasetIssueCode.INVALID_SCORE
            message = f"Score value {raw_score!r} is not numeric."
        else:
            if math.isfinite(parsed_score):
                code = DatasetIssueCode.INVALID_SCORE
                message = f"Finite raw score {raw_score!r} has no corresponding canonical score."
            else:
                code = DatasetIssueCode.NONFINITE_SCORE
                message = f"Score value {raw_score!r} is non-finite."
    return _issue_for_rows(
        code=code,
        severity=DatasetIssueSeverity.ERROR,
        message=message,
        rows=(row,),
        details={"raw_score": raw_score} if raw_score is not None else {},
    )


def _duplicate_id_issues(rows: tuple[DatasetRow, ...]) -> tuple[DatasetIssue, ...]:
    grouped: dict[str, list[DatasetRow]] = defaultdict(list)
    for row in rows:
        if row.molecule_id is not None:
            grouped[row.molecule_id].append(row)
    return tuple(
        _issue_for_rows(
            code=DatasetIssueCode.DUPLICATE_ID,
            severity=DatasetIssueSeverity.ERROR,
            message=f"Molecule identifier {molecule_id!r} occurs more than once.",
            rows=tuple(group),
        )
        for molecule_id, group in sorted(grouped.items())
        if len(group) > 1
    )


def _structure_group_issues(
    rows: tuple[DatasetRow, ...],
    canonical_groups: dict[str, tuple[int, ...]],
) -> tuple[DatasetIssue, ...]:
    issues: list[DatasetIssue] = []
    for canonical_structure, indices in sorted(canonical_groups.items()):
        group = tuple(rows[index] for index in indices)
        identifiers = {row.molecule_id for row in group if row.molecule_id is not None}
        if len(identifiers) > 1:
            issues.append(
                _issue_for_rows(
                    code=DatasetIssueCode.DUPLICATE_STRUCTURE,
                    severity=DatasetIssueSeverity.WARNING,
                    message="The same canonical structure appears under multiple molecule IDs.",
                    rows=group,
                    details={"canonical_structure": canonical_structure},
                )
            )
        classes = {row.experimental_class for row in group if row.experimental_class is not None}
        if DatasetClass.ACTIVE in classes and DatasetClass.DECOY in classes:
            issues.append(
                _issue_for_rows(
                    code=DatasetIssueCode.CLASS_CONFLICT,
                    severity=DatasetIssueSeverity.ERROR,
                    message="The same canonical structure is labeled as both active and decoy.",
                    rows=group,
                    details={"canonical_structure": canonical_structure},
                )
            )
    return tuple(issues)


def _class_ratio_issue(
    active_count: int,
    decoy_count: int,
    *,
    minimum_ratio: float,
    maximum_ratio: float,
) -> DatasetIssue | None:
    ratio = active_count / decoy_count if decoy_count else None
    outside_range = ratio is None or ratio < minimum_ratio or ratio > maximum_ratio
    if not outside_range:
        return None
    return DatasetIssue(
        code=DatasetIssueCode.UNEXPECTED_CLASS_RATIO,
        severity=DatasetIssueSeverity.WARNING,
        message=(
            "Active-to-decoy ratio is outside the configured review interval; "
            "this is a warning, not an automatic failure."
        ),
        details={
            "active_count": active_count,
            "decoy_count": decoy_count,
            "active_to_decoy_ratio": ratio,
            "expected_minimum": minimum_ratio,
            "expected_maximum": maximum_ratio,
        },
    )


def _issue_for_rows(
    *,
    code: DatasetIssueCode,
    severity: DatasetIssueSeverity,
    message: str,
    rows: tuple[DatasetRow, ...],
    details: dict[str, object] | None = None,
) -> DatasetIssue:
    return DatasetIssue(
        code=code,
        severity=severity,
        message=message,
        source_row_numbers=tuple(row.source_row_number for row in rows),
        molecule_ids=tuple(
            sorted({row.molecule_id for row in rows if row.molecule_id is not None})
        ),
        details=details or {},
    )


def _deduplicate_issues(issues: list[DatasetIssue]) -> tuple[DatasetIssue, ...]:
    seen: set[tuple[DatasetIssueCode, tuple[int, ...], tuple[str, ...]]] = set()
    result: list[DatasetIssue] = []
    for issue in issues:
        key = (issue.code, issue.source_row_numbers, issue.molecule_ids)
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return tuple(result)


__all__ = ["audit_dataset"]
