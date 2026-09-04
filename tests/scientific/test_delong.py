from __future__ import annotations

import json
import math
from pathlib import Path
from statistics import NormalDist
from typing import Any, cast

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
from pharmvalidate.validation.delong import (
    DeLongDegenerateError,
    DeLongInputError,
    DeLongPairwiseResult,
    DeLongRocAucCiResult,
    auc_confidence_interval,
    paired_delong_test,
)

_REFERENCE = json.loads(
    Path("tests/scientific/reference_values/delong_reference.json").read_text(encoding="utf-8")
)


def _input(
    labels: list[int],
    scores: list[float | None],
    *,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
    parent_ids: list[str] | None = None,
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


def _independent_auc_variance(labels: list[int], scores: list[float]) -> tuple[float, float]:
    positive = [score for label, score in zip(labels, scores, strict=True) if label == 1]
    negative = [score for label, score in zip(labels, scores, strict=True) if label == 0]
    v10 = [sum(_psi(pos, neg) for neg in negative) / len(negative) for pos in positive]
    v01 = [sum(_psi(pos, neg) for pos in positive) / len(positive) for neg in negative]
    auc = sum(v10) / len(v10)
    mean_v10 = sum(v10) / len(v10)
    mean_v01 = sum(v01) / len(v01)
    variance = sum((value - mean_v10) ** 2 for value in v10) / (len(v10) - 1) / len(v10) + sum(
        (value - mean_v01) ** 2 for value in v01
    ) / (len(v01) - 1) / len(v01)
    return auc, variance


def _independent_paired_delong(
    labels: list[int],
    first_scores: list[float],
    second_scores: list[float],
) -> tuple[float, float, float, float]:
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

    covariance = (
        _sample_covariance(v10_a, v10_a) / len(v10_a)
        + _sample_covariance(v01_a, v01_a) / len(v01_a)
        + _sample_covariance(v10_b, v10_b) / len(v10_b)
        + _sample_covariance(v01_b, v01_b) / len(v01_b)
        - 2 * _sample_covariance(v10_a, v10_b) / len(v10_a)
        - 2 * _sample_covariance(v01_a, v01_b) / len(v01_a)
    )
    delta = auc_a - auc_b
    z_value = abs(delta) / math.sqrt(covariance)
    p_value = 2 * (1 - NormalDist().cdf(z_value))
    return auc_a, auc_b, covariance, p_value


def test_auc_confidence_interval_matches_frozen_delong_fixture() -> None:
    case = _REFERENCE["single_auc_ci"]
    result = auc_confidence_interval(
        _input(case["labels"], case["scores"], parent_ids=case["parent_ids"]),
        confidence_level=case["confidence_level"],
    )
    independent_auc, independent_variance = _independent_auc_variance(
        case["labels"], case["scores"]
    )

    assert result.metric_id == "pharmvalidate.metric.roc_auc_ci95.v1"
    assert result.auc == pytest.approx(case["auc"], abs=1e-12)
    assert result.auc == pytest.approx(independent_auc, abs=1e-12)
    assert result.delong_variance == pytest.approx(case["variance"], abs=1e-12)
    assert result.delong_variance == pytest.approx(independent_variance, abs=1e-12)
    assert result.lower_ci == pytest.approx(case["lower"], abs=1e-12)
    assert result.upper_ci == pytest.approx(case["upper"], abs=1e-12)


def test_paired_delong_matches_frozen_tie_fixture() -> None:
    case = _REFERENCE["paired_delong"]
    first = _input(case["labels"], case["model_a_scores"], parent_ids=case["parent_ids"])
    second = _input(case["labels"], case["model_b_scores"], parent_ids=case["parent_ids"])

    result = paired_delong_test(first, second)
    independent = _independent_paired_delong(
        case["labels"], case["model_a_scores"], case["model_b_scores"]
    )

    assert result.first_auc == pytest.approx(case["auc_a"], abs=1e-12)
    assert result.second_auc == pytest.approx(case["auc_b"], abs=1e-12)
    assert result.first_variance == pytest.approx(case["variance_a"], abs=1e-12)
    assert result.second_variance == pytest.approx(case["variance_b"], abs=1e-12)
    assert result.covariance == pytest.approx(case["covariance"], abs=1e-12)
    assert result.auc_difference == pytest.approx(case["delta_auc"], abs=1e-12)
    assert result.difference_variance == pytest.approx(case["variance"], abs=1e-12)
    assert result.z_statistic == pytest.approx(case["z_statistic"], abs=1e-12)
    assert result.lower_ci == pytest.approx(case["lower"], abs=1e-12)
    assert result.upper_ci == pytest.approx(case["upper"], abs=1e-12)
    assert result.p_value == pytest.approx(case["p_value"], abs=1e-15)
    assert result.first_auc == pytest.approx(independent[0], abs=1e-12)
    assert result.second_auc == pytest.approx(independent[1], abs=1e-12)
    assert result.difference_variance == pytest.approx(independent[2], abs=1e-12)
    assert result.p_value == pytest.approx(independent[3], abs=1e-15)


def test_paired_delong_requires_exact_parent_alignment_and_matching_classes() -> None:
    first = _input([1, 1, 0, 0], [0.9, 0.8, 0.2, 0.1], parent_ids=["A", "B", "C", "D"])
    second = _input([1, 1, 0, 0], [0.8, 0.6, 0.4, 0.2], parent_ids=["A", "B", "X", "D"])

    with pytest.raises(DeLongInputError, match="aligned"):
        paired_delong_test(first, second)

    mismatched_class = _input([1, 0, 0, 0], [0.8, 0.6, 0.4, 0.2], parent_ids=["A", "B", "C", "D"])
    with pytest.raises(DeLongInputError, match="experimental class"):
        paired_delong_test(first, mismatched_class)


def test_delong_results_reject_persisted_forgery_and_model_copy_bypass() -> None:
    result = auc_confidence_interval(_input([0, 0, 1, 1], [0.1, 0.4, 0.35, 0.8]))
    payload = result.model_dump(mode="json")
    payload["delong_variance"] = 999.0

    with pytest.raises(ValidationError, match="derived"):
        DeLongRocAucCiResult.model_validate(payload)
    with pytest.raises(ValidationError, match="derived"):
        result.model_copy(update={"auc": 0.0})
    with pytest.raises(ValidationError):
        cast(Any, result).lower_ci = 0.0

    paired = paired_delong_test(
        _input([1, 1, 0, 0], [0.0, 0.0, 0.0, 0.0]),
        _input([1, 1, 0, 0], [0.0, 0.0, 0.0, 1.0]),
    )
    pair_payload = paired.model_dump(mode="json")
    pair_payload["p_value"] = 0.0
    with pytest.raises(ValidationError, match="derived"):
        DeLongPairwiseResult.model_validate(pair_payload)
    with pytest.raises(ValidationError):
        paired.model_copy(update={"auc_difference": 99.0})


def test_delong_honors_lower_direction_and_custom_confidence_without_score_mutation() -> None:
    higher = _input([0, 0, 1, 1], [0.1, 0.4, 0.35, 0.8])
    lower = _input(
        [0, 0, 1, 1],
        [9.9, 9.6, 9.65, 9.2],
        direction=ScoreDirection.LOWER_IS_BETTER,
    )

    higher_result = auc_confidence_interval(higher, confidence_level=0.9)
    lower_result = auc_confidence_interval(lower, confidence_level=0.9)

    assert lower_result.auc == higher_result.auc == pytest.approx(0.75)
    assert lower_result.delong_variance == higher_result.delong_variance
    assert lower_result.metric_id is None
    assert [sample.score for sample in lower.samples] == [9.9, 9.6, 9.65, 9.2]


def test_delong_excludes_missing_but_blocks_completed_no_hits() -> None:
    missing = _input(
        [1, 1, 1, 0, 0],
        [0.9, 0.8, None, 0.2, 0.1],
        parent_ids=["A", "B", "missing", "C", "D"],
        states=[
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.MISSING_FAILED,
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
        ],
    )
    result = auc_confidence_interval(missing)
    assert result.excluded_missing_failed_ids == ("missing",)
    assert result.included_parent_ids == ("A", "B", "C", "D")

    no_hit = _input(
        [1, 1, 0, 0],
        [0.9, 0.8, 0.2, None],
        states=[
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.NO_HIT,
        ],
    )
    with pytest.raises(DeLongInputError, match="no-hit"):
        auc_confidence_interval(no_hit)


def test_delong_guards_small_classes_direction_and_zero_variance_effects() -> None:
    with pytest.raises(DeLongInputError, match="at least two"):
        auc_confidence_interval(_input([1, 0, 0], [0.9, 0.2, 0.1]))
    with pytest.raises(DeLongInputError, match="confidence"):
        auc_confidence_interval(_input([1, 1, 0, 0], [0.9, 0.8, 0.2, 0.1]), True)  # type: ignore[arg-type]

    best = _input([1, 1, 0, 0], [1.0, 1.0, 0.0, 0.0])
    worst = _input([1, 1, 0, 0], [0.0, 0.0, 1.0, 1.0])
    with pytest.raises(DeLongDegenerateError, match="zero variance"):
        paired_delong_test(best, worst)

    identical = paired_delong_test(best, best)
    assert identical.z_statistic == 0.0
    assert identical.p_value == 1.0

    lower = _input(
        [1, 1, 0, 0],
        [0.0, 0.0, 1.0, 1.0],
        direction=ScoreDirection.LOWER_IS_BETTER,
    )
    with pytest.raises(DeLongInputError, match="same score direction"):
        paired_delong_test(best, lower)
