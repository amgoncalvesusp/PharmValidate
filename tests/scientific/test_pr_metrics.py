from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

import pytest
from pydantic import ValidationError
from sklearn.metrics import auc, average_precision_score, precision_recall_curve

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
from pharmvalidate.domain.validation import ValidationInput, ValidationWarningCode
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.pr import PrResult, run_pr_analysis
from pharmvalidate.validation.roc import InsufficientRankingDataError


def _input(
    labels: Sequence[int],
    scores: Sequence[float | None],
    *,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
    states: Sequence[ResultState] | None = None,
    parent_ids: Sequence[str] | None = None,
) -> ValidationInput:
    states = states or [ResultState.VALID_SCORE] * len(labels)
    parent_ids = parent_ids or [f"P-{index:03d}" for index in range(len(labels))]
    collapsed = []
    for index, (label, score, state, parent_id) in enumerate(
        zip(labels, scores, states, parent_ids, strict=True)
    ):
        statuses = {
            ResultState.VALID_SCORE: HitStatus.HIT,
            ResultState.NO_HIT: HitStatus.NO_HIT,
            ResultState.MISSING_FAILED: HitStatus.UNKNOWN,
        }
        observation = PharmacophoreObservation(
            parent_molecule_id=parent_id,
            experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
            score=score,
            hit_status=statuses[state],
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


def test_pr_curve_ap_and_trapezoidal_area_match_sklearn_oracle() -> None:
    labels = [0, 0, 1, 1]
    scores = [0.1, 0.4, 0.35, 0.8]
    result = run_pr_analysis(_input(labels, scores))
    precision, recall, thresholds = precision_recall_curve(labels, scores)

    assert [point.precision for point in result.points] == pytest.approx(precision)
    assert [point.recall for point in result.points] == pytest.approx(recall)
    assert [point.threshold for point in result.points[:-1]] == pytest.approx(thresholds)
    assert result.points[-1].threshold is None
    assert result.average_precision == pytest.approx(average_precision_score(labels, scores))
    assert result.pr_auc == pytest.approx(auc(recall, precision))
    assert result.average_precision == pytest.approx(5 / 6)
    assert result.pr_auc == pytest.approx(19 / 24)
    assert result.average_precision != result.pr_auc
    assert result.average_precision_label == "Average Precision"
    assert result.pr_auc_label == "PR-AUC"


def test_pr_honors_lower_is_better_without_changing_source_scores() -> None:
    higher = run_pr_analysis(_input([1, 0, 1, 0], [9.0, 7.0, 5.0, 1.0]))
    lower_data = _input(
        [1, 0, 1, 0],
        [1.0, 3.0, 5.0, 9.0],
        direction=ScoreDirection.LOWER_IS_BETTER,
    )
    lower = run_pr_analysis(lower_data)

    assert lower.average_precision == higher.average_precision
    assert [sample.score for sample in lower_data.samples] == [1.0, 3.0, 5.0, 9.0]


def test_completed_no_hits_form_an_explicit_worst_tie_and_missing_is_traced() -> None:
    data = _input(
        [1, 0, 1, 0, 1],
        [3.0, 2.0, None, None, None],
        states=[
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.NO_HIT,
            ResultState.NO_HIT,
            ResultState.MISSING_FAILED,
        ],
        parent_ids=["scored-active", "scored-decoy", "nohit-active", "nohit-decoy", "failed"],
    )
    result = run_pr_analysis(data)

    assert result.included_sample_count == 4
    assert result.completed_no_hit_ids == ("nohit-active", "nohit-decoy")
    assert result.excluded_missing_failed_ids == ("failed",)
    assert result.points[0].threshold_kind == "completed_no_hit"
    assert result.points[0].group_parent_ids == ("nohit-active", "nohit-decoy")
    assert result.average_precision == pytest.approx(0.75)
    assert any(
        warning.code is ValidationWarningCode.MISSING_FAILED_EXCLUDED for warning in result.warnings
    )


def test_pr_rejects_binary_only_or_positive_free_input() -> None:
    binary_only = _input(
        [1, 0],
        [None, None],
        states=[ResultState.NO_HIT, ResultState.NO_HIT],
    )
    with pytest.raises(InsufficientRankingDataError, match="continuous"):
        run_pr_analysis(binary_only)

    with pytest.raises(InsufficientRankingDataError, match="positive"):
        run_pr_analysis(_input([0, 0], [2.0, 1.0]))


def test_pr_result_is_immutable_and_rejects_persisted_forgery() -> None:
    result = run_pr_analysis(_input([1, 0, 1, 0], [4.0, 3.0, 2.0, 1.0]))
    payload = result.model_dump(mode="json")
    payload["average_precision"] = 0.123

    with pytest.raises(ValidationError, match="derived"):
        PrResult.model_validate(payload)
    with pytest.raises(ValidationError, match="derived"):
        result.model_copy(update={"pr_auc": 0.123})
    with pytest.raises(ValidationError):
        cast(Any, result).points = ()
