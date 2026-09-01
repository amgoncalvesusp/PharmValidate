from __future__ import annotations

import math
from collections.abc import Sequence
from enum import Enum
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.pharmacophore import ResultState
from pharmvalidate.domain.validation import (
    RevalidatedFrozenModel,
    ValidationInput,
    ValidationSample,
    ValidationWarning,
)

from .enrichment import (
    EnrichmentInputError,
    _missing_warnings,
    _strict_integer,
    _strict_real,
    _validated_input,
    rank_validation_input,
)
from .roc import InsufficientRankingDataError

PR_RESULT_SCHEMA_VERSION = "1"
PR_CURVE_METRIC_ID = "pharmvalidate.metric.pr_curve.v1"
AVERAGE_PRECISION_METRIC_ID = "pharmvalidate.metric.average_precision.v1"
PR_AUC_METRIC_ID = "pharmvalidate.metric.pr_auc_trapezoidal.v1"


class PrThresholdKind(str, Enum):
    SCORE = "score"
    COMPLETED_NO_HIT = "completed_no_hit"
    EMPTY_PREDICTION = "empty_prediction"


class PrPoint(RevalidatedFrozenModel):
    threshold: float | None
    threshold_kind: PrThresholdKind
    group_parent_ids: tuple[str, ...]
    tp: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    precision: float = Field(ge=0, le=1)
    recall: float = Field(ge=0, le=1)

    @field_validator("threshold", mode="before")
    @classmethod
    def _strict_threshold(cls, value: object) -> float | None:
        if value is None:
            return None
        return _strict_real(value, field_name="threshold")

    @field_validator("tp", "fp", "fn", mode="before")
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @field_validator("precision", "recall", mode="before")
    @classmethod
    def _strict_rates(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @model_validator(mode="after")
    def _validate_point(self) -> PrPoint:
        if self.threshold_kind is PrThresholdKind.SCORE:
            if self.threshold is None or not self.group_parent_ids:
                raise ValueError("A score PR point requires a threshold and source group.")
        elif self.threshold is not None:
            raise ValueError("A non-score PR point cannot expose a numeric threshold.")
        if self.threshold_kind is PrThresholdKind.EMPTY_PREDICTION and self.group_parent_ids:
            raise ValueError("The empty-prediction endpoint cannot contain parent IDs.")
        predicted_positive = self.tp + self.fp
        expected_precision = self.tp / predicted_positive if predicted_positive else 1.0
        positive_count = self.tp + self.fn
        if positive_count == 0:
            raise ValueError("PR points require at least one positive sample.")
        if self.precision != expected_precision or self.recall != self.tp / positive_count:
            raise ValueError("PR point rates must be derived from confusion counts.")
        return self


class PrResult(RevalidatedFrozenModel):
    input_data: ValidationInput
    points: tuple[PrPoint, ...]
    average_precision: float = Field(ge=0, le=1)
    pr_auc: float = Field(ge=0, le=1)
    included_sample_count: int = Field(ge=1)
    positive_count: int = Field(ge=1)
    negative_count: int = Field(ge=0)
    completed_no_hit_ids: tuple[str, ...]
    excluded_missing_failed_ids: tuple[str, ...]
    warnings: tuple[ValidationWarning, ...]
    average_precision_label: Literal["Average Precision"]
    pr_auc_label: Literal["PR-AUC"]
    metric_ids: tuple[str, str, str]
    schema_version: Literal["1"]

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator("points", mode="before")
    @classmethod
    def _revalidate_points(cls, value: object) -> tuple[PrPoint, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("PR points must be a sequence.")
        return tuple(
            PrPoint.model_validate(
                item.model_dump(mode="json") if isinstance(item, PrPoint) else item
            )
            for item in value
        )

    @field_validator("warnings", mode="before")
    @classmethod
    def _revalidate_warnings(cls, value: object) -> tuple[ValidationWarning, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("PR warnings must be a sequence.")
        return tuple(
            ValidationWarning.model_validate(
                item.model_dump(mode="json") if isinstance(item, ValidationWarning) else item
            )
            for item in value
        )

    @field_validator("average_precision", "pr_auc", mode="before")
    @classmethod
    def _strict_areas(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("included_sample_count", "positive_count", "negative_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @model_validator(mode="after")
    def _validate_derivation(self) -> PrResult:
        expected = _derive_pr_payload(self.input_data)
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"PR {field_name} must match derived input evidence.")
        return self


def run_pr_analysis(input_data: ValidationInput) -> PrResult:
    """Calculate parent-level PR points, AP, and trapezoidal PR-AUC."""

    validated = _validated_input(input_data)
    try:
        payload = _derive_pr_payload(validated)
    except EnrichmentInputError as error:
        raise InsufficientRankingDataError(str(error)) from error
    return PrResult.model_validate(
        {
            "input_data": validated.model_dump(mode="json"),
            "average_precision_label": "Average Precision",
            "pr_auc_label": "PR-AUC",
            "metric_ids": (
                PR_CURVE_METRIC_ID,
                AVERAGE_PRECISION_METRIC_ID,
                PR_AUC_METRIC_ID,
            ),
            "schema_version": PR_RESULT_SCHEMA_VERSION,
            **payload,
        }
    )


def _derive_pr_payload(input_data: ValidationInput) -> dict[str, object]:
    evidence = rank_validation_input(input_data)
    positives = sum(sample.experimental_class is DatasetClass.ACTIVE for sample in evidence.samples)
    if positives == 0:
        raise InsufficientRankingDataError("PR analysis requires at least one positive sample.")
    best_first_points = _best_first_points(evidence.samples, positives)
    return {
        "points": tuple(reversed(best_first_points)),
        "average_precision": _average_precision(best_first_points),
        "pr_auc": _trapezoidal_pr_auc(best_first_points),
        "included_sample_count": len(evidence.samples),
        "positive_count": positives,
        "negative_count": len(evidence.samples) - positives,
        "completed_no_hit_ids": evidence.completed_no_hit_ids,
        "excluded_missing_failed_ids": evidence.excluded_missing_failed_ids,
        "warnings": _missing_warnings(evidence.excluded_missing_failed_ids),
        "average_precision_label": "Average Precision",
        "pr_auc_label": "PR-AUC",
        "metric_ids": (
            PR_CURVE_METRIC_ID,
            AVERAGE_PRECISION_METRIC_ID,
            PR_AUC_METRIC_ID,
        ),
    }


def _best_first_points(
    ranked_samples: tuple[ValidationSample, ...],
    positive_count: int,
) -> tuple[PrPoint, ...]:
    points = [_make_point(None, PrThresholdKind.EMPTY_PREDICTION, (), 0, 0, positive_count)]
    tp = fp = 0
    for threshold, kind, group in _rank_groups(ranked_samples):
        tp += sum(sample.experimental_class is DatasetClass.ACTIVE for sample in group)
        fp += len(group) - sum(sample.experimental_class is DatasetClass.ACTIVE for sample in group)
        points.append(
            _make_point(
                threshold,
                kind,
                tuple(sample.parent_molecule_id for sample in group),
                tp,
                fp,
                positive_count - tp,
            )
        )
    return tuple(points)


def _rank_groups(
    ranked_samples: tuple[ValidationSample, ...],
) -> tuple[tuple[float | None, PrThresholdKind, tuple[ValidationSample, ...]], ...]:
    groups: list[tuple[float | None, PrThresholdKind, list[ValidationSample]]] = []
    for sample in ranked_samples:
        if sample.result_state is ResultState.NO_HIT:
            key = (None, PrThresholdKind.COMPLETED_NO_HIT)
        else:
            key = (sample.score, PrThresholdKind.SCORE)
        if not groups or groups[-1][:2] != key:
            groups.append((key[0], key[1], [sample]))
        else:
            groups[-1][2].append(sample)
    return tuple((threshold, kind, tuple(group)) for threshold, kind, group in groups)


def _make_point(
    threshold: float | None,
    kind: PrThresholdKind,
    group_parent_ids: tuple[str, ...],
    tp: int,
    fp: int,
    fn: int,
) -> PrPoint:
    predicted_positive = tp + fp
    return PrPoint(
        threshold=threshold,
        threshold_kind=kind,
        group_parent_ids=group_parent_ids,
        tp=tp,
        fp=fp,
        fn=fn,
        precision=tp / predicted_positive if predicted_positive else 1.0,
        recall=tp / (tp + fn),
    )


def _average_precision(points: Sequence[PrPoint]) -> float:
    return math.fsum(
        (current.recall - previous.recall) * current.precision
        for previous, current in zip(points, points[1:])
    )


def _trapezoidal_pr_auc(points: Sequence[PrPoint]) -> float:
    return math.fsum(
        (current.recall - previous.recall) * (current.precision + previous.precision) / 2
        for previous, current in zip(points, points[1:])
    )


__all__ = ["PrPoint", "PrResult", "PrThresholdKind", "run_pr_analysis"]
