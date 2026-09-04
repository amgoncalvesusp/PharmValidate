from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import combinations
from statistics import NormalDist
from typing import Any, Literal, cast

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
from pharmvalidate.domain.validation import ValidationInput
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.comparison import (
    ModelComparisonAlignmentError,
    ModelComparisonResult,
    PairwiseModelComparison,
    compare_models,
)


def _input(
    labels: list[int],
    scores: Sequence[float | None],
    *,
    parent_ids: list[str] | None = None,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
    states: list[ResultState] | None = None,
) -> ValidationInput:
    parent_ids = parent_ids or [f"P-{index + 1:03d}" for index in range(len(labels))]
    states = states or [ResultState.VALID_SCORE] * len(labels)
    collapsed = []
    for index, (label, score, parent_id, state) in enumerate(
        zip(labels, scores, parent_ids, states, strict=True)
    ):
        status = {
            ResultState.VALID_SCORE: HitStatus.HIT,
            ResultState.NO_HIT: HitStatus.NO_HIT,
            ResultState.MISSING_FAILED: HitStatus.UNKNOWN,
        }[state]
        observation = PharmacophoreObservation(
            parent_molecule_id=parent_id,
            experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
            score=score,
            hit_status=status,
            result_state=state,
            score_direction=direction,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="results.csv",
                source_sha256=f"{index + 1:064x}",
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


def _psi(a: float, b: float) -> float:
    if a > b:
        return 1.0
    if a == b:
        return 0.5
    return 0.0


def _paired_p_value(
    labels: list[int], first_scores: list[float], second_scores: list[float]
) -> float:
    positive_indices = [index for index, label in enumerate(labels) if label == 1]
    negative_indices = [index for index, label in enumerate(labels) if label == 0]

    def _components(scores: list[float]) -> tuple[float, list[float], list[float]]:
        v10 = []
        v01 = []
        for pos_index in positive_indices:
            row = [_psi(scores[pos_index], scores[neg_index]) for neg_index in negative_indices]
            v10.append(sum(row) / len(negative_indices))
        for neg_index in negative_indices:
            column = [_psi(scores[pos_index], scores[neg_index]) for pos_index in positive_indices]
            v01.append(sum(column) / len(positive_indices))
        return sum(v10) / len(v10), v10, v01

    auc_a, v10_a, v01_a = _components(first_scores)
    auc_b, v10_b, v01_b = _components(second_scores)

    def _sample_covariance(left: list[float], right: list[float]) -> float:
        left_mean = sum(left) / len(left)
        right_mean = sum(right) / len(right)
        return sum(
            (left_value - left_mean) * (right_value - right_mean)
            for left_value, right_value in zip(left, right, strict=True)
        ) / (len(left) - 1)

    variance = (
        _sample_covariance(v10_a, v10_a) / len(v10_a)
        + _sample_covariance(v01_a, v01_a) / len(v01_a)
        + _sample_covariance(v10_b, v10_b) / len(v10_b)
        + _sample_covariance(v01_b, v01_b) / len(v01_b)
        - 2 * _sample_covariance(v10_a, v10_b) / len(v10_a)
        - 2 * _sample_covariance(v01_a, v01_b) / len(v01_a)
    )
    z_value = abs(auc_a - auc_b) / math.sqrt(variance)
    return 2 * (1 - NormalDist().cdf(z_value))


def _holm(values: list[float]) -> list[float]:
    ordered = sorted(enumerate(values), key=lambda item: item[1])
    adjusted = [0.0] * len(values)
    running = 0.0
    total = len(values)
    for rank, (index, value) in enumerate(ordered):
        scaled = min(1.0, (total - rank) * value)
        running = max(running, scaled)
        adjusted[index] = running
    return adjusted


def _benjamini_hochberg(values: list[float]) -> list[float]:
    ordered = sorted(enumerate(values), key=lambda item: item[1], reverse=True)
    adjusted = [0.0] * len(values)
    total = len(values)
    running = 1.0
    for reverse_rank, (index, value) in enumerate(ordered, start=1):
        rank = total - reverse_rank + 1
        scaled = min(1.0, value * total / rank)
        running = min(running, scaled)
        adjusted[index] = running
    return adjusted


@pytest.mark.parametrize(
    ("correction", "adjuster"),
    [
        ("holm", _holm),
        ("benjamini-hochberg", _benjamini_hochberg),
    ],
)
def test_compare_models_produces_pairwise_p_values_and_multiple_testing_correction(
    correction: Literal["holm", "benjamini-hochberg"],
    adjuster,
) -> None:
    labels = [1, 1, 1, 0, 0, 0]
    parent_ids = ["A", "B", "C", "D", "E", "F"]
    scores = {
        "Model A": [0.95, 0.85, 0.4, 0.7, 0.3, 0.1],
        "Model B": [0.9, 0.6, 0.55, 0.8, 0.2, 0.1],
        "Model C": [0.7, 0.45, 0.4, 0.9, 0.3, 0.2],
    }

    result = compare_models(
        {
            name: _input(labels, model_scores, parent_ids=parent_ids)
            for name, model_scores in scores.items()
        },
        correction=correction,
    )

    assert [row.model_name for row in result.rows] == ["Model A", "Model B", "Model C"]
    assert all(row.roc_auc_ci_lower <= row.roc_auc <= row.roc_auc_ci_upper for row in result.rows)

    expected_raw = [
        _paired_p_value(labels, scores[left], scores[right])
        for left, right in combinations(scores, 2)
    ]
    expected_adjusted = adjuster(expected_raw)
    assert [pair.raw_p_value for pair in result.pairwise] == pytest.approx(expected_raw, abs=1e-12)
    assert [pair.adjusted_p_value for pair in result.pairwise] == pytest.approx(
        expected_adjusted, abs=1e-12
    )


def test_compare_models_requires_exact_parent_alignment() -> None:
    first = _input([1, 1, 0, 0], [0.9, 0.8, 0.2, 0.1], parent_ids=["A", "B", "C", "D"])
    second = _input([1, 1, 0, 0], [0.7, 0.6, 0.3, 0.2], parent_ids=["A", "B", "X", "D"])

    with pytest.raises(ModelComparisonAlignmentError, match="aligned"):
        compare_models({"first": first, "second": second})


def test_model_comparison_results_reject_forgery_and_model_copy_bypass() -> None:
    result = compare_models(
        {
            "Model A": _input([1, 1, 0, 0], [0.9, 0.8, 0.2, 0.1]),
            "Model B": _input([1, 1, 0, 0], [0.8, 0.6, 0.3, 0.2]),
        }
    )
    payload = result.model_dump(mode="json")
    payload["rows"][0]["roc_auc"] = 0.0

    with pytest.raises(ValidationError, match="derived"):
        ModelComparisonResult.model_validate(payload)
    with pytest.raises(ValidationError, match="derived"):
        result.model_copy(update={"correction": "holm"})
    with pytest.raises(ValidationError):
        cast(Any, result).rows = ()

    pair_payload = result.pairwise[0].model_dump(mode="json")
    pair_payload["raw_p_value"] = 0.0
    with pytest.raises(ValidationError, match="derived"):
        PairwiseModelComparison.model_validate(pair_payload)


def test_compare_models_rejects_class_state_direction_and_name_ambiguity() -> None:
    base = _input([1, 1, 0, 0], [0.9, 0.8, 0.2, 0.1])
    wrong_class = _input([1, 0, 0, 0], [0.9, 0.8, 0.2, 0.1])
    with pytest.raises(ModelComparisonAlignmentError, match="experimental class"):
        compare_models({"base": base, "wrong": wrong_class})

    lower = _input(
        [1, 1, 0, 0],
        [0.1, 0.2, 0.8, 0.9],
        direction=ScoreDirection.LOWER_IS_BETTER,
    )
    with pytest.raises(ModelComparisonAlignmentError, match="score directions"):
        compare_models({"base": base, "lower": lower})

    missing = _input(
        [1, 1, 0, 0],
        [0.9, None, 0.2, 0.1],
        states=[
            ResultState.VALID_SCORE,
            ResultState.MISSING_FAILED,
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
        ],
    )
    with pytest.raises(ModelComparisonAlignmentError, match="result state"):
        compare_models({"base": base, "missing": missing})

    with pytest.raises(ModelComparisonAlignmentError, match="unique"):
        compare_models({"model": base, " model ": base})


def test_compare_models_rejects_invalid_correction_and_coerced_confidence() -> None:
    models = {
        "A": _input([1, 1, 0, 0], [0.9, 0.6, 0.7, 0.1]),
        "B": _input([1, 1, 0, 0], [0.8, 0.5, 0.7, 0.2]),
    }
    with pytest.raises(ValueError, match="correction"):
        compare_models(models, correction="bonferroni")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="confidence"):
        compare_models(models, confidence_level=True)  # type: ignore[arg-type]
