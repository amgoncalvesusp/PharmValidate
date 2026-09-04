from __future__ import annotations

from collections.abc import Mapping, Sequence
from itertools import combinations
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from pharmvalidate.domain.validation import RevalidatedFrozenModel, ValidationInput

from .delong import auc_confidence_interval, paired_delong_test
from .enrichment import _strict_integer, _strict_real

COMPARISON_SCHEMA_VERSION = "1"
COMPARISON_ALGORITHM_VERSION = "paired-delong-multiple-testing-v1"
type MultipleTestingCorrection = Literal["holm", "benjamini-hochberg"]


class ModelComparisonAlignmentError(ValueError):
    """Raised when model rows cannot be paired without ambiguity."""


class ModelPerformanceRow(RevalidatedFrozenModel):
    model_name: str
    input_data: ValidationInput
    confidence_level: float = Field(gt=0, lt=1)
    roc_auc: float = Field(ge=0, le=1)
    roc_auc_ci_lower: float = Field(ge=0, le=1)
    roc_auc_ci_upper: float = Field(ge=0, le=1)

    @field_validator("model_name")
    @classmethod
    def _nonblank_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Model names must not be blank.")
        return normalized

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator(
        "confidence_level",
        "roc_auc",
        "roc_auc_ci_lower",
        "roc_auc_ci_upper",
        mode="before",
    )
    @classmethod
    def _strict_floats(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @model_validator(mode="after")
    def _validate_derivation(self) -> ModelPerformanceRow:
        interval = auc_confidence_interval(self.input_data, self.confidence_level)
        expected = (interval.auc, interval.lower_ci, interval.upper_ci)
        actual = (self.roc_auc, self.roc_auc_ci_lower, self.roc_auc_ci_upper)
        if actual != expected:
            raise ValueError("Model performance row must match derived DeLong evidence.")
        return self


class PairwiseModelComparison(RevalidatedFrozenModel):
    first_input: ValidationInput
    second_input: ValidationInput
    first_model: str
    second_model: str
    confidence_level: float = Field(gt=0, lt=1)
    correction: MultipleTestingCorrection
    family_index: int = Field(ge=0)
    raw_p_value: float = Field(ge=0, le=1)
    adjusted_p_value: float = Field(ge=0, le=1)
    auc_difference: float = Field(ge=-1, le=1)

    @field_validator("first_input", "second_input", mode="before")
    @classmethod
    def _revalidate_inputs(cls, value: object) -> ValidationInput:
        return _validate_input(value)

    @field_validator(
        "confidence_level", "raw_p_value", "adjusted_p_value", "auc_difference", mode="before"
    )
    @classmethod
    def _strict_floats(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("family_index", mode="before")
    @classmethod
    def _strict_index(cls, value: object) -> int:
        return _strict_integer(value, field_name="family_index")

    @model_validator(mode="after")
    def _validate_derivation(self) -> PairwiseModelComparison:
        result = paired_delong_test(
            self.first_input,
            self.second_input,
            self.confidence_level,
        )
        if (self.raw_p_value, self.auc_difference) != (
            result.p_value,
            result.auc_difference,
        ):
            raise ValueError("Pairwise comparison must match derived paired-model evidence.")
        return self


class ModelComparisonResult(RevalidatedFrozenModel):
    model_inputs: dict[str, ValidationInput]
    confidence_level: float = Field(gt=0, lt=1)
    correction: MultipleTestingCorrection
    rows: tuple[ModelPerformanceRow, ...]
    pairwise: tuple[PairwiseModelComparison, ...]
    algorithm_version: Literal["paired-delong-multiple-testing-v1"]
    schema_version: Literal["1"]

    @field_validator("model_inputs", mode="before")
    @classmethod
    def _revalidate_inputs(cls, value: object) -> dict[str, ValidationInput]:
        return _validate_model_mapping(value)

    @field_validator("confidence_level", mode="before")
    @classmethod
    def _strict_confidence(cls, value: object) -> float:
        return _validate_confidence(value)

    @field_validator("rows", mode="before")
    @classmethod
    def _revalidate_rows(cls, value: object) -> tuple[ModelPerformanceRow, ...]:
        return _revalidate_sequence(value, ModelPerformanceRow, "rows")

    @field_validator("pairwise", mode="before")
    @classmethod
    def _revalidate_pairwise(cls, value: object) -> tuple[PairwiseModelComparison, ...]:
        return _revalidate_sequence(value, PairwiseModelComparison, "pairwise")

    @model_validator(mode="after")
    def _validate_derivation(self) -> ModelComparisonResult:
        expected_rows, expected_pairs = _derive_comparison(
            self.model_inputs, self.confidence_level, self.correction
        )
        if self.rows != expected_rows or self.pairwise != expected_pairs:
            raise ValueError("Model comparison outputs must match derived aligned-model evidence.")
        return self


def compare_models(
    model_inputs: Mapping[str, ValidationInput],
    *,
    correction: MultipleTestingCorrection = "benjamini-hochberg",
    confidence_level: float = 0.95,
) -> ModelComparisonResult:
    """Compare aligned pharmacophore models with paired DeLong tests."""

    validated = _validate_model_mapping(model_inputs)
    normalized_correction = _validate_correction(correction)
    confidence = _validate_confidence(confidence_level)
    rows, pairwise = _derive_comparison(validated, confidence, normalized_correction)
    return ModelComparisonResult.model_validate(
        {
            "model_inputs": _dump_model_inputs(validated),
            "confidence_level": confidence,
            "correction": normalized_correction,
            "rows": [row.model_dump(mode="json") for row in rows],
            "pairwise": [pair.model_dump(mode="json") for pair in pairwise],
            "algorithm_version": COMPARISON_ALGORITHM_VERSION,
            "schema_version": COMPARISON_SCHEMA_VERSION,
        }
    )


def _derive_comparison(
    model_inputs: dict[str, ValidationInput],
    confidence: float,
    correction: MultipleTestingCorrection,
) -> tuple[tuple[ModelPerformanceRow, ...], tuple[PairwiseModelComparison, ...]]:
    validated = _validate_model_mapping(model_inputs)
    rows = tuple(_performance_row(name, data, confidence) for name, data in validated.items())
    raw_pairs = _raw_pairwise(validated, confidence)
    adjusted = _adjust_p_values([pair[2] for pair in raw_pairs], correction)
    pairs = tuple(
        _pairwise_row(validated, confidence, correction, index, raw, adjusted[index])
        for index, raw in enumerate(raw_pairs)
    )
    return rows, pairs


def _performance_row(
    name: str, input_data: ValidationInput, confidence: float
) -> ModelPerformanceRow:
    interval = auc_confidence_interval(input_data, confidence)
    return ModelPerformanceRow(
        model_name=name,
        input_data=input_data,
        confidence_level=confidence,
        roc_auc=interval.auc,
        roc_auc_ci_lower=interval.lower_ci,
        roc_auc_ci_upper=interval.upper_ci,
    )


def _raw_pairwise(
    model_inputs: dict[str, ValidationInput], confidence: float
) -> tuple[tuple[str, str, float, float], ...]:
    validated = _validate_model_mapping(model_inputs)
    raw: list[tuple[str, str, float, float]] = []
    for first, second in combinations(validated, 2):
        result = paired_delong_test(validated[first], validated[second], confidence)
        raw.append((first, second, result.p_value, result.auc_difference))
    return tuple(raw)


def _pairwise_row(
    model_inputs: dict[str, ValidationInput],
    confidence: float,
    correction: MultipleTestingCorrection,
    index: int,
    raw: tuple[str, str, float, float],
    adjusted: float,
) -> PairwiseModelComparison:
    first, second, p_value, difference = raw
    return PairwiseModelComparison(
        first_input=model_inputs[first],
        second_input=model_inputs[second],
        first_model=first,
        second_model=second,
        confidence_level=confidence,
        correction=correction,
        family_index=index,
        raw_p_value=p_value,
        adjusted_p_value=adjusted,
        auc_difference=difference,
    )


def _validate_model_mapping(value: object) -> dict[str, ValidationInput]:
    if not isinstance(value, Mapping) or isinstance(value, str | bytes | bytearray):
        raise ModelComparisonAlignmentError("Model comparison inputs must be a mapping.")
    if len(value) < 2:
        raise ModelComparisonAlignmentError("Model comparison requires at least two models.")
    validated = {_validate_name(name): _validate_input(data) for name, data in value.items()}
    if len(validated) != len(value):
        raise ModelComparisonAlignmentError(
            "Model names must remain unique after surrounding whitespace is removed."
        )
    ordered = dict(sorted(validated.items()))
    _require_common_alignment(ordered)
    return ordered


def _require_common_alignment(model_inputs: dict[str, ValidationInput]) -> None:
    reference = next(iter(model_inputs.values()))
    reference_rows = _alignment_rows(reference)
    for input_data in tuple(model_inputs.values())[1:]:
        if input_data.score_direction is not reference.score_direction:
            raise ModelComparisonAlignmentError("Models must have aligned score directions.")
        if _alignment_rows(input_data) != reference_rows:
            raise ModelComparisonAlignmentError(
                "Models must be aligned by parent ID, experimental class, and result state."
            )


def _alignment_rows(input_data: ValidationInput) -> tuple[tuple[object, ...], ...]:
    return tuple(
        (sample.parent_molecule_id, sample.experimental_class, sample.result_state)
        for sample in input_data.samples
    )


def _adjust_p_values(
    values: Sequence[float], correction: MultipleTestingCorrection
) -> tuple[float, ...]:
    normalized = _validate_correction(correction)
    indexed = list(enumerate(values))
    if normalized == "holm":
        return _holm(indexed)
    return _benjamini_hochberg(indexed)


def _holm(indexed: list[tuple[int, float]]) -> tuple[float, ...]:
    ordered = sorted(indexed, key=lambda item: (item[1], item[0]))
    adjusted = [0.0] * len(ordered)
    running = 0.0
    for rank, (index, value) in enumerate(ordered):
        running = max(running, min(1.0, (len(ordered) - rank) * value))
        adjusted[index] = running
    return tuple(adjusted)


def _benjamini_hochberg(indexed: list[tuple[int, float]]) -> tuple[float, ...]:
    ordered = sorted(indexed, key=lambda item: (item[1], item[0]), reverse=True)
    adjusted = [0.0] * len(ordered)
    running = 1.0
    total = len(ordered)
    for reverse_rank, (index, value) in enumerate(ordered, start=1):
        rank = total - reverse_rank + 1
        running = min(running, min(1.0, value * total / rank))
        adjusted[index] = running
    return tuple(adjusted)


def _validate_correction(value: object) -> MultipleTestingCorrection:
    if value == "holm":
        return "holm"
    if value == "benjamini-hochberg":
        return "benjamini-hochberg"
    raise ValueError("correction must be 'holm' or 'benjamini-hochberg'.")


def _validate_confidence(value: object) -> float:
    confidence = _strict_real(value, field_name="confidence_level")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence_level must be strictly between zero and one.")
    return confidence


def _validate_name(value: object) -> str:
    if not isinstance(value, str):
        raise ModelComparisonAlignmentError("Model names must be strings.")
    normalized = value.strip()
    if not normalized:
        raise ModelComparisonAlignmentError("Model names must not be blank.")
    return normalized


def _validate_input(value: object) -> ValidationInput:
    payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
    try:
        return ValidationInput.model_validate(payload)
    except (TypeError, ValueError) as error:
        raise ModelComparisonAlignmentError(
            "Every model must provide a valid ValidationInput."
        ) from error


def _dump_model_inputs(value: dict[str, ValidationInput]) -> dict[str, object]:
    return {name: input_data.model_dump(mode="json") for name, input_data in value.items()}


def _revalidate_sequence(value: object, model_type: type, name: str) -> tuple:
    if not isinstance(value, list | tuple):
        raise ValueError(f"{name} must be a sequence.")
    return tuple(
        model_type.model_validate(
            item.model_dump(mode="json") if isinstance(item, model_type) else item
        )
        for item in value
    )


__all__ = [
    "ModelComparisonAlignmentError",
    "ModelComparisonResult",
    "ModelPerformanceRow",
    "PairwiseModelComparison",
    "compare_models",
]
