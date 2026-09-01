from __future__ import annotations

import math

from pharmvalidate.domain.datasets import (
    ColumnMapping,
    DatasetClass,
    DatasetIssue,
    DatasetIssueCode,
    DatasetIssueSeverity,
    DatasetMappingResult,
    DatasetRecord,
    DatasetRow,
)


class DatasetMappingError(ValueError):
    """Raised when a requested source-to-canonical column mapping is invalid."""


def apply_column_mapping(
    dataset: DatasetRecord,
    mapping: ColumnMapping,
) -> DatasetMappingResult:
    """Map source rows to canonical dataset rows without mutating the preview."""

    available = {column.name for column in dataset.columns}
    required = {"Molecule_ID": mapping.molecule_id}
    optional = {
        "Microspecies_ID": mapping.microspecies_id,
        "Stereoisomer_ID": mapping.stereoisomer_id,
        "Conformer_ID": mapping.conformer_id,
        "Class": mapping.experimental_class,
        "Score": mapping.score,
        "Structure": mapping.structure,
        "Hit_Status": mapping.hit_status,
        "Result_State": mapping.result_state,
        "Score_Direction": mapping.score_direction,
    }
    missing = [
        f"{role}={column!r}"
        for role, column in {**required, **optional}.items()
        if column is not None and column not in available
    ]
    if missing:
        raise DatasetMappingError(
            "Mapped source columns were not found: " + ", ".join(sorted(missing)) + "."
        )

    rows: list[DatasetRow] = []
    issues: list[DatasetIssue] = []
    for source_values, source_row_number in zip(
        dataset.source_rows,
        dataset.source_row_numbers,
        strict=True,
    ):
        molecule_id = _optional_text(source_values[mapping.molecule_id])
        experimental_class: DatasetClass | None = None
        if mapping.experimental_class is not None:
            raw_class = source_values[mapping.experimental_class]
            experimental_class, class_issue = _normalize_class(
                raw_class,
                mapping=mapping,
                source_row_number=source_row_number,
                molecule_id=molecule_id,
            )
            if class_issue is not None:
                issues.append(class_issue)

        score: float | None = None
        raw_score: str | None = None
        if mapping.score is not None:
            raw_score_value = source_values[mapping.score]
            raw_score = _optional_text(raw_score_value)
            score, score_issue = _normalize_score(
                raw_score_value,
                source_row_number=source_row_number,
                molecule_id=molecule_id,
            )
            if score_issue is not None:
                issues.append(score_issue)

        structure = (
            _optional_text(source_values[mapping.structure])
            if mapping.structure is not None
            else None
        )
        rows.append(
            DatasetRow(
                source_row_number=source_row_number,
                molecule_id=molecule_id,
                experimental_class=experimental_class,
                score=score,
                structure=structure,
                raw_score=raw_score,
                source_values=source_values,
            )
        )

    return DatasetMappingResult(
        source_sha256=dataset.source_sha256,
        mapping=mapping,
        rows=tuple(rows),
        issues=tuple(issues),
    )


def _normalize_class(
    value: object,
    *,
    mapping: ColumnMapping,
    source_row_number: int,
    molecule_id: str | None,
) -> tuple[DatasetClass | None, DatasetIssue | None]:
    text = _optional_text(value)
    if text is None:
        return None, None
    alias = text.casefold()
    if alias in {DatasetClass.ACTIVE.value, DatasetClass.DECOY.value}:
        return DatasetClass(alias), None

    target = mapping.class_aliases.get(alias)
    if target is None:
        return None, _row_issue(
            code=DatasetIssueCode.UNKNOWN_CLASS,
            message=f"Class value {text!r} is not mapped to active or decoy.",
            source_row_number=source_row_number,
            molecule_id=molecule_id,
            details={"raw_class": text},
        )
    if not mapping.class_mapping_confirmed:
        return None, _row_issue(
            code=DatasetIssueCode.AMBIGUOUS_CLASS_MAPPING,
            message=(
                f"Class alias {text!r} requires explicit confirmation before it maps to "
                f"{target.value!r}."
            ),
            source_row_number=source_row_number,
            molecule_id=molecule_id,
            details={"raw_class": text, "proposed_class": target.value},
        )
    return target, None


def _normalize_score(
    value: object,
    *,
    source_row_number: int,
    molecule_id: str | None,
) -> tuple[float | None, DatasetIssue | None]:
    text = _optional_text(value)
    if text is None:
        return None, _row_issue(
            code=DatasetIssueCode.MISSING_SCORE,
            message="Score is missing.",
            source_row_number=source_row_number,
            molecule_id=molecule_id,
        )
    if isinstance(value, bool):
        return None, _row_issue(
            code=DatasetIssueCode.INVALID_SCORE,
            message=f"Score value {text!r} is not numeric.",
            source_row_number=source_row_number,
            molecule_id=molecule_id,
            details={"raw_score": text},
        )
    try:
        score = float(text)
    except ValueError:
        return None, _row_issue(
            code=DatasetIssueCode.INVALID_SCORE,
            message=f"Score value {text!r} is not numeric.",
            source_row_number=source_row_number,
            molecule_id=molecule_id,
            details={"raw_score": text},
        )
    if not math.isfinite(score):
        return None, _row_issue(
            code=DatasetIssueCode.NONFINITE_SCORE,
            message=f"Score value {text!r} is non-finite.",
            source_row_number=source_row_number,
            molecule_id=molecule_id,
            details={"raw_score": text},
        )
    return score, None


def _row_issue(
    *,
    code: DatasetIssueCode,
    message: str,
    source_row_number: int,
    molecule_id: str | None,
    details: dict[str, object] | None = None,
) -> DatasetIssue:
    return DatasetIssue(
        code=code,
        severity=DatasetIssueSeverity.ERROR,
        message=message,
        source_row_numbers=(source_row_number,),
        molecule_ids=(molecule_id,) if molecule_id is not None else (),
        details=details or {},
    )


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = ["DatasetMappingError", "apply_column_mapping"]
