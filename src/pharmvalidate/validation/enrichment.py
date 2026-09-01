from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.pharmacophore import ResultState, ScoreDirection
from pharmvalidate.domain.validation import (
    RevalidatedFrozenModel,
    ValidationInput,
    ValidationSample,
    ValidationWarning,
    ValidationWarningCode,
)

DEFAULT_ENRICHMENT_FRACTIONS = (0.01, 0.02, 0.05, 0.10)
ENRICHMENT_RESULT_SCHEMA_VERSION = "1"
ENRICHMENT_FORMULA_ID = "ef-fractions-v1"

_DEFAULT_METRIC_IDS = {
    0.01: "pharmvalidate.metric.ef_1_percent.v1",
    0.02: "pharmvalidate.metric.ef_2_percent.v1",
    0.05: "pharmvalidate.metric.ef_5_percent.v1",
    0.10: "pharmvalidate.metric.ef_10_percent.v1",
}


class EnrichmentInputError(ValueError):
    """Raised when parent-level ranking evidence cannot support enrichment."""


@dataclass(frozen=True, slots=True)
class RankingEvidence:
    samples: tuple[ValidationSample, ...]
    completed_no_hit_ids: tuple[str, ...]
    excluded_missing_failed_ids: tuple[str, ...]


class EnrichmentEntry(RevalidatedFrozenModel):
    fraction: float
    top_count: int = Field(ge=1)
    active_count: int = Field(ge=0)
    enrichment_factor: float = Field(ge=0)
    metric_id: str | None
    formula_id: Literal["ef-fractions-v1"]

    @field_validator("fraction", "enrichment_factor", mode="before")
    @classmethod
    def _strict_floats(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("top_count", "active_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @model_validator(mode="after")
    def _validate_entry(self) -> EnrichmentEntry:
        if not 0.0 < self.fraction <= 1.0:
            raise ValueError("Enrichment fractions must be within (0, 1].")
        if self.active_count > self.top_count:
            raise ValueError("Top-list active count cannot exceed top-list size.")
        return self


class EnrichmentResult(RevalidatedFrozenModel):
    input_data: ValidationInput
    requested_fractions: tuple[float, ...]
    entries: tuple[EnrichmentEntry, ...]
    ranked_parent_ids: tuple[str, ...]
    included_sample_count: int = Field(ge=1)
    total_active_count: int = Field(ge=1)
    completed_no_hit_ids: tuple[str, ...]
    excluded_missing_failed_ids: tuple[str, ...]
    warnings: tuple[ValidationWarning, ...]
    formula_id: Literal["ef-fractions-v1"]
    schema_version: Literal["1"]

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator("requested_fractions", mode="before")
    @classmethod
    def _validate_fractions(cls, value: object) -> tuple[float, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("requested_fractions must be a sequence.")
        return _normalize_fractions(value)

    @field_validator("entries", mode="before")
    @classmethod
    def _revalidate_entries(cls, value: object) -> tuple[EnrichmentEntry, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("Enrichment entries must be a sequence.")
        return tuple(
            EnrichmentEntry.model_validate(
                item.model_dump(mode="json") if isinstance(item, EnrichmentEntry) else item
            )
            for item in value
        )

    @field_validator("warnings", mode="before")
    @classmethod
    def _revalidate_warnings(cls, value: object) -> tuple[ValidationWarning, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("Enrichment warnings must be a sequence.")
        return tuple(
            ValidationWarning.model_validate(
                item.model_dump(mode="json") if isinstance(item, ValidationWarning) else item
            )
            for item in value
        )

    @field_validator("included_sample_count", "total_active_count", mode="before")
    @classmethod
    def _strict_result_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @model_validator(mode="after")
    def _validate_derivation(self) -> EnrichmentResult:
        expected = _derive_enrichment_payload(self.input_data, self.requested_fractions)
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"Enrichment {field_name} must match derived input evidence.")
        return self


def calculate_enrichment(
    input_data: ValidationInput,
    fractions: Sequence[float] = DEFAULT_ENRICHMENT_FRACTIONS,
) -> EnrichmentResult:
    """Calculate deterministic parent-level enrichment factors."""

    normalized = _normalize_fractions(fractions)
    validated = _validated_input(input_data)
    payload = _derive_enrichment_payload(validated, normalized)
    return EnrichmentResult.model_validate(
        {
            "input_data": validated.model_dump(mode="json"),
            "requested_fractions": normalized,
            "formula_id": ENRICHMENT_FORMULA_ID,
            "schema_version": ENRICHMENT_RESULT_SCHEMA_VERSION,
            **payload,
        }
    )


def rank_validation_input(input_data: ValidationInput) -> RankingEvidence:
    """Rank valid scores best first, then completed no-hits, never missing failures."""

    validated = _validated_input(input_data)
    valid = [
        sample for sample in validated.samples if sample.result_state is ResultState.VALID_SCORE
    ]
    if not valid:
        raise EnrichmentInputError(
            "Early-recognition ranking requires at least one continuous valid score."
        )
    no_hits = sorted(
        (sample for sample in validated.samples if sample.result_state is ResultState.NO_HIT),
        key=lambda sample: sample.parent_molecule_id,
    )
    missing = tuple(
        sample.parent_molecule_id
        for sample in validated.samples
        if sample.result_state is ResultState.MISSING_FAILED
    )
    direction = validated.score_direction
    ordered_valid = sorted(valid, key=lambda sample: _score_sort_key(sample, direction))
    return RankingEvidence(
        samples=tuple([*ordered_valid, *no_hits]),
        completed_no_hit_ids=tuple(sample.parent_molecule_id for sample in no_hits),
        excluded_missing_failed_ids=missing,
    )


def _derive_enrichment_payload(
    input_data: ValidationInput,
    fractions: tuple[float, ...],
) -> dict[str, object]:
    evidence = rank_validation_input(input_data)
    size = len(evidence.samples)
    total_actives = sum(
        sample.experimental_class is DatasetClass.ACTIVE for sample in evidence.samples
    )
    if total_actives == 0:
        raise EnrichmentInputError("Enrichment factors require at least one active molecule.")
    entries = tuple(
        _enrichment_entry(evidence.samples, fraction, total_actives) for fraction in fractions
    )
    return {
        "entries": entries,
        "ranked_parent_ids": tuple(sample.parent_molecule_id for sample in evidence.samples),
        "included_sample_count": size,
        "total_active_count": total_actives,
        "completed_no_hit_ids": evidence.completed_no_hit_ids,
        "excluded_missing_failed_ids": evidence.excluded_missing_failed_ids,
        "warnings": _missing_warnings(evidence.excluded_missing_failed_ids),
    }


def _enrichment_entry(
    samples: tuple[ValidationSample, ...],
    fraction: float,
    total_actives: int,
) -> EnrichmentEntry:
    top_count = max(1, math.ceil(fraction * len(samples)))
    active_count = sum(
        sample.experimental_class is DatasetClass.ACTIVE for sample in samples[:top_count]
    )
    enrichment_factor = (active_count / top_count) / (total_actives / len(samples))
    return EnrichmentEntry(
        fraction=fraction,
        top_count=top_count,
        active_count=active_count,
        enrichment_factor=enrichment_factor,
        metric_id=_DEFAULT_METRIC_IDS.get(fraction),
        formula_id=ENRICHMENT_FORMULA_ID,
    )


def _score_sort_key(
    sample: ValidationSample,
    direction: ScoreDirection,
) -> tuple[float, str]:
    if sample.score is None:
        raise EnrichmentInputError("A valid-score sample cannot have a missing score.")
    directional_score = (
        -sample.score if direction is ScoreDirection.HIGHER_IS_BETTER else sample.score
    )
    return directional_score, sample.parent_molecule_id


def _normalize_fractions(values: Sequence[object]) -> tuple[float, ...]:
    if isinstance(values, str | bytes | bytearray) or not values:
        raise EnrichmentInputError("At least one enrichment fraction is required.")
    try:
        normalized = tuple(_strict_real(value, field_name="fraction") for value in values)
    except ValueError as error:
        raise EnrichmentInputError(str(error)) from error
    if any(not 0.0 < value <= 1.0 for value in normalized):
        raise EnrichmentInputError("Enrichment fractions must be finite and within (0, 1].")
    if len(set(normalized)) != len(normalized):
        raise EnrichmentInputError("Enrichment fractions must be unique.")
    return normalized


def _missing_warnings(excluded_ids: tuple[str, ...]) -> tuple[ValidationWarning, ...]:
    if not excluded_ids:
        return ()
    return (
        ValidationWarning(
            code=ValidationWarningCode.MISSING_FAILED_EXCLUDED,
            message="Missing/failed computations were excluded from ranking analysis.",
            affected_parent_ids=excluded_ids,
            details={"excluded_count": len(excluded_ids)},
        ),
    )


def _validated_input(value: ValidationInput) -> ValidationInput:
    if not isinstance(value, ValidationInput):
        raise EnrichmentInputError("input_data must be a ValidationInput.")
    return ValidationInput.model_validate(value.model_dump(mode="json"))


def _strict_real(value: object, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{field_name} must be a JSON number, not a coerced value.")
    normalized = float(value)
    if not math.isfinite(normalized):
        raise ValueError(f"{field_name} must be finite.")
    return normalized


def _strict_integer(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer, not a coerced value.")
    return value


__all__ = [
    "DEFAULT_ENRICHMENT_FRACTIONS",
    "EnrichmentEntry",
    "EnrichmentInputError",
    "EnrichmentResult",
    "calculate_enrichment",
    "rank_validation_input",
]
