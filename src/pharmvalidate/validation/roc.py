from __future__ import annotations

from collections.abc import Sequence

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.pharmacophore import ResultState, ScoreDirection
from pharmvalidate.domain.validation import (
    ROC_AUC_METRIC_ID,
    ROC_CURVE_METRIC_ID,
    SCORE_DIRECTION_SUSPECT_OPPOSITE_AUC_MIN,
    SCORE_DIRECTION_SUSPECT_REQUESTED_AUC_MAX,
    RocPoint,
    RocResult,
    ValidationInput,
    ValidationSample,
    ValidationWarning,
    ValidationWarningCode,
)
from pharmvalidate.domain.warnings import WarningCode


class InsufficientRankingDataError(ValueError):
    """Raised when continuous parent-level ranking evidence is insufficient."""


def run_roc_analysis(input_data: ValidationInput) -> RocResult:
    """Calculate a direction-aware ROC without mutating or replacing source scores."""

    validated = _validated_input(input_data)
    payload = _derive_roc_payload(validated)
    return RocResult.model_validate({"input_data": validated.model_dump(mode="json"), **payload})


def _derive_roc_payload(input_data: ValidationInput) -> dict[str, object]:
    rankable, excluded_ids = _rankable_samples(input_data)
    requested_points = _roc_points(rankable, input_data.score_direction)
    opposite_points = _roc_points(rankable, _opposite(input_data.score_direction))
    requested_auc = _trapezoidal_auc(requested_points)
    opposite_auc = _trapezoidal_auc(opposite_points)
    positive_count = sum(sample.experimental_class is DatasetClass.ACTIVE for sample in rankable)
    negative_count = len(rankable) - positive_count
    warnings = _roc_warnings(excluded_ids, requested_auc, opposite_auc)
    return {
        "points": requested_points,
        "requested_direction_auc": requested_auc,
        "opposite_direction_auc": opposite_auc,
        "positive_count": positive_count,
        "negative_count": negative_count,
        "ranked_sample_count": len(rankable),
        "excluded_missing_failed_ids": excluded_ids,
        "warnings": warnings,
        "metric_ids": (ROC_CURVE_METRIC_ID, ROC_AUC_METRIC_ID),
        "diagnostic_parameters": {
            "requested_auc_max": SCORE_DIRECTION_SUSPECT_REQUESTED_AUC_MAX,
            "opposite_auc_min": SCORE_DIRECTION_SUSPECT_OPPOSITE_AUC_MIN,
            "comparison": "requested_lte_max_and_opposite_gte_min",
        },
    }


def _rankable_samples(
    input_data: ValidationInput,
) -> tuple[tuple[ValidationSample, ...], tuple[str, ...]]:
    excluded = tuple(
        sample.parent_molecule_id
        for sample in input_data.samples
        if sample.result_state is ResultState.MISSING_FAILED
    )
    no_hits = tuple(
        sample.parent_molecule_id
        for sample in input_data.samples
        if sample.result_state is ResultState.NO_HIT
    )
    if no_hits:
        raise InsufficientRankingDataError(
            "ROC requires continuous finite scores for every included sample; "
            "completed no-hit observations are binary evidence and cannot receive a sentinel score."
        )
    rankable = tuple(
        sample for sample in input_data.samples if sample.result_state is ResultState.VALID_SCORE
    )
    if len(rankable) < 2:
        raise InsufficientRankingDataError(
            "ROC requires at least two continuous parent-molecule samples."
        )
    classes = {sample.experimental_class for sample in rankable}
    if classes != {DatasetClass.ACTIVE, DatasetClass.DECOY}:
        raise InsufficientRankingDataError(
            "ROC requires both active and decoy classes after missing/failed exclusion."
        )
    if any(sample.score is None for sample in rankable):
        raise InsufficientRankingDataError("ROC valid-score samples require continuous scores.")
    return rankable, excluded


