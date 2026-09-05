from __future__ import annotations

import math
import random
from collections.abc import Sequence
from typing import Any, cast

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from sklearn.metrics import roc_auc_score, roc_curve

from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
    WarningCode,
)
from pharmvalidate.domain.validation import (
    ConfusionMetrics,
    RocResult,
    ValidationInput,
    ValidationWarningCode,
)
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.classification import (
    classification_from_predictions,
    classify_at_threshold,
    classify_by_hit_status,
)
from pharmvalidate.validation.roc import InsufficientRankingDataError, run_roc_analysis


def _observation(
    parent: str,
    row: int,
    label: int,
    score: float | None,
    *,
    direction: ScoreDirection,
    state: ResultState = ResultState.VALID_SCORE,
) -> PharmacophoreObservation:
    statuses = {
        ResultState.VALID_SCORE: HitStatus.HIT,
        ResultState.NO_HIT: HitStatus.NO_HIT,
        ResultState.MISSING_FAILED: HitStatus.UNKNOWN,
    }
    return PharmacophoreObservation(
        parent_molecule_id=parent,
        experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
        score=score,
        hit_status=statuses[state],
        result_state=state,
        score_direction=direction,
        source_provenance=PharmacophoreSourceProvenance(
            source_path="results.csv",
            source_sha256="a" * 64,
            source_format=DatasetSourceFormat.CSV,
            header_row=1,
            source_row_number=row,
            adapter_name="test",
            adapter_version="1.0.0",
            adapter_schema_version="1",
            score_direction=direction,
            column_mapping=ColumnMapping(
                molecule_id="Molecule",
                experimental_class="Class",
                score="Score",
                result_state="State",
            ),
        ),
    )


def _input(
    labels: Sequence[int],
    scores: Sequence[float | None],
    *,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
    states: Sequence[ResultState] | None = None,
) -> ValidationInput:
    if states is None:
        states = [ResultState.VALID_SCORE] * len(labels)
    collapsed = [
        collapse_to_parent(
            [
                _observation(
                    f"P-{index:03d}",
                    index + 2,
                    label,
                    score,
                    direction=direction,
                    state=state,
                )
            ],
            AggregationPolicy(),
        )[0]
        for index, (label, score, state) in enumerate(zip(labels, scores, states, strict=True))
    ]
    return ValidationInput.from_parent_results(collapsed)


def test_perfect_and_reverse_rankings_have_auc_one_and_zero() -> None:
    perfect = run_roc_analysis(_input([1, 1, 0, 0], [4.0, 3.0, 2.0, 1.0]))
    reverse = run_roc_analysis(_input([1, 1, 0, 0], [1.0, 2.0, 3.0, 4.0]))

    assert perfect.requested_direction_auc == pytest.approx(1.0)
    assert perfect.opposite_direction_auc == pytest.approx(0.0)
    assert reverse.requested_direction_auc == pytest.approx(0.0)
    assert reverse.opposite_direction_auc == pytest.approx(1.0)
    assert any(warning.code is WarningCode.SCORE_DIRECTION_SUSPECT for warning in reverse.warnings)


# This is a numerical invariant, not a 200 ms performance gate under coverage.
@settings(deadline=None)
@given(
    active_scores=st.lists(
        st.floats(min_value=1.0, max_value=100.0, allow_nan=False, allow_infinity=False),
        min_size=2,
        max_size=10,
        unique=True,
    ),
    decoy_scores=st.lists(
        st.floats(min_value=-100.0, max_value=-1.0, allow_nan=False, allow_infinity=False),
        min_size=2,
        max_size=10,
        unique=True,
    ),
)
def test_positive_strictly_monotonic_transform_preserves_auc(
    active_scores: list[float], decoy_scores: list[float]
) -> None:
    labels = [1] * len(active_scores) + [0] * len(decoy_scores)
    scores = active_scores + decoy_scores
    transformed = [3.25 * value + 17.0 for value in scores]

    original = run_roc_analysis(_input(labels, scores))
    shifted = run_roc_analysis(_input(labels, transformed))

    assert shifted.requested_direction_auc == pytest.approx(original.requested_direction_auc)


