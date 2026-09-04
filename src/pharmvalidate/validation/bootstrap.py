from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from statistics import median
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.pharmacophore import ResultState, ScoreDirection
from pharmvalidate.domain.validation import (
    RevalidatedFrozenModel,
    ValidationInput,
    ValidationSample,
)

from .bedroc import _bedroc_from_ranks
from .enrichment import _strict_integer, _strict_real

BOOTSTRAP_SCHEMA_VERSION = "1"
BOOTSTRAP_ALGORITHM_VERSION = "stratified-parent-bootstrap-v1"
DEFAULT_BOOTSTRAP_REPLICATES = 2000
DEFAULT_CONFIDENCE_LEVEL = 0.95
DEFAULT_BEDROC_ALPHA = 20.0


class BootstrapInputError(ValueError):
    """Raised when bootstrap configuration or evidence is invalid."""


class BootstrapMetric(str, Enum):
    ROC_AUC = "roc_auc"
    EF_1_PERCENT = "ef_1_percent"
    EF_5_PERCENT = "ef_5_percent"
    BEDROC = "bedroc"
    AVERAGE_PRECISION = "average_precision"
    PR_AUC = "pr_auc"


DEFAULT_BOOTSTRAP_METRICS = (
    BootstrapMetric.ROC_AUC,
    BootstrapMetric.AVERAGE_PRECISION,
    BootstrapMetric.EF_1_PERCENT,
    BootstrapMetric.EF_5_PERCENT,
    BootstrapMetric.BEDROC,
)


_DISPLAY_LABELS = {
    BootstrapMetric.ROC_AUC: "ROC-AUC",
    BootstrapMetric.EF_1_PERCENT: "EF1%",
    BootstrapMetric.EF_5_PERCENT: "EF5%",
    BootstrapMetric.AVERAGE_PRECISION: "Average Precision",
    BootstrapMetric.PR_AUC: "PR-AUC",
}

_METRIC_IDS = {
    BootstrapMetric.ROC_AUC: "pharmvalidate.metric.roc_auc.v1",
    BootstrapMetric.EF_1_PERCENT: "pharmvalidate.metric.ef_1_percent.v1",
    BootstrapMetric.EF_5_PERCENT: "pharmvalidate.metric.ef_5_percent.v1",
    BootstrapMetric.BEDROC: "pharmvalidate.metric.bedroc.v1",
    BootstrapMetric.AVERAGE_PRECISION: "pharmvalidate.metric.average_precision.v1",
    BootstrapMetric.PR_AUC: "pharmvalidate.metric.pr_auc_trapezoidal.v1",
}


@dataclass(frozen=True, slots=True)
class _BootstrapRow:
    bootstrap_id: str
    source_parent_id: str
    draw_index: int
    experimental_class: DatasetClass
    result_state: ResultState
    score: float | None


