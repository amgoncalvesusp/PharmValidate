from __future__ import annotations

import math
import random
from collections.abc import Sequence
from statistics import median
from typing import Any, cast

import pytest
from pydantic import ValidationError
from rdkit.ML.Scoring.Scoring import CalcBEDROC
from sklearn.metrics import average_precision_score, roc_auc_score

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
from pharmvalidate.validation.bootstrap import (
    BootstrapInputError,
    BootstrapMetric,
    BootstrapMetricsResult,
    BootstrapMetricSummary,
    bootstrap_metrics,
)
from pharmvalidate.validation.robustness import (
    RobustnessResult,
    run_robustness_analysis,
)


def _input(
    labels: list[int],
    scores: Sequence[float | None],
    *,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
    states: list[ResultState] | None = None,
    parent_ids: list[str] | None = None,
) -> ValidationInput:
    states = states or [ResultState.VALID_SCORE] * len(labels)
    parent_ids = parent_ids or [f"P-{index + 1:03d}" for index in range(len(labels))]
    collapsed = []
    for index, (label, score, state, parent_id) in enumerate(
        zip(labels, scores, states, parent_ids, strict=True)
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


def _ranked(labels: list[int], scores: list[float]) -> tuple[list[int], list[float]]:
    ordered = sorted(
        zip(labels, scores, range(len(labels)), strict=True),
        key=lambda item: (-item[1], item[2]),
    )
    return [item[0] for item in ordered], [item[1] for item in ordered]


def _ef_at_fraction(labels: list[int], scores: list[float], fraction: float) -> float:
    ranked_labels, _ = _ranked(labels, scores)
    top_count = max(1, math.ceil(fraction * len(ranked_labels)))
    top_actives = sum(ranked_labels[:top_count])
    total_actives = sum(ranked_labels)
    return (top_actives / top_count) / (total_actives / len(ranked_labels))


def _bedroc(labels: list[int], scores: list[float], alpha: float) -> float:
    ranked_labels, _ = _ranked(labels, scores)
    return CalcBEDROC([[label] for label in ranked_labels], 0, alpha)


def _percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    rank = (len(ordered) - 1) * quantile
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _independent_bootstrap(
    labels: list[int],
    scores: list[float],
    *,
    replicates: int,
    seed: int,
    confidence_level: float,
    alpha: float,
) -> dict[str, dict[str, object]]:
    rng = random.Random(seed)
    active_indices = [index for index, label in enumerate(labels) if label == 1]
    decoy_indices = [index for index, label in enumerate(labels) if label == 0]
    metric_values: dict[str, list[float]] = {
        "pharmvalidate.metric.roc_auc.v1": [],
        "pharmvalidate.metric.average_precision.v1": [],
        "pharmvalidate.metric.ef_1_percent.v1": [],
        "pharmvalidate.metric.ef_5_percent.v1": [],
        "pharmvalidate.metric.bedroc.v1": [],
    }
    for _ in range(replicates):
        replicate_indices = [
            *rng.choices(active_indices, k=len(active_indices)),
            *rng.choices(decoy_indices, k=len(decoy_indices)),
        ]
        replicate_labels = [labels[index] for index in replicate_indices]
        replicate_scores = [scores[index] for index in replicate_indices]
        metric_values["pharmvalidate.metric.roc_auc.v1"].append(
            roc_auc_score(replicate_labels, replicate_scores)
        )
        metric_values["pharmvalidate.metric.average_precision.v1"].append(
            average_precision_score(replicate_labels, replicate_scores)
        )
        metric_values["pharmvalidate.metric.ef_1_percent.v1"].append(
            _ef_at_fraction(replicate_labels, replicate_scores, 0.01)
        )
        metric_values["pharmvalidate.metric.ef_5_percent.v1"].append(
            _ef_at_fraction(replicate_labels, replicate_scores, 0.05)
        )
        metric_values["pharmvalidate.metric.bedroc.v1"].append(
            _bedroc(replicate_labels, replicate_scores, alpha)
        )
    alpha_tail = (1 - confidence_level) / 2
    return {
        metric_id: {
            "values": tuple(values),
            "median": median(values),
            "lower": _percentile(values, alpha_tail),
            "upper": _percentile(values, 1 - alpha_tail),
        }
        for metric_id, values in metric_values.items()
    }


def test_bootstrap_metrics_match_independent_seeded_oracle() -> None:
    labels = [1, 1, 1, 1, 0, 0, 0, 0]
    scores = [0.95, 0.6, 0.4, 0.2, 0.9, 0.7, 0.3, 0.1]
    expected = _independent_bootstrap(
        labels,
        scores,
        replicates=50,
        seed=17,
        confidence_level=0.95,
        alpha=20.0,
    )

    result = bootstrap_metrics(_input(labels, scores), replicates=50, seed=17)

    assert result.replicates == 50
    summaries = {summary.metric_id: summary for summary in result.metric_summaries}
    assert set(summaries) == set(expected)
    for metric_id, oracle in expected.items():
        summary = summaries[metric_id]
        assert summary.values == pytest.approx(oracle["values"], abs=1e-12)
        assert summary.median == pytest.approx(oracle["median"], abs=1e-12)
        assert summary.lower_ci == pytest.approx(oracle["lower"], abs=1e-12)
        assert summary.upper_ci == pytest.approx(oracle["upper"], abs=1e-12)
        assert summary.failed_replicates == 0


def test_robustness_analysis_exposes_required_metrics_and_default_replicate_count() -> None:
    result = run_robustness_analysis(
        _input([1, 1, 1, 0, 0, 0], [0.9, 0.8, 0.7, 0.3, 0.2, 0.1]),
        seed=11,
    )

    assert result.replicates == 2000
    assert [summary.metric_id for summary in result.metric_summaries] == [
        "pharmvalidate.metric.roc_auc.v1",
        "pharmvalidate.metric.average_precision.v1",
        "pharmvalidate.metric.ef_1_percent.v1",
        "pharmvalidate.metric.ef_5_percent.v1",
        "pharmvalidate.metric.bedroc.v1",
    ]
    assert all(summary.failed_replicates == 0 for summary in result.metric_summaries)


def test_bootstrap_rejects_invalid_settings_and_persisted_forgery() -> None:
    data = _input([1, 1, 0, 0], [0.9, 0.8, 0.2, 0.1])

    with pytest.raises(BootstrapInputError, match="replicates"):
        bootstrap_metrics(data, replicates=0)
    with pytest.raises(BootstrapInputError, match="confidence"):
        bootstrap_metrics(data, confidence_level=1.0)
    with pytest.raises(BootstrapInputError, match="seed"):
        bootstrap_metrics(data, seed=True)  # type: ignore[arg-type]

    result = bootstrap_metrics(data, replicates=10, seed=5)
    payload = result.model_dump(mode="json")
    payload["metric_summaries"][0]["median"] = 0.0
    with pytest.raises(ValidationError, match="derived"):
        BootstrapMetricsResult.model_validate(payload)
    with pytest.raises(ValidationError, match="derived"):
        result.model_copy(update={"replicates": 9})

    summary = result.metric_summaries[0]
    summary_payload = summary.model_dump(mode="json")
    summary_payload["failed_replicates"] = 99
    with pytest.raises(ValidationError, match="derived"):
        BootstrapMetricSummary.model_validate(summary_payload)

    robustness = run_robustness_analysis(data, replicates=10, seed=5)
    robustness_payload = robustness.model_dump(mode="json")
    robustness_payload["metric_summaries"][0]["upper_ci"] = 0.0
    with pytest.raises(ValidationError, match="derived"):
        RobustnessResult.model_validate(robustness_payload)
    with pytest.raises(ValidationError):
        cast(Any, robustness).metric_summaries = ()


def test_bootstrap_tracks_no_hit_failures_and_excludes_missing_evidence() -> None:
    data = _input(
        [1, 1, 0, 0, 1],
        [None, None, 0.8, 0.2, None],
        states=[
            ResultState.NO_HIT,
            ResultState.NO_HIT,
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.MISSING_FAILED,
        ],
        parent_ids=["active-a", "active-b", "decoy-a", "decoy-b", "missing"],
    )
    result = bootstrap_metrics(data, replicates=12, seed=3)
    summaries = {summary.metric: summary for summary in result.metric_summaries}

    assert result.excluded_missing_failed_ids == ("missing",)
    assert summaries[BootstrapMetric.ROC_AUC].values == ()
    assert summaries[BootstrapMetric.ROC_AUC].failed_replicates == 12
    assert summaries[BootstrapMetric.ROC_AUC].failure_reasons[0].code == (
        "completed_no_hit_unsupported"
    )
    assert all(
        summary.successful_replicates == 12
        for metric, summary in summaries.items()
        if metric is not BootstrapMetric.ROC_AUC
    )


def test_bootstrap_honors_direction_and_explicit_pr_auc_metric() -> None:
    higher = _input([1, 1, 0, 0], [0.9, 0.4, 0.8, 0.1])
    lower = _input(
        [1, 1, 0, 0],
        [0.1, 0.6, 0.2, 0.9],
        direction=ScoreDirection.LOWER_IS_BETTER,
    )
    metrics = (BootstrapMetric.ROC_AUC, BootstrapMetric.PR_AUC)
    higher_result = bootstrap_metrics(higher, replicates=20, seed=9, metrics=metrics)
    lower_result = bootstrap_metrics(lower, replicates=20, seed=9, metrics=metrics)

    assert [summary.values for summary in lower_result.metric_summaries] == [
        summary.values for summary in higher_result.metric_summaries
    ]
    assert lower_result.metric_summaries[1].metric_id == (
        "pharmvalidate.metric.pr_auc_trapezoidal.v1"
    )

    with pytest.raises(BootstrapInputError, match="unique"):
        bootstrap_metrics(higher, metrics=(BootstrapMetric.ROC_AUC,) * 2)
    with pytest.raises(BootstrapInputError, match="bedroc_alpha"):
        bootstrap_metrics(higher, bedroc_alpha=math.inf)