def test_permutation_does_not_change_scientific_roc_result() -> None:
    labels = [0, 1, 0, 1, 1, 0]
    scores = [0.1, 0.9, 0.4, 0.7, 0.7, 0.2]
    baseline = run_roc_analysis(_input(labels, scores))
    order = [4, 1, 5, 0, 3, 2]
    permuted = run_roc_analysis(
        _input([labels[index] for index in order], [scores[index] for index in order])
    )

    assert permuted.points == baseline.points
    assert permuted.requested_direction_auc == baseline.requested_direction_auc
    assert permuted.opposite_direction_auc == baseline.opposite_direction_auc


def test_random_rankings_average_near_one_half_over_fixed_seeds() -> None:
    aucs: list[float] = []
    labels = [1] * 30 + [0] * 30
    for seed in range(80):
        scores = [float(index) for index in range(len(labels))]
        random.Random(seed).shuffle(scores)
        aucs.append(run_roc_analysis(_input(labels, scores)).requested_direction_auc)

    assert sum(aucs) / len(aucs) == pytest.approx(0.5, abs=0.04)


def test_roc_matches_frozen_sklearn_oracle_including_every_tied_threshold() -> None:
    labels = [0, 0, 1, 1]
    scores = [0.1, 0.4, 0.35, 0.8]
    result = run_roc_analysis(_input(labels, scores))
    sklearn_fpr, sklearn_tpr, sklearn_thresholds = roc_curve(
        labels, scores, drop_intermediate=False
    )

    assert result.requested_direction_auc == pytest.approx(roc_auc_score(labels, scores), abs=1e-12)
    assert [point.threshold for point in result.points] == [
        None,
        *[float(value) for value in sklearn_thresholds[1:]],
    ]
    assert [point.false_positive_rate for point in result.points] == pytest.approx(sklearn_fpr)
    assert [point.true_positive_rate for point in result.points] == pytest.approx(sklearn_tpr)
    assert [(p.tp, p.fp, p.tn, p.fn) for p in result.points] == [
        (0, 0, 2, 2),
        (1, 0, 2, 1),
        (1, 1, 1, 1),
        (2, 1, 1, 0),
        (2, 2, 0, 0),
    ]
    assert result.points[0].precision is None


def test_lower_direction_is_equivalent_without_mutating_scores() -> None:
    higher = _input([1, 1, 0, 0], [9.0, 8.0, 2.0, 1.0])
    lower = _input(
        [1, 1, 0, 0],
        [1.0, 2.0, 8.0, 9.0],
        direction=ScoreDirection.LOWER_IS_BETTER,
    )

    higher_result = run_roc_analysis(higher)
    lower_result = run_roc_analysis(lower)

    assert higher_result.requested_direction_auc == lower_result.requested_direction_auc == 1.0
    assert [sample.score for sample in lower.samples] == [1.0, 2.0, 8.0, 9.0]
    assert [point.threshold for point in lower_result.points[1:]] == [1.0, 2.0, 8.0, 9.0]


def test_missing_failed_is_explicitly_excluded_but_no_hit_never_gets_fake_score() -> None:
    with_missing = _input(
        [1, 0, 1, 0, 0],
        [4.0, 3.0, 2.0, 1.0, None],
        states=[
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.MISSING_FAILED,
        ],
    )
    result = run_roc_analysis(with_missing)
    assert result.ranked_sample_count == 4
    assert result.excluded_missing_failed_ids == ("P-004",)
    assert any(w.code is ValidationWarningCode.MISSING_FAILED_EXCLUDED for w in result.warnings)

    binary_only = _input(
        [1, 0, 1, 0],
        [None, None, None, None],
        states=[ResultState.NO_HIT] * 4,
    )
    with pytest.raises(InsufficientRankingDataError, match="continuous"):
        run_roc_analysis(binary_only)
    assert classify_by_hit_status(binary_only).tn == 2


