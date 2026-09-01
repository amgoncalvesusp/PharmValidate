from __future__ import annotations

import math
from collections.abc import Sequence

import pytest
from pydantic import ValidationError

from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.domain.validation import ThresholdMode, ThresholdResult, ValidationInput
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.roc import run_roc_analysis
from pharmvalidate.validation.thresholds import ThresholdSelectionError, select_threshold


def _input(
    labels: Sequence[int],
    scores: Sequence[float],
    *,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
) -> ValidationInput:
    collapsed = []
    for index, (label, score) in enumerate(zip(labels, scores, strict=True)):
        observation = PharmacophoreObservation(
            parent_molecule_id=f"P-{index:03d}",
            experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
            score=score,
            hit_status=HitStatus.HIT,
            result_state=ResultState.VALID_SCORE,
            score_direction=direction,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="results.csv",
                source_sha256="b" * 64,
                source_format=DatasetSourceFormat.CSV,
                header_row=1,
                source_row_number=index + 2,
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
        collapsed.append(collapse_to_parent([observation], AggregationPolicy())[0])
    return ValidationInput.from_parent_results(collapsed)


def test_user_defined_threshold_is_finite_inclusive_and_linked_to_roc() -> None:
    roc = run_roc_analysis(_input([1, 0, 1, 0], [0.8, 0.4, 0.35, 0.1]))
    result = select_threshold(roc, ThresholdMode.USER_DEFINED, user_threshold=0.4)

    assert result.threshold == 0.4
    assert result.mode is ThresholdMode.USER_DEFINED
    assert result.objective_name is None
    assert result.objective_value is None
    assert (result.metrics.tp, result.metrics.fp, result.metrics.tn, result.metrics.fn) == (
        1,
        1,
        1,
        1,
    )
    assert result.roc_result == roc
    assert [candidate.threshold for candidate in result.candidates] == [0.4]


@pytest.mark.parametrize("mode", list(ThresholdMode)[1:])
def test_optimized_modes_use_only_unique_finite_original_scores(mode: ThresholdMode) -> None:
    roc = run_roc_analysis(_input([1, 0, 1, 0, 1], [0.9, 0.7, 0.7, 0.2, 0.1]))
    result = select_threshold(roc, mode)

    assert [candidate.threshold for candidate in result.candidates] == [0.9, 0.7, 0.2, 0.1]
    assert math.isfinite(result.threshold)
    assert result.threshold in {0.9, 0.7, 0.2, 0.1}
    defined_values = [
        value for candidate in result.candidates if (value := candidate.objective_value) is not None
    ]
    assert result.objective_value == max(defined_values)


def test_youden_and_balanced_accuracy_select_perfect_cutoff() -> None:
    roc = run_roc_analysis(_input([1, 1, 0, 0], [0.9, 0.8, 0.3, 0.1]))
    youden = select_threshold(roc, ThresholdMode.YOUDEN_J)
    balanced = select_threshold(roc, ThresholdMode.MAX_BALANCED_ACCURACY)

    assert youden.threshold == 0.8
    assert youden.objective_value == 1.0
    assert balanced.threshold == 0.8
    assert balanced.objective_value == 1.0


def test_max_f1_tie_break_prefers_sensitivity_then_conservative_threshold() -> None:
    roc = run_roc_analysis(_input([1, 0, 1, 0], [0.9, 0.8, 0.7, 0.1]))
    result = select_threshold(roc, ThresholdMode.MAX_F1)

    best = [
        candidate
        for candidate in result.candidates
        if candidate.objective_value == result.objective_value
    ]
    sensitivities = [value for candidate in best if (value := candidate.sensitivity) is not None]
    assert result.metrics.sensitivity == max(sensitivities)
    equally_sensitive = [
        candidate for candidate in best if candidate.sensitivity == result.metrics.sensitivity
    ]
    assert result.threshold == max(candidate.threshold for candidate in equally_sensitive)
    assert "sensitivity" in result.tie_break_rule


def test_lower_direction_uses_original_scale_and_conservative_low_tie_break() -> None:
    roc = run_roc_analysis(
        _input(
            [1, 1, 0, 0],
            [0.1, 0.2, 0.8, 0.9],
            direction=ScoreDirection.LOWER_IS_BETTER,
        )
    )
    result = select_threshold(roc, ThresholdMode.YOUDEN_J)

    assert result.threshold == 0.2
    assert [candidate.threshold for candidate in result.candidates] == [0.1, 0.2, 0.8, 0.9]
    assert result.metrics.tp == 2
    assert result.metrics.fp == 0


def test_threshold_selection_is_permutation_invariant_with_repeated_scores() -> None:
    labels = [1, 0, 1, 0, 1, 0]
    scores = [0.8, 0.8, 0.5, 0.3, 0.5, 0.1]
    baseline = select_threshold(
        run_roc_analysis(_input(labels, scores)), ThresholdMode.MAX_BALANCED_ACCURACY
    )
    order = [5, 2, 0, 4, 1, 3]
    permuted = select_threshold(
        run_roc_analysis(_input([labels[i] for i in order], [scores[i] for i in order])),
        ThresholdMode.MAX_BALANCED_ACCURACY,
    )

    assert permuted.threshold == baseline.threshold
    assert permuted.objective_value == baseline.objective_value
    assert [(c.threshold, c.objective_value) for c in permuted.candidates] == [
        (c.threshold, c.objective_value) for c in baseline.candidates
    ]


def test_invalid_threshold_requests_fail_typed_without_extra_modes() -> None:
    roc = run_roc_analysis(_input([1, 0], [1.0, 0.0]))
    with pytest.raises(ThresholdSelectionError, match="required"):
        select_threshold(roc, ThresholdMode.USER_DEFINED)
    with pytest.raises(ThresholdSelectionError, match="finite"):
        select_threshold(roc, ThresholdMode.USER_DEFINED, user_threshold=math.inf)
    with pytest.raises(ThresholdSelectionError, match="only valid"):
        select_threshold(roc, ThresholdMode.YOUDEN_J, user_threshold=0.5)
    with pytest.raises(ThresholdSelectionError, match="Unknown"):
        select_threshold(roc, "accuracy")  # type: ignore[arg-type]


def test_threshold_results_reject_hostile_json_and_model_copy_forgery() -> None:
    roc = run_roc_analysis(_input([1, 1, 0, 0], [0.9, 0.8, 0.3, 0.1]))
    result = select_threshold(roc, ThresholdMode.YOUDEN_J)
    restored = ThresholdResult.model_validate_json(result.model_dump_json())
    assert restored == result

    payload = result.model_dump(mode="json")
    payload["threshold"] = 0.9
    with pytest.raises(ValidationError, match="derived"):
        ThresholdResult.model_validate(payload)
    with pytest.raises(ValidationError, match="derived"):
        result.model_copy(update={"objective_value": -999.0})

    payload = result.model_dump(mode="json")
    payload["candidates"][0]["tp"] = 999
    with pytest.raises(ValidationError, match="counts"):
        ThresholdResult.model_validate(payload)