class _ExpectedMetricFailure(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class BootstrapFailureReason(RevalidatedFrozenModel):
    code: str
    message: str
    count: int = Field(ge=1)

    @field_validator("code", "message")
    @classmethod
    def _nonblank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Bootstrap failure fields must not be blank.")
        return normalized

    @field_validator("count", mode="before")
    @classmethod
    def _strict_count(cls, value: object) -> int:
        return _strict_integer(value, field_name="count")


class BootstrapMetricSummary(RevalidatedFrozenModel):
    metric: BootstrapMetric
    metric_id: str
    display_label: str
    values: tuple[float, ...]
    median: float | None
    lower_ci: float | None
    upper_ci: float | None
    confidence_level: float = Field(gt=0, lt=1)
    replicates: int = Field(ge=1)
    successful_replicates: int = Field(ge=0)
    failed_replicates: int = Field(ge=0)
    failure_reasons: tuple[BootstrapFailureReason, ...]

    @field_validator("values", mode="before")
    @classmethod
    def _strict_distribution(cls, value: object) -> tuple[float, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("Bootstrap distribution must be a sequence.")
        return tuple(_strict_real(item, field_name="distribution value") for item in value)

    @field_validator("median", "lower_ci", "upper_ci", "confidence_level", mode="before")
    @classmethod
    def _strict_optional_metrics(cls, value: object, info: ValidationInfo) -> float | None:
        if value is None:
            return None
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("replicates", "successful_replicates", "failed_replicates", mode="before")
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @field_validator("failure_reasons", mode="before")
    @classmethod
    def _revalidate_reasons(cls, value: object) -> tuple[BootstrapFailureReason, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("failure_reasons must be a sequence.")
        return tuple(
            BootstrapFailureReason.model_validate(
                item.model_dump(mode="json") if isinstance(item, BootstrapFailureReason) else item
            )
            for item in value
        )

    @model_validator(mode="after")
    def _validate_summary(self) -> BootstrapMetricSummary:
        if self.metric_id != _METRIC_IDS[self.metric]:
            raise ValueError("Bootstrap metric_id must match the requested metric.")
        if len(self.values) != self.successful_replicates:
            raise ValueError("derived successful replicate count must match the values length.")
        if self.successful_replicates + self.failed_replicates != self.replicates:
            raise ValueError("derived bootstrap replicate counts must match the configured total.")
        if sum(reason.count for reason in self.failure_reasons) != self.failed_replicates:
            raise ValueError("derived bootstrap failure reasons must sum to failed_replicates.")
        expected = _summary_statistics(self.values, self.confidence_level)
        if (self.median, self.lower_ci, self.upper_ci) != expected:
            raise ValueError("Bootstrap summary statistics must match derived replicate values.")
        return self


class BootstrapMetricsResult(RevalidatedFrozenModel):
    input_data: ValidationInput
    requested_metrics: tuple[BootstrapMetric, ...]
    replicates: int = Field(ge=1)
    confidence_level: float = Field(gt=0, lt=1)
    seed: int = Field(ge=0)
    bedroc_alpha: float = Field(gt=0)
    active_stratum_size: int = Field(ge=1)
    decoy_stratum_size: int = Field(ge=1)
    excluded_missing_failed_ids: tuple[str, ...]
    metric_summaries: tuple[BootstrapMetricSummary, ...]
    sampling_method: Literal["stratified_by_experimental_class_with_replacement"]
    percentile_method: Literal["linear_type_7"]
    algorithm_version: Literal["stratified-parent-bootstrap-v1"]
    schema_version: Literal["1"]

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator("requested_metrics", mode="before")
    @classmethod
    def _revalidate_metrics(cls, value: object) -> tuple[BootstrapMetric, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("requested_metrics must be a sequence.")
        return tuple(BootstrapMetric(item) for item in value)

    @field_validator(
        "replicates", "seed", "active_stratum_size", "decoy_stratum_size", mode="before"
    )
    @classmethod
    def _strict_integers(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @field_validator("confidence_level", "bedroc_alpha", mode="before")
    @classmethod
    def _strict_floats(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("metric_summaries", mode="before")
    @classmethod
    def _revalidate_summaries(cls, value: object) -> tuple[BootstrapMetricSummary, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("metric_summaries must be a sequence.")
        return tuple(
            BootstrapMetricSummary.model_validate(
                item.model_dump(mode="json") if isinstance(item, BootstrapMetricSummary) else item
            )
            for item in value
        )

    @model_validator(mode="after")
    def _validate_derivation(self) -> BootstrapMetricsResult:
        expected = _derive_bootstrap_payload(
            self.input_data,
            self.requested_metrics,
            self.replicates,
            self.confidence_level,
            self.seed,
            self.bedroc_alpha,
        )
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"Bootstrap {field_name} must match derived input evidence.")
        return self


def bootstrap_metrics(
    input_data: ValidationInput,
    *,
    seed: int = 0,
    replicates: int = DEFAULT_BOOTSTRAP_REPLICATES,
    confidence_level: float = DEFAULT_CONFIDENCE_LEVEL,
    metrics: Sequence[BootstrapMetric] = DEFAULT_BOOTSTRAP_METRICS,
    bedroc_alpha: float = DEFAULT_BEDROC_ALPHA,
) -> BootstrapMetricsResult:
    """Run deterministic parent-level, class-stratified percentile bootstrap."""

    validated = _validated_input(input_data)
    normalized_metrics = _normalize_metrics(metrics)
    count = _validate_replicates(replicates)
    confidence = _validate_confidence(confidence_level)
    normalized_seed = _validate_seed(seed)
    alpha = _validate_alpha(bedroc_alpha)
    payload = _derive_bootstrap_payload(
        validated, normalized_metrics, count, confidence, normalized_seed, alpha
    )
    return BootstrapMetricsResult.model_validate(
        {
            "input_data": validated.model_dump(mode="json"),
            "requested_metrics": normalized_metrics,
            "replicates": count,
            "confidence_level": confidence,
            "seed": normalized_seed,
            "bedroc_alpha": alpha,
            "sampling_method": "stratified_by_experimental_class_with_replacement",
            "percentile_method": "linear_type_7",
            "algorithm_version": BOOTSTRAP_ALGORITHM_VERSION,
            "schema_version": BOOTSTRAP_SCHEMA_VERSION,
            **payload,
        }
    )


def _derive_bootstrap_payload(
    input_data: ValidationInput,
    metrics: tuple[BootstrapMetric, ...],
    replicates: int,
    confidence: float,
    seed: int,
    bedroc_alpha: float,
) -> dict[str, object]:
    metrics = _normalize_metrics(metrics)
    replicates = _validate_replicates(replicates)
    confidence = _validate_confidence(confidence)
    seed = _validate_seed(seed)
    bedroc_alpha = _validate_alpha(bedroc_alpha)
    actives, decoys, excluded = _bootstrap_strata(input_data)
    distributions = {metric: [] for metric in metrics}
    failures: dict[BootstrapMetric, list[_ExpectedMetricFailure]] = {
        metric: [] for metric in metrics
    }
    generator = random.Random(seed)
    for replicate_index in range(replicates):
        rows = _sample_rows(generator, actives, decoys, replicate_index)
        _evaluate_replicate(
            rows, input_data.score_direction, metrics, bedroc_alpha, distributions, failures
        )
    summaries = tuple(
        _build_summary(metric, distributions[metric], failures[metric], confidence, bedroc_alpha)
        for metric in metrics
    )
    return {
        "active_stratum_size": len(actives),
        "decoy_stratum_size": len(decoys),
        "excluded_missing_failed_ids": excluded,
        "metric_summaries": summaries,
    }


def _bootstrap_strata(
    input_data: ValidationInput,
) -> tuple[tuple[ValidationSample, ...], tuple[ValidationSample, ...], tuple[str, ...]]:
    included = tuple(
        sample
        for sample in input_data.samples
        if sample.result_state is not ResultState.MISSING_FAILED
    )
    actives = tuple(
        sample for sample in included if sample.experimental_class is DatasetClass.ACTIVE
    )
    decoys = tuple(sample for sample in included if sample.experimental_class is DatasetClass.DECOY)
    excluded = tuple(
        sample.parent_molecule_id
        for sample in input_data.samples
        if sample.result_state is ResultState.MISSING_FAILED
    )
    if not actives or not decoys:
        raise BootstrapInputError("Bootstrap requires non-empty active and decoy strata.")
    return actives, decoys, excluded


def _sample_rows(
    generator: random.Random,
    actives: tuple[ValidationSample, ...],
    decoys: tuple[ValidationSample, ...],
    replicate_index: int,
) -> tuple[_BootstrapRow, ...]:
    sampled_actives = generator.choices(actives, k=len(actives))
    sampled_decoys = generator.choices(decoys, k=len(decoys))
    selected = tuple(sampled_actives) + tuple(sampled_decoys)
    return tuple(
        _BootstrapRow(
            bootstrap_id=f"{sample.parent_molecule_id}::r{replicate_index}::d{draw_index}",
            source_parent_id=sample.parent_molecule_id,
            draw_index=draw_index,
            experimental_class=sample.experimental_class,
            result_state=sample.result_state,
            score=sample.score,
        )
        for draw_index, sample in enumerate(selected)
    )


def _evaluate_replicate(
    rows: tuple[_BootstrapRow, ...],
    direction: ScoreDirection,
    metrics: tuple[BootstrapMetric, ...],
    bedroc_alpha: float,
    distributions: dict[BootstrapMetric, list[float]],
    failures: dict[BootstrapMetric, list[_ExpectedMetricFailure]],
) -> None:
    for metric in metrics:
        try:
            value = _calculate_metric(metric, rows, direction, bedroc_alpha)
        except _ExpectedMetricFailure as error:
            failures[metric].append(error)
        else:
            distributions[metric].append(value)


def _calculate_metric(
    metric: BootstrapMetric,
    rows: tuple[_BootstrapRow, ...],
    direction: ScoreDirection,
    bedroc_alpha: float,
) -> float:
    if metric is BootstrapMetric.ROC_AUC:
        return _bootstrap_auc(rows, direction)
    ranked = _rank_rows(rows, direction)
    if metric is BootstrapMetric.EF_1_PERCENT:
        return _enrichment_factor(ranked, 0.01)
    if metric is BootstrapMetric.EF_5_PERCENT:
        return _enrichment_factor(ranked, 0.05)
    if metric is BootstrapMetric.BEDROC:
        ranks = tuple(index for index, row in enumerate(ranked, 1) if _is_active(row))
        return _bedroc_from_ranks(len(ranked), ranks, bedroc_alpha)
    if metric is BootstrapMetric.AVERAGE_PRECISION:
        return _average_precision(rows, direction)
    if metric is BootstrapMetric.PR_AUC:
        return _pr_auc(rows, direction)
    raise RuntimeError(f"Unsupported bootstrap metric: {metric!r}")


def _bootstrap_auc(rows: tuple[_BootstrapRow, ...], direction: ScoreDirection) -> float:
    if any(row.result_state is ResultState.NO_HIT for row in rows):
        raise _ExpectedMetricFailure(
            "completed_no_hit_unsupported",
            "ROC-AUC bootstrap blocks completed no-hit observations without sentinel scores.",
        )
    actives = tuple(_required_score(row) for row in rows if _is_active(row))
    decoys = tuple(_required_score(row) for row in rows if not _is_active(row))
    comparisons = (_phi(active, decoy, direction) for active in actives for decoy in decoys)
    return math.fsum(comparisons) / (len(actives) * len(decoys))


def _rank_rows(
    rows: tuple[_BootstrapRow, ...],
    direction: ScoreDirection,
) -> tuple[_BootstrapRow, ...]:
    valid = [row for row in rows if row.result_state is ResultState.VALID_SCORE]
    no_hits = sorted(
        (row for row in rows if row.result_state is ResultState.NO_HIT),
        key=lambda row: (row.source_parent_id, row.draw_index),
    )
    valid.sort(key=lambda row: _ranking_key(row, direction))
    return tuple([*valid, *no_hits])


def _ranking_key(row: _BootstrapRow, direction: ScoreDirection) -> tuple[float, str, int]:
    score = _required_score(row)
    directional_score = -score if direction is ScoreDirection.HIGHER_IS_BETTER else score
    return directional_score, row.source_parent_id, row.draw_index


def _enrichment_factor(rows: tuple[_BootstrapRow, ...], fraction: float) -> float:
    active_count = sum(_is_active(row) for row in rows)
    top_count = max(1, math.ceil(fraction * len(rows)))
    top_actives = sum(_is_active(row) for row in rows[:top_count])
    return (top_actives / top_count) / (active_count / len(rows))


def _average_precision(rows: tuple[_BootstrapRow, ...], direction: ScoreDirection) -> float:
    points = _pr_points(rows, direction)
    return math.fsum(
        (recall - previous_recall) * precision
        for (previous_recall, _), (recall, precision) in zip(points, points[1:])
    )


def _pr_auc(rows: tuple[_BootstrapRow, ...], direction: ScoreDirection) -> float:
    points = _pr_points(rows, direction)
    return math.fsum(
        (recall - previous_recall) * (precision + previous_precision) / 2
        for (previous_recall, previous_precision), (recall, precision) in zip(points, points[1:])
    )


def _pr_points(
    rows: tuple[_BootstrapRow, ...], direction: ScoreDirection
) -> tuple[tuple[float, float], ...]:
    ranked = _rank_rows(rows, direction)
    total_actives = sum(_is_active(row) for row in ranked)
    points = [(0.0, 1.0)]
    tp = fp = 0
    for group in _rank_groups(ranked):
        group_actives = sum(_is_active(row) for row in group)
        tp += group_actives
        fp += len(group) - group_actives
        points.append((tp / total_actives, tp / (tp + fp)))
    return tuple(points)


def _rank_groups(rows: tuple[_BootstrapRow, ...]) -> tuple[tuple[_BootstrapRow, ...], ...]:
    groups: list[list[_BootstrapRow]] = []
    keys: list[tuple[str, float | None]] = []
    for row in rows:
        key = ("no_hit", None) if row.result_state is ResultState.NO_HIT else ("score", row.score)
        if not keys or keys[-1] != key:
            keys.append(key)
            groups.append([row])
        else:
            groups[-1].append(row)
    return tuple(tuple(group) for group in groups)


def _build_summary(
    metric: BootstrapMetric,
    values: list[float],
    failures: list[_ExpectedMetricFailure],
    confidence: float,
    bedroc_alpha: float,
) -> BootstrapMetricSummary:
    distribution = tuple(values)
    center, lower, upper = _summary_statistics(distribution, confidence)
    return BootstrapMetricSummary(
        metric=metric,
        metric_id=_METRIC_IDS[metric],
        display_label=_display_label(metric, bedroc_alpha),
        values=distribution,
        median=center,
        lower_ci=lower,
        upper_ci=upper,
        confidence_level=confidence,
        replicates=len(distribution) + len(failures),
        successful_replicates=len(distribution),
        failed_replicates=len(failures),
        failure_reasons=_failure_reasons(failures),
    )


def _failure_reasons(
    failures: Sequence[_ExpectedMetricFailure],
) -> tuple[BootstrapFailureReason, ...]:
    counts = Counter((failure.code, str(failure)) for failure in failures)
    return tuple(
        BootstrapFailureReason(code=code, message=message, count=count)
        for (code, message), count in sorted(counts.items())
    )


def _summary_statistics(
    distribution: Sequence[float], confidence: float
) -> tuple[float | None, float | None, float | None]:
    if not distribution:
        return None, None, None
    tail = (1.0 - confidence) / 2.0
    return (
        float(median(distribution)),
        _percentile(distribution, tail),
        _percentile(distribution, 1.0 - tail),
    )


def _percentile(values: Sequence[float], probability: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = probability * (len(ordered) - 1)
    lower_index = math.floor(position)
    upper_index = math.ceil(position)
    weight = position - lower_index
    return ordered[lower_index] * (1.0 - weight) + ordered[upper_index] * weight


def _display_label(metric: BootstrapMetric, bedroc_alpha: float) -> str:
    if metric is BootstrapMetric.BEDROC:
        return f"BEDROC (alpha={format(bedroc_alpha, '.15g')})"
    return _DISPLAY_LABELS[metric]


def _required_score(row: _BootstrapRow) -> float:
    if row.score is None:
        raise RuntimeError("A valid-score bootstrap row cannot have a missing score.")
    return row.score


def _is_active(row: _BootstrapRow) -> bool:
    return row.experimental_class is DatasetClass.ACTIVE


def _phi(active: float, decoy: float, direction: ScoreDirection) -> float:
    if active == decoy:
        return 0.5
    better = active > decoy
    if direction is ScoreDirection.LOWER_IS_BETTER:
        better = active < decoy
    return 1.0 if better else 0.0


def _normalize_metrics(values: Sequence[BootstrapMetric]) -> tuple[BootstrapMetric, ...]:
    if isinstance(values, str | bytes | bytearray) or not values:
        raise BootstrapInputError("At least one bootstrap metric is required.")
    normalized = tuple(BootstrapMetric(value) for value in values)
    if len(set(normalized)) != len(normalized):
        raise BootstrapInputError("Bootstrap metrics must be unique.")
    return normalized


def _validate_replicates(value: object) -> int:
    try:
        count = _strict_integer(value, field_name="replicates")
    except ValueError as error:
        raise BootstrapInputError(str(error)) from error
    if count < 1:
        raise BootstrapInputError("replicates must be at least one.")
    return count


def _validate_seed(value: object) -> int:
    try:
        seed = _strict_integer(value, field_name="seed")
    except ValueError as error:
        raise BootstrapInputError(str(error)) from error
    if seed < 0:
        raise BootstrapInputError("seed must be a non-negative integer.")
    return seed


def _validate_confidence(value: object) -> float:
    try:
        confidence = _strict_real(value, field_name="confidence_level")
    except ValueError as error:
        raise BootstrapInputError(str(error)) from error
    if not 0.0 < confidence < 1.0:
        raise BootstrapInputError("confidence_level must be strictly between zero and one.")
    return confidence


def _validate_alpha(value: object) -> float:
    try:
        alpha = _strict_real(value, field_name="bedroc_alpha")
    except ValueError as error:
        raise BootstrapInputError(str(error)) from error
    if alpha <= 0.0:
        raise BootstrapInputError("bedroc_alpha must be greater than zero.")
    return alpha


def _validated_input(value: object) -> ValidationInput:
    if not isinstance(value, ValidationInput):
        raise BootstrapInputError("input_data must be a ValidationInput.")
    return ValidationInput.model_validate(value.model_dump(mode="json"))


__all__ = [
    "BootstrapFailureReason",
    "BootstrapInputError",
    "BootstrapMetric",
    "BootstrapMetricSummary",
    "BootstrapMetricsResult",
    "DEFAULT_BOOTSTRAP_METRICS",
    "DEFAULT_BOOTSTRAP_REPLICATES",
    "bootstrap_metrics",
]
