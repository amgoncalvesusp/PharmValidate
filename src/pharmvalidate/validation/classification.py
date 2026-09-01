from __future__ import annotations

import math
from collections.abc import Sequence

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.pharmacophore import ResultState, ScoreDirection
from pharmvalidate.domain.validation import (
    ClassificationSource,
    ConfusionMetrics,
    ValidationInput,
    ValidationWarning,
    ValidationWarningCode,
)


class ClassificationInputError(ValueError):
    """Raised when classification evidence cannot define a valid analysis."""


def classification_from_predictions(
    parent_molecule_ids: Sequence[str],
    experimental_labels: Sequence[DatasetClass | int | str],
    predicted_labels: Sequence[bool | int],
    *,
    excluded_missing_failed_ids: Sequence[str] = (),
) -> ConfusionMetrics:
    """Calculate binary metrics from explicit labels and predictions."""

    if not (len(parent_molecule_ids) == len(experimental_labels) == len(predicted_labels)):
        raise ClassificationInputError("Classification input arrays must have equal lengths.")
    if not parent_molecule_ids:
        raise ClassificationInputError("Classification input must not be empty.")

    rows = [
        (_normalize_id(parent_id), _normalize_class(label), _normalize_prediction(prediction))
        for parent_id, label, prediction in zip(
            parent_molecule_ids, experimental_labels, predicted_labels, strict=True
        )
    ]
    rows.sort(key=lambda item: item[0])
    identifiers = tuple(item[0] for item in rows)
    if len(set(identifiers)) != len(identifiers):
        raise ClassificationInputError("Parent molecule IDs must be unique.")
    excluded = tuple(sorted(_normalize_id(item) for item in excluded_missing_failed_ids))
    if len(set(excluded)) != len(excluded) or set(excluded).intersection(identifiers):
        raise ClassificationInputError("Excluded parent IDs must be unique and disjoint.")
    return _make_metrics(
        source=ClassificationSource.EXPLICIT_PREDICTIONS,
        input_data=None,
        parent_ids=identifiers,
        labels=tuple(item[1] for item in rows),
        predictions=tuple(item[2] for item in rows),
        excluded_ids=excluded,
        threshold=None,
        direction=None,
    )


def classify_at_threshold(input_data: ValidationInput, threshold: float) -> ConfusionMetrics:
    """Classify finite scores inclusively in the declared score direction.

    Completed no-hits are explicit negative predictions. Missing/failed rows are
    excluded and retained in the returned audit evidence.
    """

    validated_input = _validated_input(input_data)
    finite_threshold = _finite_threshold(threshold)
    evidence = _classification_evidence(
        validated_input, ClassificationSource.SCORE_THRESHOLD, finite_threshold
    )
    parent_ids, labels, predictions, excluded_ids, direction = evidence
    return _make_metrics(
        source=ClassificationSource.SCORE_THRESHOLD,
        input_data=validated_input,
        parent_ids=parent_ids,
        labels=labels,
        predictions=predictions,
        excluded_ids=excluded_ids,
        threshold=finite_threshold,
        direction=direction,
    )


def classify_by_hit_status(input_data: ValidationInput) -> ConfusionMetrics:
    """Classify completed hits as positive and completed no-hits as negative."""

    validated_input = _validated_input(input_data)
    evidence = _classification_evidence(validated_input, ClassificationSource.HIT_STATUS, None)
    parent_ids, labels, predictions, excluded_ids, _ = evidence
    return _make_metrics(
        source=ClassificationSource.HIT_STATUS,
        input_data=validated_input,
        parent_ids=parent_ids,
        labels=labels,
        predictions=predictions,
        excluded_ids=excluded_ids,
        threshold=None,
        direction=None,
    )


def _classification_evidence(
    input_data: ValidationInput,
    source: ClassificationSource,
    threshold: float | None,
) -> tuple[
    tuple[str, ...],
    tuple[DatasetClass, ...],
    tuple[bool, ...],
    tuple[str, ...],
    ScoreDirection | None,
]:
    if source is ClassificationSource.EXPLICIT_PREDICTIONS:
        raise ClassificationInputError("Explicit predictions do not use ValidationInput evidence.")
    if source is ClassificationSource.SCORE_THRESHOLD and threshold is None:
        raise ClassificationInputError("Score-threshold classification requires a threshold.")

    included = []
    excluded = []
    for sample in input_data.samples:
        if sample.result_state is ResultState.MISSING_FAILED:
            excluded.append(sample.parent_molecule_id)
            continue
        if source is ClassificationSource.HIT_STATUS:
            prediction = sample.result_state is ResultState.VALID_SCORE
        elif sample.result_state is ResultState.NO_HIT:
            prediction = False
        else:
            if sample.score is None:
                raise ClassificationInputError("A valid-score sample is missing its score.")
            prediction = _passes_threshold(sample.score, threshold, input_data.score_direction)
        included.append((sample.parent_molecule_id, sample.experimental_class, prediction))
    if not included:
        raise ClassificationInputError(
            "No evaluable samples remain after missing/failed exclusion."
        )
    return (
        tuple(item[0] for item in included),
        tuple(item[1] for item in included),
        tuple(item[2] for item in included),
        tuple(excluded),
        input_data.score_direction if source is ClassificationSource.SCORE_THRESHOLD else None,
    )