def test_classification_matches_frozen_manual_oracle_and_is_inclusive() -> None:
    data = _input([0, 0, 1, 1], [0.1, 0.4, 0.35, 0.8])
    metrics = classify_at_threshold(data, 0.5)

    assert (metrics.tp, metrics.tn, metrics.fp, metrics.fn) == (1, 2, 0, 1)
    assert metrics.sensitivity == 0.5
    assert metrics.specificity == 1.0
    assert metrics.precision == 1.0
    assert metrics.negative_predictive_value == pytest.approx(2 / 3)
    assert metrics.accuracy == 0.75
    assert metrics.balanced_accuracy == 0.75
    assert metrics.f1 == pytest.approx(2 / 3)
    assert metrics.matthews_correlation_coefficient == pytest.approx(1 / math.sqrt(3))
    assert metrics.false_positive_rate == 0.0
    assert metrics.false_negative_rate == 0.5
    assert metrics.youden_j == 0.5

    equal = classify_at_threshold(_input([1, 0], [0.5, 0.4]), 0.5)
    assert equal.tp == 1


def test_classification_undefined_denominators_are_none_with_typed_diagnostics() -> None:
    metrics = classification_from_predictions(["A", "B"], [0, 0], [0, 0])
    assert metrics.sensitivity is None
    assert metrics.precision is None
    assert metrics.f1 is None
    assert metrics.matthews_correlation_coefficient is None
    assert "sensitivity" in metrics.undefined_metrics
    assert all(w.code is ValidationWarningCode.UNDEFINED_METRIC for w in metrics.warnings)


def test_hit_status_classification_excludes_missing_failed_and_counts_completed_no_hit() -> None:
    data = _input(
        [1, 0, 1],
        [4.0, None, None],
        states=[ResultState.VALID_SCORE, ResultState.NO_HIT, ResultState.MISSING_FAILED],
    )
    metrics = classify_by_hit_status(data)
    assert (metrics.tp, metrics.tn, metrics.fp, metrics.fn) == (1, 1, 0, 0)
    assert metrics.excluded_missing_failed_ids == ("P-002",)
    assert any(w.code is ValidationWarningCode.MISSING_FAILED_EXCLUDED for w in metrics.warnings)


def test_inputs_and_persisted_results_reject_duplicates_nonfinite_and_forgery() -> None:
    data = _input([1, 0], [2.0, 1.0])
    duplicate_payload = data.model_dump(mode="json")
    duplicate_payload["samples"] = [duplicate_payload["samples"][0]] * 2
    with pytest.raises(ValidationError, match="unique"):
        ValidationInput.model_validate(duplicate_payload)
    with pytest.raises((ValidationError, ValueError), match="finite"):
        classify_at_threshold(data, math.nan)
    with pytest.raises(ValueError, match="unique"):
        classification_from_predictions(["A", "A"], [1, 0], [1, 0])

    result = run_roc_analysis(data)
    with pytest.raises(ValidationError):
        result.points = ()  # type: ignore[misc]
    forged = result.model_dump(mode="json")
    forged["requested_direction_auc"] = 0.123
    with pytest.raises(ValidationError, match="derived"):
        RocResult.model_validate(forged)
    with pytest.raises(ValidationError, match="derived"):
        result.model_copy(update={"requested_direction_auc": 0.123})

    metrics = classification_from_predictions(["A", "B"], [1, 0], [1, 0])
    payload = metrics.model_dump(mode="json")
    payload["tp"] = 0
    with pytest.raises(ValidationError, match="derived"):
        ConfusionMetrics.model_validate(payload)
    with pytest.raises(ValidationError, match="derived"):
        metrics.model_copy(update={"accuracy": 0.0})
    with pytest.raises(TypeError):
        cast(Any, result.diagnostic_parameters)["requested_auc_max"] = 1.0
