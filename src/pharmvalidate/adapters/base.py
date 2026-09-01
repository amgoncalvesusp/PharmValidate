from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, runtime_checkable

from pydantic import Field, field_serializer, field_validator, model_validator

from pharmvalidate.domain.datasets import ColumnMapping, DatasetClass, DatasetRecord
from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.pharmacophore import (
    HitStatus,
    PharmacophoreImportIssue,
    PharmacophoreImportProvenance,
    PharmacophoreImportResult,
    PharmacophoreIssueCode,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)

ADAPTER_VERSION = "1.0.0"
ADAPTER_SCHEMA_VERSION = "1"


class HitEvidencePolicy(FrozenDomainModel):
    aliases: Mapping[str, HitStatus] = Field(default_factory=dict)
    aliases_confirmed: bool = False

    @field_validator("aliases", mode="before")
    @classmethod
    def _normalize_aliases(cls, value: object) -> Mapping[str, HitStatus | str]:
        if not isinstance(value, Mapping):
            raise ValueError("aliases must be a mapping.")
        normalized: dict[str, HitStatus | str] = {}
        for raw_alias, raw_status in value.items():
            if not isinstance(raw_alias, str) or not raw_alias.strip():
                raise ValueError("Hit aliases must be nonblank strings.")
            alias = raw_alias.strip()
            if alias in normalized:
                raise ValueError(f"Duplicate hit alias {alias!r}.")
            normalized[alias] = HitStatus(raw_status)
        return MappingProxyType(dict(sorted(normalized.items())))

    @field_validator("aliases", mode="after")
    @classmethod
    def _refreeze_aliases(cls, value: Mapping[str, HitStatus]) -> Mapping[str, HitStatus]:
        return MappingProxyType(dict(sorted(value.items())))

    @model_validator(mode="after")
    def _require_alias_confirmation(self) -> HitEvidencePolicy:
        if self.aliases and not self.aliases_confirmed:
            raise ValueError("Custom hit aliases require explicit confirmation.")
        return self

    @field_serializer("aliases")
    def _serialize_aliases(self, value: Mapping[str, HitStatus]) -> dict[str, str]:
        return {alias: status.value for alias, status in value.items()}


