from __future__ import annotations

import math
from collections.abc import Sequence

import pytest
from pydantic import ValidationError
from rdkit.ML.Scoring.Scoring import CalcBEDROC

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
from pharmvalidate.validation.bedroc import BedrocResult, calculate_bedroc
from pharmvalidate.validation.enrichment import (
    DEFAULT_ENRICHMENT_FRACTIONS,
    EnrichmentInputError,
    EnrichmentResult,
    calculate_enrichment,
)
from pharmvalidate.validation.pharmacophore_metrics import (
    MetricUnavailableError,
    PharmacophoreMetricResult,
    calculate_aac,
    calculate_pharmacophore_metrics,
    get_aac_status,
)


def _input(
    labels: Sequence[int],
    scores: Sequence[float | None],
    *,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
    states: Sequence[ResultState] | None = None,
    parent_ids: Sequence[str] | None = None,
) -> ValidationInput:
    states = states or [ResultState.VALID_SCORE] * len(labels)
    parent_ids = parent_ids or [f"P-{index + 1:03d}" for index in range(len(labels))]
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


def _ranking_from_active_ranks(size: int, active_ranks: set[int]) -> ValidationInput:
    labels = [int(rank in active_ranks) for rank in range(1, size + 1)]
    scores = [float(size - rank + 1) for rank in range(1, size + 1)]
    return _input(labels, scores)


def test_default_enrichment_factors_match_frozen_manual_oracle() -> None:
    result = calculate_enrichment(_ranking_from_active_ranks(100, {1, 2, 5, 10, 50}))

    assert result.requested_fractions == DEFAULT_ENRICHMENT_FRACTIONS
    assert [entry.top_count for entry in result.entries] == [1, 2, 5, 10]
    assert [entry.active_count for entry in result.entries] == [1, 2, 3, 4]
    assert [entry.enrichment_factor for entry in result.entries] == pytest.approx(
        [20.0, 20.0, 12.0, 8.0]
    )


def test_enrichment_uses_ceil_minimum_one_and_deterministic_tie_order() -> None:
    data = _input(
        [1, 0, 1, 0, 0],
        [10.0, 10.0, None, None, None],
        states=[
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.NO_HIT,
            ResultState.NO_HIT,
            ResultState.MISSING_FAILED,
        ],
        parent_ids=["B-active", "A-decoy", "B-nohit-active", "A-nohit-decoy", "failed"],
    )
    result = calculate_enrichment(data, fractions=(0.01, 0.25, 1.0))

    assert result.included_sample_count == 4
    assert result.ranked_parent_ids == (
        "A-decoy",
        "B-active",
        "A-nohit-decoy",
        "B-nohit-active",
    )
    assert result.entries[0].top_count == 1
    assert result.entries[0].active_count == 0
    assert result.completed_no_hit_ids == ("A-nohit-decoy", "B-nohit-active")
    assert result.excluded_missing_failed_ids == ("failed",)


@pytest.mark.parametrize(
    ("labels", "expected_order"),
    [
        ([1, 1, 0, 0, 0, 0], [1, 1, 0, 0, 0, 0]),
        ([0, 0, 0, 0, 1, 1], [0, 0, 0, 0, 1, 1]),
        ([0, 1, 0, 0, 1, 0], [0, 1, 0, 0, 1, 0]),
    ],
)
def test_bedroc_matches_rdkit_for_perfect_reverse_and_fixed_random_ranking(
    labels: list[int], expected_order: list[int]
) -> None:
    data = _input(labels, list(reversed(range(1, len(labels) + 1))))
    result = calculate_bedroc(data, alpha=20.0)
    rdkit_rows = [[label] for label in expected_order]

    assert result.value == pytest.approx(CalcBEDROC(rdkit_rows, 0, 20.0), abs=1e-12)
    assert result.alpha == 20.0
    assert result.display_label == "BEDROC (alpha=20)"


def test_bedroc_matches_frozen_active_rank_oracle() -> None:
    result = calculate_bedroc(_ranking_from_active_ranks(10, {1, 4}), alpha=20.0)

    assert result.active_ranks == (1, 4)
    assert result.value == pytest.approx(0.882980342483294, abs=1e-12)


def test_bedroc_handles_registry_edge_classes_and_extreme_positive_alpha() -> None:
    no_actives = calculate_bedroc(_input([0, 0], [2.0, 1.0]), alpha=20.0)
    all_actives = calculate_bedroc(_input([1, 1], [2.0, 1.0]), alpha=20.0)
    near_zero = calculate_bedroc(_input([1, 0, 1, 0], [4.0, 3.0, 2.0, 1.0]), alpha=1e-12)
    very_large = calculate_bedroc(_input([1, 0, 1, 0], [4.0, 3.0, 2.0, 1.0]), alpha=1e6)

    assert no_actives.value == 0.0
    assert all_actives.value == 1.0
    assert near_zero.value == pytest.approx(0.75, abs=1e-12)
    assert near_zero.display_label == "BEDROC (alpha=1e-12)"
    assert 0.0 <= very_large.value <= 1.0


