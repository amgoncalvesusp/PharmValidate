from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.pharmacophore import ResultState, ScoreDirection
from pharmvalidate.domain.validation import (
    RevalidatedFrozenModel,
    ValidationInput,
    ValidationSample,
)

from .enrichment import _strict_integer, _strict_real

DELONG_SCHEMA_VERSION = "1"
DELONG_METHOD_ID = "delong-structural-components-normal-ci-v1"
MISSING_INTERSECTION_POLICY = "intersection"


class DeLongInputError(ValueError):
    """Raised when source evidence cannot support a DeLong estimate."""


class InsufficientClassSizeError(DeLongInputError):
    """Raised when either class has fewer than two independent parents."""


class DeLongAlignmentError(DeLongInputError):
    """Raised when paired model evidence is not aligned."""


class DeLongDegenerateError(DeLongInputError):
    """Raised when a non-zero paired effect has exactly zero uncertainty."""


@dataclass(frozen=True, slots=True)
class _StructuralComponents:
    auc: float
    active_components: tuple[float, ...]
    decoy_components: tuple[float, ...]
    variance: float


class DeLongRocAucCiResult(RevalidatedFrozenModel):
    input_data: ValidationInput
    confidence_level: float = Field(gt=0, lt=1)
    auc: float = Field(ge=0, le=1)
    delong_variance: float = Field(ge=0)
    standard_error: float = Field(ge=0)
    lower_ci: float = Field(ge=0, le=1)
    upper_ci: float = Field(ge=0, le=1)
    positive_count: int = Field(ge=2)
    negative_count: int = Field(ge=2)
    included_parent_ids: tuple[str, ...]
    excluded_missing_failed_ids: tuple[str, ...]
    metric_id: str | None
    method_id: Literal["delong-structural-components-normal-ci-v1"]
    schema_version: Literal["1"]

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator(
        "confidence_level",
        "auc",
        "delong_variance",
        "standard_error",
        "lower_ci",
        "upper_ci",
        mode="before",
    )
    @classmethod
    def _strict_floats(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("positive_count", "negative_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @model_validator(mode="after")
    def _validate_derivation(self) -> DeLongRocAucCiResult:
        expected = _derive_single_payload(self.input_data, self.confidence_level)
        _require_derived_fields(self, expected, context="DeLong CI")
        return self


class DeLongPairwiseResult(RevalidatedFrozenModel):
    model_a_input: ValidationInput
    model_b_input: ValidationInput
    confidence_level: float = Field(gt=0, lt=1)
    first_auc: float = Field(ge=0, le=1)
    second_auc: float = Field(ge=0, le=1)
    first_variance: float = Field(ge=0)
    second_variance: float = Field(ge=0)
    covariance: float
    auc_difference: float = Field(ge=-1, le=1)
    difference_variance: float = Field(ge=0)
    standard_error: float = Field(ge=0)
    z_statistic: float
    p_value: float = Field(ge=0, le=1)
    lower_ci: float
    upper_ci: float
    positive_count: int = Field(ge=2)
    negative_count: int = Field(ge=2)
    included_parent_ids: tuple[str, ...]
    excluded_missing_failed_ids: tuple[str, ...]
    missing_policy: Literal["intersection"]
    method_id: Literal["delong-structural-components-normal-ci-v1"]
    schema_version: Literal["1"]

    @field_validator("model_a_input", "model_b_input", mode="before")
    @classmethod
    def _revalidate_inputs(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator(
        "confidence_level",
        "first_auc",
        "second_auc",
        "first_variance",
        "second_variance",
        "covariance",
        "auc_difference",
        "difference_variance",
        "standard_error",
        "z_statistic",
        "p_value",
        "lower_ci",
        "upper_ci",
        mode="before",
    )
    @classmethod
    def _strict_floats(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("positive_count", "negative_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @model_validator(mode="after")
    def _validate_derivation(self) -> DeLongPairwiseResult:
        expected = _derive_paired_payload(
            self.model_a_input,
            self.model_b_input,
            self.confidence_level,
            self.missing_policy,
        )
        _require_derived_fields(self, expected, context="paired DeLong")
        return self


def auc_confidence_interval(
    input_data: ValidationInput,
    confidence_level: float = 0.95,
) -> DeLongRocAucCiResult:
    """Estimate a tie-aware DeLong ROC-AUC normal CI at parent level."""

    validated = _validated_input(input_data)
    confidence = _validate_confidence(confidence_level)
    payload = _derive_single_payload(validated, confidence)
    return DeLongRocAucCiResult.model_validate(
        {
            "input_data": validated.model_dump(mode="json"),
            "confidence_level": confidence,
            "method_id": DELONG_METHOD_ID,
            "schema_version": DELONG_SCHEMA_VERSION,
            **payload,
        }
    )


def paired_delong_test(
    model_a_input: ValidationInput,
    model_b_input: ValidationInput,
    confidence_level: float = 0.95,
    *,
    missing_policy: Literal["intersection"] = MISSING_INTERSECTION_POLICY,
) -> DeLongPairwiseResult:
    """Compare aligned model A and B AUCs with paired DeLong covariance."""

    model_a = _validated_input(model_a_input)
    model_b = _validated_input(model_b_input)
    confidence = _validate_confidence(confidence_level)
    policy = _validate_missing_policy(missing_policy)
    payload = _derive_paired_payload(model_a, model_b, confidence, policy)
    return DeLongPairwiseResult.model_validate(
        {
            "model_a_input": model_a.model_dump(mode="json"),
            "model_b_input": model_b.model_dump(mode="json"),
            "confidence_level": confidence,
            "missing_policy": policy,
            "method_id": DELONG_METHOD_ID,
            "schema_version": DELONG_SCHEMA_VERSION,
            **payload,
        }
    )


def _derive_single_payload(input_data: ValidationInput, confidence: float) -> dict[str, object]:
    confidence = _validate_confidence(confidence)
    samples, excluded = _single_samples(input_data)
    components = _components(samples, input_data.score_direction)
    critical = _normal_critical(confidence)
    standard_error = math.sqrt(components.variance)
    return {
        "auc": components.auc,
        "delong_variance": components.variance,
        "standard_error": standard_error,
        "lower_ci": max(0.0, components.auc - critical * standard_error),
        "upper_ci": min(1.0, components.auc + critical * standard_error),
        "positive_count": len(components.active_components),
        "negative_count": len(components.decoy_components),
        "included_parent_ids": tuple(sample.parent_molecule_id for sample in samples),
        "excluded_missing_failed_ids": excluded,
        "metric_id": ("pharmvalidate.metric.roc_auc_ci95.v1" if confidence == 0.95 else None),
    }


def _derive_paired_payload(
    model_a: ValidationInput,
    model_b: ValidationInput,
    confidence: float,
    missing_policy: str,
) -> dict[str, object]:
    confidence = _validate_confidence(confidence)
    _validate_missing_policy(missing_policy)
    samples_a, samples_b, excluded = _aligned_samples(model_a, model_b)
    first = _components(samples_a, model_a.score_direction)
    second = _components(samples_b, model_b.score_direction)
    covariance = _paired_covariance(first, second)
    delta = first.auc - second.auc
    delta_variance = _nonnegative_variance(first.variance + second.variance - 2 * covariance)
    standard_error = math.sqrt(delta_variance)
    z_statistic, p_value = _paired_significance(delta, standard_error)
    critical = _normal_critical(confidence)
    return {
        "first_auc": first.auc,
        "second_auc": second.auc,
        "first_variance": first.variance,
        "second_variance": second.variance,
        "covariance": covariance,
        "auc_difference": delta,
        "difference_variance": delta_variance,
        "standard_error": standard_error,
        "z_statistic": z_statistic,
        "p_value": p_value,
        "lower_ci": delta - critical * standard_error,
        "upper_ci": delta + critical * standard_error,
        "positive_count": len(first.active_components),
        "negative_count": len(first.decoy_components),
        "included_parent_ids": tuple(sample.parent_molecule_id for sample in samples_a),
        "excluded_missing_failed_ids": excluded,
    }


def _single_samples(
    input_data: ValidationInput,
) -> tuple[tuple[ValidationSample, ...], tuple[str, ...]]:
    _reject_no_hits(input_data.samples)
    included = tuple(
        sample for sample in input_data.samples if sample.result_state is ResultState.VALID_SCORE
    )
    excluded = tuple(
        sample.parent_molecule_id
        for sample in input_data.samples
        if sample.result_state is ResultState.MISSING_FAILED
    )
    _validate_class_sizes(included)
    return included, excluded


def _aligned_samples(
    model_a: ValidationInput,
    model_b: ValidationInput,
) -> tuple[tuple[ValidationSample, ...], tuple[ValidationSample, ...], tuple[str, ...]]:
    if model_a.score_direction is not model_b.score_direction:
        raise DeLongAlignmentError("Paired DeLong models must use the same score direction.")
    by_a = {sample.parent_molecule_id: sample for sample in model_a.samples}
    by_b = {sample.parent_molecule_id: sample for sample in model_b.samples}
    if by_a.keys() != by_b.keys():
        raise DeLongAlignmentError(
            "Paired DeLong models must be aligned to identical parent molecule IDs."
        )
    _validate_aligned_classes(by_a, by_b)
    _reject_no_hits(tuple(by_a.values()) + tuple(by_b.values()))
    included_ids = tuple(
        parent_id
        for parent_id in sorted(by_a)
        if by_a[parent_id].result_state is ResultState.VALID_SCORE
        and by_b[parent_id].result_state is ResultState.VALID_SCORE
    )
    excluded = tuple(parent_id for parent_id in sorted(by_a) if parent_id not in included_ids)
    samples_a = tuple(by_a[parent_id] for parent_id in included_ids)
    samples_b = tuple(by_b[parent_id] for parent_id in included_ids)
    _validate_class_sizes(samples_a)
    return samples_a, samples_b, excluded


def _components(
    samples: Sequence[ValidationSample],
    direction: ScoreDirection,
) -> _StructuralComponents:
    active_scores = tuple(_oriented_score(item, direction) for item in samples if _is_active(item))
    decoy_scores = tuple(
        _oriented_score(item, direction) for item in samples if not _is_active(item)
    )
    ordered_actives = tuple(sorted(active_scores))
    ordered_decoys = tuple(sorted(decoy_scores))
    active_components = tuple(_better_fraction(active, ordered_decoys) for active in active_scores)
    decoy_components = tuple(_worse_fraction(decoy, ordered_actives) for decoy in decoy_scores)
    auc = math.fsum(active_components) / len(active_components)
    variance = _sample_variance(active_components) / len(active_components)
    variance += _sample_variance(decoy_components) / len(decoy_components)
    return _StructuralComponents(auc, active_components, decoy_components, variance)


def _paired_covariance(
    first: _StructuralComponents,
    second: _StructuralComponents,
) -> float:
    active_count = len(first.active_components)
    decoy_count = len(first.decoy_components)
    active = _sample_covariance(first.active_components, second.active_components) / active_count
    decoy = _sample_covariance(first.decoy_components, second.decoy_components) / decoy_count
    return active + decoy


def _sample_variance(values: Sequence[float]) -> float:
    mean = math.fsum(values) / len(values)
    return math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1)


def _sample_covariance(first: Sequence[float], second: Sequence[float]) -> float:
    first_mean = math.fsum(first) / len(first)
    second_mean = math.fsum(second) / len(second)
    return math.fsum(
        (left - first_mean) * (right - second_mean)
        for left, right in zip(first, second, strict=True)
    ) / (len(first) - 1)


def _better_fraction(value: float, ordered_opposite: Sequence[float]) -> float:
    left = bisect_left(ordered_opposite, value)
    right = bisect_right(ordered_opposite, value)
    return (left + 0.5 * (right - left)) / len(ordered_opposite)


def _worse_fraction(value: float, ordered_opposite: Sequence[float]) -> float:
    left = bisect_left(ordered_opposite, value)
    right = bisect_right(ordered_opposite, value)
    better = len(ordered_opposite) - right
    return (better + 0.5 * (right - left)) / len(ordered_opposite)


def _oriented_score(sample: ValidationSample, direction: ScoreDirection) -> float:
    score = _required_score(sample)
    return score if direction is ScoreDirection.HIGHER_IS_BETTER else -score


def _paired_significance(delta: float, standard_error: float) -> tuple[float, float]:
    if standard_error == 0.0:
        if delta != 0.0:
            raise DeLongDegenerateError(
                "Paired DeLong has zero variance for a non-zero AUC difference."
            )
        return 0.0, 1.0
    z_statistic = delta / standard_error
    p_value = 2.0 * NormalDist().cdf(-abs(z_statistic))
    return z_statistic, p_value


def _validate_class_sizes(samples: Sequence[ValidationSample]) -> None:
    active_count = sum(_is_active(sample) for sample in samples)
    decoy_count = len(samples) - active_count
    if active_count < 2 or decoy_count < 2:
        raise InsufficientClassSizeError(
            "DeLong variance requires at least two active and two decoy parent molecules."
        )


def _validate_aligned_classes(
    by_a: dict[str, ValidationSample],
    by_b: dict[str, ValidationSample],
) -> None:
    mismatches = tuple(
        parent_id
        for parent_id in sorted(by_a)
        if by_a[parent_id].experimental_class is not by_b[parent_id].experimental_class
    )
    if mismatches:
        raise DeLongAlignmentError("Paired DeLong experimental classes must align by parent ID.")


def _reject_no_hits(samples: Sequence[ValidationSample]) -> None:
    if any(sample.result_state is ResultState.NO_HIT for sample in samples):
        raise DeLongInputError(
            "DeLong requires continuous scores and blocks completed no-hit observations; "
            "no sentinel score is assigned."
        )


def _required_score(sample: ValidationSample) -> float:
    if sample.score is None:
        raise DeLongInputError("Included DeLong samples require finite continuous scores.")
    return sample.score


def _is_active(sample: ValidationSample) -> bool:
    return sample.experimental_class is DatasetClass.ACTIVE


def _validate_confidence(value: object) -> float:
    try:
        confidence = _strict_real(value, field_name="confidence_level")
    except ValueError as error:
        raise DeLongInputError(str(error)) from error
    if not 0.0 < confidence < 1.0:
        raise DeLongInputError("confidence_level must be strictly between zero and one.")
    return confidence


def _validate_missing_policy(value: object) -> Literal["intersection"]:
    if value != MISSING_INTERSECTION_POLICY:
        raise DeLongInputError("missing_policy must be the explicit 'intersection' policy.")
    return MISSING_INTERSECTION_POLICY


def _validated_input(value: object) -> ValidationInput:
    if not isinstance(value, ValidationInput):
        raise DeLongInputError("DeLong input_data must be a ValidationInput.")
    return ValidationInput.model_validate(value.model_dump(mode="json"))


def _normal_critical(confidence: float) -> float:
    return NormalDist().inv_cdf((1.0 + confidence) / 2.0)


def _nonnegative_variance(value: float) -> float:
    if value >= 0.0:
        return value
    if value >= -1e-15:
        return 0.0
    raise RuntimeError("DeLong covariance produced a negative paired variance.")


def _require_derived_fields(
    model: DeLongRocAucCiResult | DeLongPairwiseResult,
    expected: dict[str, object],
    *,
    context: str,
) -> None:
    for field_name, expected_value in expected.items():
        if getattr(model, field_name) != expected_value:
            raise ValueError(f"{context} {field_name} must match derived input evidence.")


__all__ = [
    "DeLongRocAucCiResult",
    "DeLongAlignmentError",
    "DeLongDegenerateError",
    "DeLongInputError",
    "InsufficientClassSizeError",
    "DeLongPairwiseResult",
    "auc_confidence_interval",
    "paired_delong_test",
]