class PharmacophoreAdapterConfig(FrozenDomainModel):
    mapping: ColumnMapping
    score_direction: ScoreDirection | None = None
    evidence_policy: HitEvidencePolicy = Field(default_factory=HitEvidencePolicy)
    header_row: int = Field(default=1, ge=1)
    max_rows: int = Field(default=100_000, ge=1)
    max_file_size_bytes: int = Field(default=25_000_000, ge=1)
    max_source_rows_scanned: int = Field(default=250_000, ge=1)
    provenance_metadata: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("provenance_metadata", mode="before")
    @classmethod
    def _freeze_provenance_metadata(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="provenance_metadata")

    @field_validator("provenance_metadata", mode="after")
    @classmethod
    def _refreeze_provenance_metadata(
        cls,
        value: Mapping[str, object],
    ) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="provenance_metadata")

    @model_validator(mode="after")
    def _validate_mapping_contract(self) -> PharmacophoreAdapterConfig:
        if self.mapping.score is None:
            raise ValueError("A score column mapping is required.")
        if self.mapping.result_state is None and self.mapping.hit_status is None:
            raise ValueError("A result_state or hit_status evidence column is required.")
        fixed = self.score_direction is not None
        mapped = self.mapping.score_direction is not None
        if fixed == mapped:
            raise ValueError(
                "Provide exactly one explicit score direction: fixed configuration "
                "or mapped column."
            )
        if self.evidence_policy.aliases and self.mapping.hit_status is None:
            raise ValueError("Hit aliases require a hit_status column mapping.")
        return self

    @field_serializer("provenance_metadata")
    def _serialize_provenance_metadata(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


@runtime_checkable
class PharmacophoreResultAdapter(Protocol):
    @property
    def mapping(self) -> ColumnMapping: ...

    def read(self, path: Path | str) -> PharmacophoreImportResult: ...


def parse_pharmacophore_record(
    dataset: DatasetRecord,
    *,
    config: PharmacophoreAdapterConfig,
    adapter_name: str,
) -> PharmacophoreImportResult:
    """Normalize one bounded Task 8 preview without mutating its source rows."""

    _validate_mapped_columns(dataset, config.mapping)
    row_directions, direction_issues, resolved_direction = _resolve_directions(
        dataset,
        config=config,
    )
    batch_provenance = PharmacophoreImportProvenance(
        source_path=dataset.source_path,
        source_sha256=dataset.source_sha256,
        source_format=dataset.source_format,
        sheet_name=dataset.sheet_name,
        header_row=dataset.header_row,
        adapter_name=adapter_name,
        adapter_version=ADAPTER_VERSION,
        adapter_schema_version=ADAPTER_SCHEMA_VERSION,
        score_direction=resolved_direction,
        column_mapping=config.mapping,
        metadata={
            **config.provenance_metadata,
            "hit_aliases": {
                alias: status.value for alias, status in config.evidence_policy.aliases.items()
            },
            "hit_aliases_confirmed": config.evidence_policy.aliases_confirmed,
        },
    )

    observations: list[PharmacophoreObservation] = []
    issues: list[PharmacophoreImportIssue] = []
    for index, (raw_values, source_row_number) in enumerate(
        zip(dataset.source_rows, dataset.source_row_numbers, strict=True)
    ):
        direction = row_directions[index]
        source_provenance = _row_provenance(
            batch_provenance,
            source_row_number=source_row_number,
            score_direction=direction,
        )
        direction_issue = direction_issues[index]
        if direction_issue is not None:
            issues.append(
                _issue(
                    code=direction_issue[0],
                    message=direction_issue[1],
                    source_provenance=source_provenance,
                    raw_values=raw_values,
                )
            )
            continue
        assert direction is not None

        observation, issue = _normalize_row(
            raw_values,
            source_provenance=source_provenance,
            mapping=config.mapping,
            evidence_policy=config.evidence_policy,
        )
        if issue is not None:
            issues.append(issue)
        else:
            assert observation is not None
            observations.append(observation)

    return PharmacophoreImportResult(
        provenance=batch_provenance,
        source_row_numbers=dataset.source_row_numbers,
        observations=tuple(observations),
        issues=tuple(issues),
        source_row_count=dataset.row_count,
        observation_count=len(observations),
        issue_count=len(issues),
    )


def _validate_mapped_columns(dataset: DatasetRecord, mapping: ColumnMapping) -> None:
    available = {column.name for column in dataset.columns}
    roles = {
        "Molecule_ID": mapping.molecule_id,
        "Microspecies_ID": mapping.microspecies_id,
        "Stereoisomer_ID": mapping.stereoisomer_id,
        "Conformer_ID": mapping.conformer_id,
        "Class": mapping.experimental_class,
        "Score": mapping.score,
        "Hit_Status": mapping.hit_status,
        "Result_State": mapping.result_state,
        "Score_Direction": mapping.score_direction,
    }
    missing = [
        f"{role}={column!r}"
        for role, column in roles.items()
        if column is not None and column not in available
    ]
    if missing:
        raise ValueError("Mapped source columns were not found: " + ", ".join(missing) + ".")


def _resolve_directions(
    dataset: DatasetRecord,
    *,
    config: PharmacophoreAdapterConfig,
) -> tuple[
    tuple[ScoreDirection | None, ...],
    tuple[tuple[PharmacophoreIssueCode, str] | None, ...],
    ScoreDirection | None,
]:
    if config.score_direction is not None:
        directions = (config.score_direction,) * dataset.row_count
        return directions, (None,) * dataset.row_count, config.score_direction

    column = config.mapping.score_direction
    assert column is not None
    parsed: list[ScoreDirection | None] = []
    issues: list[tuple[PharmacophoreIssueCode, str] | None] = []
    for raw_values in dataset.source_rows:
        raw_direction = _optional_text(raw_values[column])
        try:
            direction = ScoreDirection(raw_direction) if raw_direction is not None else None
        except ValueError:
            direction = None
        parsed.append(direction)
        if direction is None:
            issues.append(
                (
                    PharmacophoreIssueCode.UNKNOWN_SCORE_DIRECTION,
                    f"Score direction {raw_direction!r} is not a canonical direction.",
                )
            )
        else:
            issues.append(None)

    resolved = next((direction for direction in parsed if direction is not None), None)
    if resolved is not None:
        for index, direction in enumerate(parsed):
            if direction is not None and direction is not resolved:
                issues[index] = (
                    PharmacophoreIssueCode.MIXED_SCORE_DIRECTION,
                    f"Score direction {direction.value!r} conflicts with {resolved.value!r}.",
                )
    return tuple(parsed), tuple(issues), resolved


def _normalize_row(
    raw_values: Mapping[str, object],
    *,
    source_provenance: PharmacophoreSourceProvenance,
    mapping: ColumnMapping,
    evidence_policy: HitEvidencePolicy,
) -> tuple[PharmacophoreObservation | None, PharmacophoreImportIssue | None]:
    direction = source_provenance.score_direction
    if direction is None:
        raise ValueError("Observation rows require an explicit score direction.")
    parent_id = _optional_text(raw_values[mapping.molecule_id])
    if parent_id is None:
        return None, _issue(
            code=PharmacophoreIssueCode.MISSING_PARENT_ID,
            message="Parent molecule identifier is required.",
            source_provenance=source_provenance,
            raw_values=raw_values,
        )

    experimental_class, class_problem = _normalize_class(raw_values, mapping=mapping)
    if class_problem is not None:
        return None, _issue(
            code=class_problem[0],
            message=class_problem[1],
            source_provenance=source_provenance,
            raw_values=raw_values,
        )

    assert mapping.score is not None
    score, score_problem = _normalize_score(raw_values[mapping.score])
    if score_problem is not None:
        return None, _issue(
            code=score_problem[0],
            message=score_problem[1],
            source_provenance=source_provenance,
            raw_values=raw_values,
        )

    explicit_state, state_problem = _normalize_result_state(raw_values, mapping=mapping)
    if state_problem is not None:
        return None, _issue(
            code=state_problem[0],
            message=state_problem[1],
            source_provenance=source_provenance,
            raw_values=raw_values,
        )
    marker, marker_problem = _normalize_hit_marker(
        raw_values,
        mapping=mapping,
        evidence_policy=evidence_policy,
    )
    if marker_problem is not None:
        return None, _issue(
            code=marker_problem[0],
            message=marker_problem[1],
            source_provenance=source_provenance,
            raw_values=raw_values,
        )

    state, status, evidence_problem = _resolve_result_evidence(
        score=score,
        explicit_state=explicit_state,
        marker=marker,
    )
    if evidence_problem is not None:
        return None, _issue(
            code=evidence_problem[0],
            message=evidence_problem[1],
            source_provenance=source_provenance,
            raw_values=raw_values,
        )

    return (
        PharmacophoreObservation(
            parent_molecule_id=parent_id,
            microspecies_id=_mapped_text(raw_values, mapping.microspecies_id),
            stereoisomer_id=_mapped_text(raw_values, mapping.stereoisomer_id),
            conformer_id=_mapped_text(raw_values, mapping.conformer_id),
            experimental_class=experimental_class,
            score=score,
            hit_status=status,
            result_state=state,
            score_direction=direction,
            source_provenance=source_provenance,
        ),
        None,
    )


def _normalize_class(
    raw_values: Mapping[str, object],
    *,
    mapping: ColumnMapping,
) -> tuple[DatasetClass | None, tuple[PharmacophoreIssueCode, str] | None]:
    if mapping.experimental_class is None:
        return None, None
    text = _optional_text(raw_values[mapping.experimental_class])
    if text is None:
        return None, None
    canonical = text.casefold()
    if canonical in {DatasetClass.ACTIVE.value, DatasetClass.DECOY.value}:
        return DatasetClass(canonical), None
    target = mapping.class_aliases.get(canonical)
    if target is None:
        return None, (
            PharmacophoreIssueCode.UNKNOWN_CLASS,
            f"Class value {text!r} is not mapped to active or decoy.",
        )
    if not mapping.class_mapping_confirmed:
        return None, (
            PharmacophoreIssueCode.UNCONFIRMED_CLASS_ALIAS,
            f"Class alias {text!r} requires explicit confirmation.",
        )
    return target, None


def _normalize_score(
    value: object,
) -> tuple[float | None, tuple[PharmacophoreIssueCode, str] | None]:
    text = _optional_text(value)
    if text is None:
        return None, None
    if isinstance(value, bool):
        return None, (PharmacophoreIssueCode.INVALID_SCORE, "Boolean scores are invalid.")
    try:
        score = float(text)
    except ValueError:
        return None, (
            PharmacophoreIssueCode.INVALID_SCORE,
            f"Score value {text!r} is not numeric.",
        )
    if not math.isfinite(score):
        return None, (
            PharmacophoreIssueCode.NONFINITE_SCORE,
            f"Score value {text!r} is non-finite.",
        )
    return score, None


def _normalize_result_state(
    raw_values: Mapping[str, object],
    *,
    mapping: ColumnMapping,
) -> tuple[ResultState | None, tuple[PharmacophoreIssueCode, str] | None]:
    if mapping.result_state is None:
        return None, None
    text = _optional_text(raw_values[mapping.result_state])
    if text is None:
        return None, None
    try:
        return ResultState(text), None
    except ValueError:
        return None, (
            PharmacophoreIssueCode.UNKNOWN_RESULT_STATE,
            f"Result state {text!r} is not canonical.",
        )


def _normalize_hit_marker(
    raw_values: Mapping[str, object],
    *,
    mapping: ColumnMapping,
    evidence_policy: HitEvidencePolicy,
) -> tuple[HitStatus | None, tuple[PharmacophoreIssueCode, str] | None]:
    if mapping.hit_status is None:
        return None, None
    text = _optional_text(raw_values[mapping.hit_status])
    if text is None:
        return None, None
    try:
        return HitStatus(text), None
    except ValueError:
        alias = evidence_policy.aliases.get(text)
        if alias is not None:
            return alias, None
        return None, (
            PharmacophoreIssueCode.UNKNOWN_HIT_STATUS,
            f"Hit marker {text!r} is not canonical or a confirmed alias.",
        )


def _resolve_result_evidence(
    *,
    score: float | None,
    explicit_state: ResultState | None,
    marker: HitStatus | None,
) -> tuple[
    ResultState,
    HitStatus,
    tuple[PharmacophoreIssueCode, str] | None,
]:
    if explicit_state is ResultState.VALID_SCORE:
        if score is None:
            return (
                explicit_state,
                HitStatus.UNKNOWN,
                (
                    PharmacophoreIssueCode.MISSING_SCORE_FOR_HIT,
                    "valid_score requires a finite score.",
                ),
            )
        if marker in {HitStatus.NO_HIT, HitStatus.UNKNOWN}:
            assert marker is not None
            return (
                explicit_state,
                marker,
                (
                    PharmacophoreIssueCode.CONFLICTING_RESULT_EVIDENCE,
                    "valid_score conflicts with an explicitly non-hit or unknown marker.",
                ),
            )
        return explicit_state, HitStatus.HIT, None

    if explicit_state is ResultState.NO_HIT:
        if score is not None or marker in {HitStatus.HIT, HitStatus.UNKNOWN}:
            return (
                explicit_state,
                HitStatus.NO_HIT,
                (
                    PharmacophoreIssueCode.CONFLICTING_RESULT_EVIDENCE,
                    "no_hit conflicts with a score or explicitly hit/unknown marker.",
                ),
            )
        return explicit_state, HitStatus.NO_HIT, None

    if explicit_state is ResultState.MISSING_FAILED:
        if score is not None or marker in {HitStatus.HIT, HitStatus.NO_HIT}:
            return (
                explicit_state,
                HitStatus.UNKNOWN,
                (
                    PharmacophoreIssueCode.CONFLICTING_RESULT_EVIDENCE,
                    "missing_failed conflicts with a score or completed hit/no-hit marker.",
                ),
            )
        return explicit_state, HitStatus.UNKNOWN, None

    if score is not None:
        if marker is HitStatus.HIT:
            return ResultState.VALID_SCORE, HitStatus.HIT, None
        if marker is HitStatus.NO_HIT:
            return (
                ResultState.VALID_SCORE,
                marker,
                (
                    PharmacophoreIssueCode.CONFLICTING_RESULT_EVIDENCE,
                    "A nonblank score conflicts with explicit no-hit evidence.",
                ),
            )
        return (
            ResultState.VALID_SCORE,
            HitStatus.UNKNOWN,
            (
                PharmacophoreIssueCode.MISSING_HIT_EVIDENCE,
                "A score requires explicit hit evidence.",
            ),
        )
    if marker is HitStatus.HIT:
        return (
            ResultState.MISSING_FAILED,
            marker,
            (
                PharmacophoreIssueCode.MISSING_SCORE_FOR_HIT,
                "A hit marker requires a finite score.",
            ),
        )
    if marker is HitStatus.NO_HIT:
        return ResultState.NO_HIT, HitStatus.NO_HIT, None
    return ResultState.MISSING_FAILED, HitStatus.UNKNOWN, None


def _row_provenance(
    batch: PharmacophoreImportProvenance,
    *,
    source_row_number: int,
    score_direction: ScoreDirection | None,
) -> PharmacophoreSourceProvenance:
    return PharmacophoreSourceProvenance(
        source_path=batch.source_path,
        source_sha256=batch.source_sha256,
        source_format=batch.source_format,
        sheet_name=batch.sheet_name,
        header_row=batch.header_row,
        source_row_number=source_row_number,
        adapter_name=batch.adapter_name,
        adapter_version=batch.adapter_version,
        adapter_schema_version=batch.adapter_schema_version,
        score_direction=score_direction,
        score_transform=batch.score_transform,
        column_mapping=batch.column_mapping,
        metadata=batch.metadata,
    )


def _issue(
    *,
    code: PharmacophoreIssueCode,
    message: str,
    source_provenance: PharmacophoreSourceProvenance,
    raw_values: Mapping[str, object],
) -> PharmacophoreImportIssue:
    return PharmacophoreImportIssue(
        code=code,
        message=message,
        source_provenance=source_provenance,
        raw_values=raw_values,
    )


def _mapped_text(raw_values: Mapping[str, object], column: str | None) -> str | None:
    return _optional_text(raw_values[column]) if column is not None else None


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


__all__ = [
    "ADAPTER_SCHEMA_VERSION",
    "ADAPTER_VERSION",
    "HitEvidencePolicy",
    "PharmacophoreAdapterConfig",
    "PharmacophoreResultAdapter",
    "parse_pharmacophore_record",
]
