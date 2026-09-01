from __future__ import annotations

import math

from pharmvalidate.domain.pharmacophore import ScoreDirection
from pharmvalidate.domain.validation import (
    RocResult,
    ThresholdCandidate,
    ThresholdMode,
    ThresholdResult,
)

from .classification import _metrics_from_counts, classify_at_threshold

THRESHOLD_TIE_BREAK_RULE = (
    "maximum objective, then maximum sensitivity, then the more conservative original-scale "
    "threshold (higher for higher_is_better; lower for lower_is_better)"
)


class ThresholdSelectionError(ValueError):
    """Raised when the requested threshold mode cannot produce a valid threshold."""


def select_threshold(
    roc_result: RocResult,
    mode: ThresholdMode,
    *,
    user_threshold: float | None = None,
) -> ThresholdResult:
    """Select a finite threshold using one of the four frozen v1 modes."""

    validated_roc = _validated_roc(roc_result)
    validated_mode = _validated_mode(mode)
    validated_user_threshold = _validated_request(validated_mode, user_threshold)
    payload = _derive_threshold_payload(validated_roc, validated_mode, validated_user_threshold)
    return ThresholdResult.model_validate(
        {
            "roc_result": validated_roc.model_dump(mode="json"),
            "mode": validated_mode,
            "user_threshold": validated_user_threshold,
            **payload,
        }
    )


def _derive_threshold_payload(
    roc_result: RocResult,
    mode: ThresholdMode,
    user_threshold: float | None,
) -> dict[str, object]:
    user_threshold = _validated_request(mode, user_threshold)
    if mode is ThresholdMode.USER_DEFINED:
        if user_threshold is None:
            raise ThresholdSelectionError("A user-defined threshold is required.")
        metrics = classify_at_threshold(roc_result.input_data, user_threshold)
        candidates = (
            ThresholdCandidate(
                threshold=user_threshold,
                objective_value=None,
                tp=metrics.tp,
                tn=metrics.tn,
                fp=metrics.fp,
                fn=metrics.fn,
                sensitivity=metrics.sensitivity,
            ),
        )
        return {
            "threshold": user_threshold,
            "objective_name": None,
            "objective_value": None,
            "metrics": metrics,
            "candidates": candidates,
            "tie_break_rule": THRESHOLD_TIE_BREAK_RULE,
        }

    objective_name = _objective_name(mode)
    candidates = _optimization_candidates(roc_result, objective_name)
    selected = _best_candidate(candidates, roc_result.input_data.score_direction)
    selected_metrics = classify_at_threshold(roc_result.input_data, selected.threshold)
    return {
        "threshold": selected.threshold,
        "objective_name": objective_name,
        "objective_value": selected.objective_value,
        "metrics": selected_metrics,
        "candidates": candidates,
        "tie_break_rule": THRESHOLD_TIE_BREAK_RULE,
    }


def _optimization_candidates(
    roc_result: RocResult, objective_name: str
) -> tuple[ThresholdCandidate, ...]:
    candidates = []
    for point in roc_result.points:
        if point.threshold is None:
            continue
        values = _metrics_from_counts(point.tp, point.tn, point.fp, point.fn)
        candidates.append(
            ThresholdCandidate(
                threshold=point.threshold,
                objective_value=values[objective_name],
                tp=point.tp,
                tn=point.tn,
                fp=point.fp,
                fn=point.fn,
                sensitivity=values["sensitivity"],
            )
        )
    if not candidates:
        raise ThresholdSelectionError("No finite score thresholds are available.")
    return tuple(candidates)


def _best_candidate(
    candidates: tuple[ThresholdCandidate, ...], direction: ScoreDirection
) -> ThresholdCandidate:
    feasible = tuple(candidate for candidate in candidates if candidate.objective_value is not None)
    if not feasible:
        raise ThresholdSelectionError("No threshold has a defined optimization objective.")

    def key(candidate: ThresholdCandidate) -> tuple[float, float, float]:
        objective = candidate.objective_value
        sensitivity = candidate.sensitivity
        if objective is None or sensitivity is None:
            raise ThresholdSelectionError("A feasible candidate has undefined tie-break values.")
        conservative = (
            candidate.threshold
            if direction is ScoreDirection.HIGHER_IS_BETTER
            else -candidate.threshold
        )
        return objective, sensitivity, conservative

    return max(feasible, key=key)


def _objective_name(mode: ThresholdMode) -> str:
    names = {
        ThresholdMode.YOUDEN_J: "youden_j",
        ThresholdMode.MAX_BALANCED_ACCURACY: "balanced_accuracy",
        ThresholdMode.MAX_F1: "f1",
    }
    try:
        return names[mode]
    except KeyError as error:
        raise ThresholdSelectionError("User-defined thresholds have no objective.") from error


def _validated_request(mode: ThresholdMode, value: float | None) -> float | None:
    if mode is ThresholdMode.USER_DEFINED:
        if value is None:
            raise ThresholdSelectionError("A user-defined threshold is required.")
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
        ):
            raise ThresholdSelectionError("A user-defined threshold must be finite.")
        return float(value)
    if value is not None:
        raise ThresholdSelectionError("user_threshold is only valid for user_defined mode.")
    return None


def _validated_roc(value: RocResult) -> RocResult:
    if not isinstance(value, RocResult):
        raise ThresholdSelectionError("roc_result must be a RocResult.")
    return RocResult.model_validate(value.model_dump(mode="json"))


def _validated_mode(value: ThresholdMode) -> ThresholdMode:
    try:
        return ThresholdMode(value)
    except (TypeError, ValueError) as error:
        raise ThresholdSelectionError("Unknown threshold mode.") from error


__all__ = ["ThresholdSelectionError", "select_threshold"]
