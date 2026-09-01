from __future__ import annotations

import math
from decimal import Decimal, localcontext
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.validation import (
    RevalidatedFrozenModel,
    ValidationInput,
    ValidationWarning,
)

from .enrichment import (
    _missing_warnings,
    _strict_integer,
    _strict_real,
    _validated_input,
    rank_validation_input,
)

BEDROC_RESULT_SCHEMA_VERSION = "1"
BEDROC_METRIC_ID = "pharmvalidate.metric.bedroc.v1"
BEDROC_FORMULA_VERSION = "bedroc-v1"


class BedrocResult(RevalidatedFrozenModel):
    input_data: ValidationInput
    alpha: float
    value: float = Field(ge=0, le=1)
    active_ranks: tuple[int, ...]
    ranked_parent_ids: tuple[str, ...]
    database_size: int = Field(ge=1)
    total_active_count: int = Field(ge=0)
    completed_no_hit_ids: tuple[str, ...]
    excluded_missing_failed_ids: tuple[str, ...]
    warnings: tuple[ValidationWarning, ...]
    display_label: str
    metric_id: Literal["pharmvalidate.metric.bedroc.v1"]
    formula_version: Literal["bedroc-v1"]
    schema_version: Literal["1"]

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator("alpha", "value", mode="before")
    @classmethod
    def _strict_floats(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("database_size", "total_active_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @field_validator("active_ranks", mode="before")
    @classmethod
    def _strict_ranks(cls, value: object) -> tuple[int, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("active_ranks must be a sequence.")
        return tuple(_strict_integer(item, field_name="active rank") for item in value)

    @field_validator("warnings", mode="before")
    @classmethod
    def _revalidate_warnings(cls, value: object) -> tuple[ValidationWarning, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("BEDROC warnings must be a sequence.")
        return tuple(
            ValidationWarning.model_validate(
                item.model_dump(mode="json") if isinstance(item, ValidationWarning) else item
            )
            for item in value
        )

    @model_validator(mode="after")
    def _validate_derivation(self) -> BedrocResult:
        expected = _derive_bedroc_payload(self.input_data, self.alpha)
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"BEDROC {field_name} must match derived input evidence.")
        return self


def calculate_bedroc(input_data: ValidationInput, alpha: float) -> BedrocResult:
    """Calculate BEDROC from deterministic one-based parent-molecule ranks."""

    normalized_alpha = _validate_alpha(alpha)
    validated = _validated_input(input_data)
    payload = _derive_bedroc_payload(validated, normalized_alpha)
    return BedrocResult.model_validate(
        {
            "input_data": validated.model_dump(mode="json"),
            "alpha": normalized_alpha,
            "metric_id": BEDROC_METRIC_ID,
            "formula_version": BEDROC_FORMULA_VERSION,
            "schema_version": BEDROC_RESULT_SCHEMA_VERSION,
            **payload,
        }
    )


def _derive_bedroc_payload(input_data: ValidationInput, alpha: float) -> dict[str, object]:
    normalized_alpha = _validate_alpha(alpha)
    evidence = rank_validation_input(input_data)
    active_ranks = tuple(
        rank
        for rank, sample in enumerate(evidence.samples, start=1)
        if sample.experimental_class is DatasetClass.ACTIVE
    )
    database_size = len(evidence.samples)
    return {
        "value": _bedroc_from_ranks(database_size, active_ranks, normalized_alpha),
        "active_ranks": active_ranks,
        "ranked_parent_ids": tuple(sample.parent_molecule_id for sample in evidence.samples),
        "database_size": database_size,
        "total_active_count": len(active_ranks),
        "completed_no_hit_ids": evidence.completed_no_hit_ids,
        "excluded_missing_failed_ids": evidence.excluded_missing_failed_ids,
        "warnings": _missing_warnings(evidence.excluded_missing_failed_ids),
        "display_label": f"BEDROC (alpha={_display_number(normalized_alpha)})",
    }


def _bedroc_from_ranks(database_size: int, active_ranks: tuple[int, ...], alpha: float) -> float:
    active_count = len(active_ranks)
    if active_count == 0:
        return 0.0
    if active_count == database_size:
        return 1.0
    if _requires_decimal_normalization(database_size, active_count, alpha):
        return _bedroc_decimal(database_size, active_ranks, alpha)
    prevalence = active_count / database_size
    one_minus_exp_alpha = -math.expm1(-alpha)
    rank_scale = -math.expm1(-alpha / database_size)
    weighted_ranks = math.fsum(
        math.exp(-alpha * (rank - 1) / database_size) for rank in active_ranks
    )
    rie = rank_scale * weighted_ranks / (prevalence * one_minus_exp_alpha)
    rie_max = -math.expm1(-alpha * prevalence) / (prevalence * one_minus_exp_alpha)
    rie_min = rie_max * math.exp(-alpha * (1.0 - prevalence))
    value = (rie - rie_min) / (rie_max - rie_min)
    return min(1.0, max(0.0, value))


def _bedroc_decimal(database_size: int, active_ranks: tuple[int, ...], alpha: float) -> float:
    alpha_decimal = Decimal(str(alpha))
    decoy_count = database_size - len(active_ranks)
    with localcontext() as context:
        context.prec = 50
        normalization_gap = alpha_decimal * Decimal(decoy_count) / Decimal(database_size)
    precision = max(
        80,
        -alpha_decimal.adjusted() + 80,
        -normalization_gap.adjusted() + 80,
    )
    with localcontext() as context:
        context.prec = precision
        database = Decimal(database_size)
        active_count = Decimal(len(active_ranks))
        prevalence = active_count / database
        one_minus_exp_alpha = Decimal(1) - (-alpha_decimal).exp()
        rank_scale = Decimal(1) - (-alpha_decimal / database).exp()
        weighted_ranks = sum(
            (-alpha_decimal * Decimal(rank - 1) / database).exp() for rank in active_ranks
        )
        rie = rank_scale * weighted_ranks / (prevalence * one_minus_exp_alpha)
        rie_max = (Decimal(1) - (-alpha_decimal * prevalence).exp()) / (
            prevalence * one_minus_exp_alpha
        )
        rie_min = rie_max * (-alpha_decimal * (Decimal(1) - prevalence)).exp()
        value = (rie - rie_min) / (rie_max - rie_min)
    return min(1.0, max(0.0, float(value)))


def _requires_decimal_normalization(
    database_size: int,
    active_count: int,
    alpha: float,
) -> bool:
    decoy_fraction = (database_size - active_count) / database_size
    return alpha < 1e-4 or alpha * decoy_fraction < 1e-4


def _validate_alpha(value: object) -> float:
    try:
        alpha = _strict_real(value, field_name="alpha")
    except ValueError as error:
        raise ValueError("BEDROC alpha must be a finite JSON number greater than zero.") from error
    if alpha <= 0.0:
        raise ValueError("BEDROC alpha must be greater than zero.")
    return alpha


def _display_number(value: float) -> str:
    return format(value, ".15g")


__all__ = ["BedrocResult", "calculate_bedroc"]