def _roc_points(
    samples: Sequence[ValidationSample], direction: ScoreDirection
) -> tuple[RocPoint, ...]:
    positive_count = sum(sample.experimental_class is DatasetClass.ACTIVE for sample in samples)
    negative_count = len(samples) - positive_count
    points = [_make_point(None, 0, 0, negative_count, positive_count)]
    grouped = _group_by_score(samples, direction)
    tp = fp = 0
    for score, group in grouped:
        tp += sum(sample.experimental_class is DatasetClass.ACTIVE for sample in group)
        fp += sum(sample.experimental_class is DatasetClass.DECOY for sample in group)
        points.append(
            _make_point(
                score,
                tp,
                fp,
                negative_count - fp,
                positive_count - tp,
            )
        )
    return tuple(points)


def _group_by_score(
    samples: Sequence[ValidationSample], direction: ScoreDirection
) -> tuple[tuple[float, tuple[ValidationSample, ...]], ...]:
    reverse = direction is ScoreDirection.HIGHER_IS_BETTER
    ordered = sorted(samples, key=_required_score, reverse=reverse)
    groups: list[tuple[float, list[ValidationSample]]] = []
    for sample in ordered:
        if sample.score is None:
            raise InsufficientRankingDataError("ROC cannot rank a missing score.")
        if not groups or groups[-1][0] != sample.score:
            groups.append((sample.score, [sample]))
        else:
            groups[-1][1].append(sample)
    return tuple((score, tuple(group)) for score, group in groups)


def _required_score(sample: ValidationSample) -> float:
    if sample.score is None:
        raise InsufficientRankingDataError("ROC cannot rank a missing score.")
    return sample.score


def _make_point(threshold: float | None, tp: int, fp: int, tn: int, fn: int) -> RocPoint:
    positive_count = tp + fn
    negative_count = fp + tn
    predicted_positive_count = tp + fp
    return RocPoint(
        threshold=threshold,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        true_positive_rate=tp / positive_count,
        false_positive_rate=fp / negative_count,
        specificity=tn / negative_count,
        precision=tp / predicted_positive_count if predicted_positive_count else None,
    )


def _trapezoidal_auc(points: Sequence[RocPoint]) -> float:
    area = 0.0
    for left, right in zip(points, points[1:]):
        width = right.false_positive_rate - left.false_positive_rate
        height = (left.true_positive_rate + right.true_positive_rate) / 2
        area += width * height
    return area


def _roc_warnings(
    excluded_ids: tuple[str, ...], requested_auc: float, opposite_auc: float
) -> tuple[ValidationWarning, ...]:
    warnings: list[ValidationWarning] = []
    if excluded_ids:
        warnings.append(
            ValidationWarning(
                code=ValidationWarningCode.MISSING_FAILED_EXCLUDED,
                message="Missing/failed computations were excluded from ROC analysis.",
                affected_parent_ids=excluded_ids,
                details={"excluded_count": len(excluded_ids)},
            )
        )
    if (
        requested_auc <= SCORE_DIRECTION_SUSPECT_REQUESTED_AUC_MAX
        and opposite_auc >= SCORE_DIRECTION_SUSPECT_OPPOSITE_AUC_MIN
    ):
        warnings.append(
            ValidationWarning(
                code=WarningCode.SCORE_DIRECTION_SUSPECT,
                message=(
                    "The requested score direction performs poorly while the opposite "
                    "direction performs strongly; the requested direction was retained."
                ),
                details={
                    "requested_auc": requested_auc,
                    "opposite_auc": opposite_auc,
                    "requested_auc_max": SCORE_DIRECTION_SUSPECT_REQUESTED_AUC_MAX,
                    "opposite_auc_min": SCORE_DIRECTION_SUSPECT_OPPOSITE_AUC_MIN,
                    "policy_version": "1",
                    "auto_flip": False,
                },
            )
        )
    return tuple(warnings)


def _opposite(direction: ScoreDirection) -> ScoreDirection:
    if direction is ScoreDirection.HIGHER_IS_BETTER:
        return ScoreDirection.LOWER_IS_BETTER
    return ScoreDirection.HIGHER_IS_BETTER


def _validated_input(value: ValidationInput) -> ValidationInput:
    if not isinstance(value, ValidationInput):
        raise InsufficientRankingDataError("input_data must be a ValidationInput.")
    return ValidationInput.model_validate(value.model_dump(mode="json"))


__all__ = ["InsufficientRankingDataError", "run_roc_analysis"]