def _make_metrics(
    *,
    source: ClassificationSource,
    input_data: ValidationInput | None,
    parent_ids: tuple[str, ...],
    labels: tuple[DatasetClass, ...],
    predictions: tuple[bool, ...],
    excluded_ids: tuple[str, ...],
    threshold: float | None,
    direction: ScoreDirection | None,
) -> ConfusionMetrics:
    derived = _derive_confusion_payload(
        parent_ids,
        labels,
        predictions,
        excluded_missing_failed_ids=excluded_ids,
    )
    return ConfusionMetrics.model_validate(
        {
            "source": source,
            "input_data": input_data.model_dump(mode="json") if input_data is not None else None,
            "parent_molecule_ids": parent_ids,
            "experimental_labels": labels,
            "predicted_positive": predictions,
            "excluded_missing_failed_ids": excluded_ids,
            "threshold": threshold,
            "score_direction": direction,
            **derived,
        }
    )


def _derive_confusion_payload(
    parent_ids: Sequence[str],
    labels: Sequence[DatasetClass],
    predictions: Sequence[bool],
    *,
    excluded_missing_failed_ids: Sequence[str],
) -> dict[str, object]:
    tp = sum(
        label is DatasetClass.ACTIVE and predicted
        for label, predicted in zip(labels, predictions, strict=True)
    )
    tn = sum(
        label is DatasetClass.DECOY and not predicted
        for label, predicted in zip(labels, predictions, strict=True)
    )
    fp = sum(
        label is DatasetClass.DECOY and predicted
        for label, predicted in zip(labels, predictions, strict=True)
    )
    fn = sum(
        label is DatasetClass.ACTIVE and not predicted
        for label, predicted in zip(labels, predictions, strict=True)
    )
    values = _metrics_from_counts(tp, tn, fp, fn)
    undefined = tuple(name for name, value in values.items() if value is None)
    warnings = _classification_warnings(tuple(excluded_missing_failed_ids), undefined)
    return {
        "tp": tp,
        "tn": tn,
        "fp": fp,
        "fn": fn,
        **values,
        "undefined_metrics": undefined,
        "warnings": warnings,
    }


def _metrics_from_counts(tp: int, tn: int, fp: int, fn: int) -> dict[str, float | None]:
    sensitivity = _safe_ratio(tp, tp + fn)
    specificity = _safe_ratio(tn, tn + fp)
    precision = _safe_ratio(tp, tp + fp)
    npv = _safe_ratio(tn, tn + fn)
    accuracy = _safe_ratio(tp + tn, tp + tn + fp + fn)
    balanced_accuracy = (
        (sensitivity + specificity) / 2
        if sensitivity is not None and specificity is not None
        else None
    )
    mcc_denominator = (tp + fp) * (tp + fn) * (tn + fp) * (tn + fn)
    return {
        "sensitivity": sensitivity,
        "specificity": specificity,
        "precision": precision,
        "negative_predictive_value": npv,
        "accuracy": accuracy,
        "balanced_accuracy": balanced_accuracy,
        "f1": _safe_ratio(2 * tp, 2 * tp + fp + fn),
        "matthews_correlation_coefficient": (
            (tp * tn - fp * fn) / math.sqrt(mcc_denominator) if mcc_denominator else None
        ),
        "false_positive_rate": _safe_ratio(fp, fp + tn),
        "false_negative_rate": _safe_ratio(fn, fn + tp),
        "youden_j": (
            sensitivity + specificity - 1
            if sensitivity is not None and specificity is not None
            else None
        ),
    }


def _classification_warnings(
    excluded_ids: tuple[str, ...], undefined_metrics: tuple[str, ...]
) -> tuple[ValidationWarning, ...]:
    warnings: list[ValidationWarning] = []
    if excluded_ids:
        warnings.append(
            ValidationWarning(
                code=ValidationWarningCode.MISSING_FAILED_EXCLUDED,
                message="Missing/failed computations were excluded from classification.",
                affected_parent_ids=excluded_ids,
                details={"excluded_count": len(excluded_ids)},
            )
        )
    warnings.extend(
        ValidationWarning(
            code=ValidationWarningCode.UNDEFINED_METRIC,
            message=f"{metric_name} is undefined because its denominator is zero.",
            details={"metric": metric_name, "reason": "zero_denominator"},
        )
        for metric_name in undefined_metrics
    )
    return tuple(warnings)


def _passes_threshold(score: float, threshold: float | None, direction: ScoreDirection) -> bool:
    if threshold is None:
        raise ClassificationInputError("A threshold is required.")
    if direction is ScoreDirection.HIGHER_IS_BETTER:
        return score >= threshold
    return score <= threshold


def _safe_ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _finite_threshold(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ClassificationInputError("Classification threshold must be a finite number.")
    return float(value)


def _validated_input(value: ValidationInput) -> ValidationInput:
    if not isinstance(value, ValidationInput):
        raise ClassificationInputError("input_data must be a ValidationInput.")
    return ValidationInput.model_validate(value.model_dump(mode="json"))


def _normalize_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ClassificationInputError("Parent molecule IDs must be nonblank strings.")
    return value.strip()


def _normalize_class(value: DatasetClass | int | str) -> DatasetClass:
    if isinstance(value, DatasetClass):
        return value
    if isinstance(value, bool):
        raise ClassificationInputError("Experimental labels must be binary active/decoy values.")
    if value == 1 or value == DatasetClass.ACTIVE.value:
        return DatasetClass.ACTIVE
    if value == 0 or value == DatasetClass.DECOY.value:
        return DatasetClass.DECOY
    raise ClassificationInputError("Experimental labels must be binary active/decoy values.")


def _normalize_prediction(value: bool | int) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in {0, 1}:
        return bool(value)
    raise ClassificationInputError("Predictions must be strict binary values.")


__all__ = [
    "ClassificationInputError",
    "classification_from_predictions",
    "classify_at_threshold",
    "classify_by_hit_status",
]