def test_bedroc_uses_stable_normalization_for_high_prevalence() -> None:
    database_size = 1000
    active_ranks = tuple(rank for rank in range(1, database_size + 1) if rank != 501)

    # Independently evaluated from the frozen registry formula with Decimal(100).
    expected = 0.5017492445716571

    from pharmvalidate.validation.bedroc import _bedroc_from_ranks

    assert _bedroc_from_ranks(database_size, active_ranks, 0.01) == pytest.approx(
        expected, abs=1e-15
    )


def test_bedroc_keeps_completed_no_hits_at_deterministic_worst_ranks() -> None:
    data = _input(
        [0, 1, 1, 0],
        [3.0, 2.0, None, None],
        states=[
            ResultState.VALID_SCORE,
            ResultState.VALID_SCORE,
            ResultState.NO_HIT,
            ResultState.NO_HIT,
        ],
        parent_ids=["scored-decoy", "scored-active", "Z-nohit-active", "A-nohit-decoy"],
    )
    result = calculate_bedroc(data, alpha=20.0)

    assert result.ranked_parent_ids == (
        "scored-decoy",
        "scored-active",
        "A-nohit-decoy",
        "Z-nohit-active",
    )
    assert result.active_ranks == (2, 4)
    assert result.completed_no_hit_ids == ("A-nohit-decoy", "Z-nohit-active")


def test_ya_gh_and_aac_status_match_frozen_registry() -> None:
    result = calculate_pharmacophore_metrics(
        database_size=10,
        total_active_count=3,
        selected_count=2,
        selected_active_count=2,
    )

    assert result.yield_of_actives == 1.0
    assert result.gh_score == pytest.approx(11 / 12)
    assert result.yield_of_actives_metric_id == "pharmvalidate.metric.yield_of_actives.v1"
    assert result.gh_metric_id == "pharmvalidate.metric.gh.v1"
    assert result.aac_status == get_aac_status()
    assert result.aac_status.availability == "blocked"
    assert result.aac_status.value is None
    assert "ambiguous" in result.aac_status.reason
    with pytest.raises(MetricUnavailableError, match="blocked"):
        calculate_aac()


@pytest.mark.parametrize("bad_fraction", [True, "0.01", 0.0, -0.1, 1.1, math.nan])
def test_enrichment_rejects_invalid_or_coerced_fractions(bad_fraction: object) -> None:
    with pytest.raises(EnrichmentInputError):
        calculate_enrichment(_input([1, 0], [2.0, 1.0]), fractions=(bad_fraction,))  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_alpha", [True, "20", 0.0, -1.0, math.nan, math.inf])
def test_bedroc_rejects_invalid_or_coerced_alpha(bad_alpha: object) -> None:
    with pytest.raises(ValueError, match="alpha"):
        calculate_bedroc(_input([1, 0], [2.0, 1.0]), alpha=bad_alpha)  # type: ignore[arg-type]


def test_count_metrics_reject_booleans_and_impossible_domains() -> None:
    with pytest.raises(ValueError, match="integer"):
        calculate_pharmacophore_metrics(True, 3, 2, 2)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="D > A > 0"):
        calculate_pharmacophore_metrics(3, 3, 2, 2)
    with pytest.raises(ValueError, match="selected"):
        calculate_pharmacophore_metrics(10, 3, 2, 3)
    with pytest.raises(ValueError, match="selected decoy"):
        calculate_pharmacophore_metrics(10, 3, 9, 1)


def test_count_metrics_accept_exact_available_decoy_boundary() -> None:
    result = calculate_pharmacophore_metrics(10, 3, 9, 2)

    assert result.selected_count - result.selected_active_count == 7
    assert result.gh_score == 0.0


def test_persisted_metric_results_reject_forgery_and_model_copy_bypass() -> None:
    data = _ranking_from_active_ranks(10, {1, 4})
    enrichment = calculate_enrichment(data)
    enrichment_payload = enrichment.model_dump(mode="json")
    enrichment_payload["entries"][0]["enrichment_factor"] = 999.0
    with pytest.raises(ValidationError, match="derived"):
        EnrichmentResult.model_validate(enrichment_payload)
    with pytest.raises(ValidationError, match="derived"):
        enrichment.model_copy(update={"ranked_parent_ids": ("forged",)})

    bedroc = calculate_bedroc(data, alpha=20.0)
    bedroc_payload = bedroc.model_dump(mode="json")
    bedroc_payload["value"] = 0.0
    with pytest.raises(ValidationError, match="derived"):
        BedrocResult.model_validate(bedroc_payload)
    with pytest.raises(ValidationError, match="alpha"):
        bedroc.model_copy(update={"alpha": True})

    counts = calculate_pharmacophore_metrics(10, 3, 2, 2)
    count_payload = counts.model_dump(mode="json")
    count_payload["gh_score"] = 0.0
    with pytest.raises(ValidationError, match="derived"):
        PharmacophoreMetricResult.model_validate(count_payload)
