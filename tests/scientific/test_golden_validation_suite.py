"""Release regression against independently frozen outputs, never self-generated truth."""

from __future__ import annotations

import ast
import json
from hashlib import sha256
from pathlib import Path

import pytest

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
from pharmvalidate.validation.bedroc import calculate_bedroc
from pharmvalidate.validation.classification import (
    classification_from_predictions,
    classify_at_threshold,
    classify_by_hit_status,
)
from pharmvalidate.validation.comparison import compare_models
from pharmvalidate.validation.delong import auc_confidence_interval
from pharmvalidate.validation.enrichment import calculate_enrichment
from pharmvalidate.validation.pharmacophore_metrics import (
    MetricUnavailableError,
    calculate_aac,
    calculate_pharmacophore_metrics,
)
from pharmvalidate.validation.pr import run_pr_analysis
from pharmvalidate.validation.roc import InsufficientRankingDataError, run_roc_analysis

GOLDEN = Path(__file__).parent / "golden"
CORPUS = json.loads((GOLDEN / "validation_oracles.json").read_text(encoding="utf-8"))
CASES = CORPUS["scenarios"]
TOLERANCE = 1e-12


def _input(case, model):
    ids, labels = case["parent_ids"], case["labels"]
    scores = case["models"][model]["scores"]
    states = case.get("states", ["valid_score"] * len(labels))
    fingerprint = sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()
    observations = []
    for index, (parent, label, score, state) in enumerate(
        zip(ids, labels, scores, states, strict=True)
    ):
        observations.append(
            PharmacophoreObservation(
                parent_molecule_id=parent,
                experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
                score=score,
                result_state=ResultState(state),
                hit_status={
                    "valid_score": HitStatus.HIT,
                    "no_hit": HitStatus.NO_HIT,
                    "missing_failed": HitStatus.UNKNOWN,
                }[state],
                score_direction=ScoreDirection.HIGHER_IS_BETTER,
                source_provenance=PharmacophoreSourceProvenance(
                    source_path="validation_oracles.json",
                    source_sha256=fingerprint,
                    source_format=DatasetSourceFormat.CSV,
                    header_row=1,
                    source_row_number=index + 2,
                    adapter_name="golden",
                    adapter_version="1",
                    adapter_schema_version="1",
                    score_direction=ScoreDirection.HIGHER_IS_BETTER,
                    column_mapping=ColumnMapping(
                        molecule_id="id",
                        experimental_class="class",
                        score="score",
                        result_state="state",
                    ),
                ),
            )
        )
    return ValidationInput.from_parent_results(
        collapse_to_parent(observations, AggregationPolicy())
    )


def _assert_classification(result, expected):
    for metric, value in expected.items():
        actual = getattr(result, metric)
        if value is None:
            assert actual is None, metric
        else:
            assert actual == pytest.approx(value, rel=0, abs=TOLERANCE), metric


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_frozen_scenario_metrics(case):
    for name, model in case["models"].items():
        expected = model["expected"]
        if case["id"] == "binary_only":
            classes = tuple(
                DatasetClass.ACTIVE if label else DatasetClass.DECOY for label in case["labels"]
            )
            metrics = classification_from_predictions(
                case["parent_ids"], classes, case["predicted_hits"]
            )
            _assert_classification(metrics, expected["classification"])
            assert expected["roc_auc"] is None and expected["bedroc"] is None
        else:
            data = _input(case, name)
            _assert_rank_metrics(data, expected)
            metrics = (
                classify_by_hit_status(data)
                if "states" in case
                else classify_at_threshold(data, case["threshold"])
            )
            _assert_classification(metrics, expected["classification"])
            assert list(metrics.excluded_missing_failed_ids) == case.get("excluded_ids", [])
        counts = expected["hit_list_counts"]
        result = calculate_pharmacophore_metrics(*counts)
        assert result.yield_of_actives == pytest.approx(expected["ya"], rel=0, abs=TOLERANCE)
        assert result.gh_score == pytest.approx(expected["gh"], rel=0, abs=TOLERANCE)
        assert result.aac_status.value is None
        assert result.aac_status.availability == expected["aac"]["status"] == "blocked"
        with pytest.raises(MetricUnavailableError, match="blocked"):
            calculate_aac(*counts)


def _assert_rank_metrics(data, expected):
    if expected["roc_auc"] is None:
        with pytest.raises(InsufficientRankingDataError, match="no-hit"):
            run_roc_analysis(data)
    else:
        roc = run_roc_analysis(data)
        assert roc.requested_direction_auc == pytest.approx(
            expected["roc_auc"], rel=0, abs=TOLERANCE
        )
        ci = auc_confidence_interval(data)
        assert [ci.lower_ci, ci.upper_ci, ci.delong_variance] == pytest.approx(
            expected["ci95"], rel=0, abs=TOLERANCE
        )
    pr = run_pr_analysis(data)
    assert pr.average_precision == pytest.approx(expected["ap"], rel=0, abs=TOLERANCE)
    assert pr.pr_auc == pytest.approx(expected["pr_auc"], rel=0, abs=TOLERANCE)
    ef = calculate_enrichment(data)
    assert [entry.enrichment_factor for entry in ef.entries] == pytest.approx(
        expected["ef"], rel=0, abs=TOLERANCE
    )
    assert calculate_bedroc(data, alpha=20.0).value == pytest.approx(
        expected["bedroc"], rel=0, abs=TOLERANCE
    )


def test_paired_models_share_exact_parent_ids_and_match_frozen_covariance_oracle():
    case = next(case for case in CASES if case["id"] == "multiple_models")
    result = compare_models(
        {name: _input(case, name) for name in case["models"]}, correction="holm"
    )
    for comparison, expected in zip(result.pairwise, case["pairwise"], strict=True):
        assert [comparison.first_model, comparison.second_model] == expected["models"]
        assert comparison.raw_p_value == pytest.approx(expected["p"], rel=0, abs=TOLERANCE)
        assert comparison.adjusted_p_value == pytest.approx(
            expected["holm_p"], rel=0, abs=TOLERANCE
        )
        assert comparison.auc_difference == pytest.approx(
            expected["delta_auc"], rel=0, abs=TOLERANCE
        )


def test_oracle_registry_has_seven_scenarios_and_no_self_oracle_generator():
    assert {case["id"] for case in CASES} == {
        "perfect",
        "reverse",
        "deterministic_random",
        "tied_scores_no_hits",
        "strong_imbalance",
        "multiple_models",
        "binary_only",
    }
    metadata = CORPUS["provenance"]
    assert metadata["versions"]["scikit-learn"] and metadata["versions"]["rdkit"]
    assert "generate_oracles.py" in metadata["command"]
    assert all(source["url"].startswith("https://") for source in metadata["sources"])
    tree = ast.parse((GOLDEN / "generate_oracles.py").read_text(encoding="utf-8"))
    modules = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    modules.extend(
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    )
    assert not any(module and module.startswith("pharmvalidate") for module in modules)
