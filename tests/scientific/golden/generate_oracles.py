"""Independent audit generator. Prints JSON; never imports the application or updates fixtures.

ROC/AP/PR use scikit-learn, BEDROC uses RDKit, DeLong uses a NumPy pairwise
indicator matrix, and count formulas use exact rational arithmetic.
"""

from __future__ import annotations

import json
import math
import platform
import random
from fractions import Fraction
from itertools import combinations
from statistics import NormalDist

import numpy as np
import rdkit
import sklearn
from rdkit.ML.Scoring.Scoring import CalcBEDROC
from sklearn.metrics import auc, average_precision_score, precision_recall_curve, roc_auc_score


def _scenario(name, labels, scores, **extra):
    return {
        "id": name,
        "parent_ids": [f"P-{i:03d}" for i in range(len(labels))],
        "labels": labels,
        "models": {"model": {"scores": scores}},
        "threshold": len(labels) / 2,
        **extra,
    }


def _components(labels, scores):
    labels, scores = np.asarray(labels), np.asarray(scores)
    active, decoy = scores[labels == 1], scores[labels == 0]
    differences = active[:, None] - decoy[None, :]
    matrix = (differences > 0).astype(float) + (differences == 0) * 0.5
    return matrix.mean(axis=1), matrix.mean(axis=0)


def _variance(first, second):
    return float(np.var(first, ddof=1) / len(first) + np.var(second, ddof=1) / len(second))


def _ci(labels, scores):
    first, second = _components(labels, scores)
    value, variance = float(np.mean(first)), _variance(first, second)
    radius = NormalDist().inv_cdf(0.975) * math.sqrt(variance)
    return [max(0.0, value - radius), min(1.0, value + radius), variance]


def _ratio(numerator, denominator):
    return float(Fraction(numerator, denominator)) if denominator else None


def _confusion(labels, predicted):
    tp = sum(y == 1 and p for y, p in zip(labels, predicted, strict=True))
    tn = sum(y == 0 and not p for y, p in zip(labels, predicted, strict=True))
    fp = sum(y == 0 and p for y, p in zip(labels, predicted, strict=True))
    fn = sum(y == 1 and not p for y, p in zip(labels, predicted, strict=True))
    sensitivity, specificity = _ratio(tp, tp + fn), _ratio(tn, tn + fp)
    assert sensitivity is not None and specificity is not None
    mcc_denominator = (tp + fp) * (tp + fn) * (tn + fp) * (tn + fn)
    return {
        "tp": tp,
        "tn": tn,
        "fp": fp,
        "fn": fn,
        "sensitivity": sensitivity,
        "specificity": specificity,
        "precision": _ratio(tp, tp + fp),
        "negative_predictive_value": _ratio(tn, tn + fn),
        "accuracy": _ratio(tp + tn, len(labels)),
        "balanced_accuracy": (sensitivity + specificity) / 2,
        "f1": _ratio(2 * tp, 2 * tp + fp + fn),
        "matthews_correlation_coefficient": (tp * tn - fp * fn) / math.sqrt(mcc_denominator)
        if mcc_denominator
        else None,
        "false_positive_rate": _ratio(fp, fp + tn),
        "false_negative_rate": _ratio(fn, fn + tp),
        "youden_j": sensitivity + specificity - 1,
    }


def _count_metrics(size, active, selected, found):
    ya = Fraction(found, selected)
    gh = Fraction(found * (3 * active + selected), 4 * selected * active) * Fraction(
        size - active - selected + found, size - active
    )
    return {
        "hit_list_counts": [size, active, selected, found],
        "ya": float(ya),
        "gh": float(gh),
        "aac": {
            "status": "blocked",
            "value": None,
            "reason": "AAC definition unresolved; never substitute AUAC.",
        },
    }


def _binary_expected(case):
    labels, predictions = case["labels"], case["predicted_hits"]
    selected = sum(predictions)
    found = sum(y and p for y, p in zip(labels, predictions, strict=True))
    return {
        "roc_auc": None,
        "ci95": None,
        "ap": None,
        "pr_auc": None,
        "ef": None,
        "bedroc": None,
        "unavailable_reason": "No continuous scores exist; binary hit evidence is not a ranking.",
        "classification": _confusion(labels, predictions),
        **_count_metrics(len(labels), sum(labels), selected, found),
    }


def _mixed_pr(rows):
    # Distinct scored ties form groups; all completed no-hits form a final group.
    keys = list(dict.fromkeys((row[3], row[2]) for row in rows))
    cumulative = active = 0
    precision, recall = [Fraction(1)], [Fraction(0)]
    total = sum(row[1] for row in rows)
    for state, score in keys:
        group = [row for row in rows if (row[3], row[2]) == (state, score)]
        active += sum(row[1] for row in group)
        cumulative += len(group)
        precision.append(Fraction(active, cumulative))
        recall.append(Fraction(active, total))
    ap = sum((recall[i] - recall[i - 1]) * precision[i] for i in range(1, len(keys) + 1))
    area = sum(
        (recall[i] - recall[i - 1]) * (precision[i] + precision[i - 1]) / 2
        for i in range(1, len(keys) + 1)
    )
    return float(ap), float(area)


def _expected(case, scores):
    states = case.get("states", ["valid_score"] * len(scores))
    rows = [
        (parent, label, score, state)
        for parent, label, score, state in zip(
            case["parent_ids"], case["labels"], scores, states, strict=True
        )
        if state != "missing_failed"
    ]
    ranked = sorted(rows, key=lambda row: (row[3] != "valid_score", -(row[2] or 0), row[0]))
    labels, valid_scores = [row[1] for row in rows], [row[2] for row in rows]
    size, active = len(rows), sum(labels)
    no_hits = any(row[3] == "no_hit" for row in rows)
    if no_hits:
        roc, ci = None, None
        ap, pr_area = _mixed_pr(ranked)
        predictions = [row[3] == "valid_score" for row in rows]
    else:
        roc, ci = float(roc_auc_score(labels, valid_scores)), _ci(labels, valid_scores)
        ap = float(average_precision_score(labels, valid_scores))
        precision, recall, _ = precision_recall_curve(labels, valid_scores)
        pr_area = float(auc(recall, precision))
        predictions = [score >= case["threshold"] for score in valid_scores]
    cutoffs = [math.ceil(Fraction(percent, 100) * size) for percent in (1, 2, 5, 10)]
    ef = [
        float(Fraction(sum(row[1] for row in ranked[:cutoff]) * size, cutoff * active))
        for cutoff in cutoffs
    ]
    selected = max(1, math.ceil(Fraction(size, 4)))
    found = sum(row[1] for row in ranked[:selected])
    return {
        "roc_auc": roc,
        "ci95": ci,
        "ap": ap,
        "pr_auc": pr_area,
        "ef": ef,
        "bedroc": float(CalcBEDROC([[row[1]] for row in ranked], 0, 20.0)),
        "classification": _confusion(labels, predictions),
        "unavailable_reason": (
            "ROC and DeLong CI require continuous scores; " "no-hit observations remain unscored."
        )
        if no_hits
        else None,
        **_count_metrics(size, active, selected, found),
    }


def _pairwise(case):
    pairs = []
    for first, second in combinations(sorted(case["models"]), 2):
        a = _components(case["labels"], case["models"][first]["scores"])
        b = _components(case["labels"], case["models"][second]["scores"])
        difference = float(a[0].mean() - b[0].mean())
        variance = _variance(a[0] - b[0], a[1] - b[1])
        p_value = (
            math.erfc(abs(difference) / math.sqrt(2 * variance))
            if variance
            else float(difference == 0)
        )
        pairs.append({"models": [first, second], "p": p_value, "delta_auc": difference})
    maximum = 0.0
    for position, index in enumerate(
        sorted(range(len(pairs)), key=lambda index: pairs[index]["p"])
    ):
        maximum = max(maximum, min(1.0, (len(pairs) - position) * pairs[index]["p"]))
        pairs[index]["holm_p"] = maximum
    return pairs


def generate():
    labels = [1, 1, 1, 0, 0, 0]
    cases = [
        _scenario("perfect", labels, [6, 5, 4, 3, 2, 1]),
        _scenario("reverse", labels, [1, 2, 3, 4, 5, 6]),
        _scenario(
            "deterministic_random",
            [1] * 10 + [0] * 10,
            random.Random(137).sample(range(1, 21), 20),
            random_seed=137,
        ),
        _scenario(
            "tied_scores_no_hits",
            [1, 0, 1, 0, 1, 0, 1, 0],
            [8, 8, 4, 4, None, None, None, None],
            states=["valid_score"] * 4 + ["no_hit"] * 2 + ["missing_failed"] * 2,
            excluded_ids=["P-006", "P-007"],
        ),
        _scenario(
            "strong_imbalance",
            [int(rank in {1, 100}) for rank in range(1, 201)],
            list(range(200, 0, -1)),
        ),
        _scenario(
            "multiple_models",
            [1] * 4 + [0] * 4,
            None,
            models={
                "a": {"scores": [8, 7, 3, 2, 6, 5, 4, 1]},
                "b": {"scores": [8, 7, 6, 3, 5, 4, 2, 1]},
                "c": {"scores": [7, 5, 2, 1, 8, 6, 4, 3]},
            },
        ),
        _scenario(
            "binary_only",
            [1, 1, 1, 0, 0, 0],
            None,
            predicted_hits=[True, True, False, True, False, False],
        ),
    ]
    for case in cases:
        for model in case["models"].values():
            model["expected"] = (
                _binary_expected(case)
                if case["id"] == "binary_only"
                else _expected(case, model["scores"])
            )
        if case["id"] == "multiple_models":
            case["pairwise"] = _pairwise(case)
    return {
        "schema_version": "1",
        "provenance": {
            "command": "python tests/scientific/golden/generate_oracles.py",
            "generator_version": "1",
            "seed": 137,
            "versions": {
                "python": platform.python_version(),
                "numpy": np.__version__,
                "scikit-learn": sklearn.__version__,
                "rdkit": rdkit.__version__,
            },
            "sources": [
                {
                    "metrics": "ROC-AUC, AP, PR-AUC",
                    "url": "https://scikit-learn.org/stable/api/sklearn.metrics.html",
                    "method": "roc_auc_score; average_precision_score; auc(precision_recall_curve)",
                },
                {
                    "metrics": "BEDROC",
                    "url": "https://www.rdkit.org/docs/source/rdkit.ML.Scoring.Scoring.html",
                    "method": "CalcBEDROC with alpha=20 and declared rank ordering",
                },
                {
                    "metrics": "CI95 and paired p-values",
                    "url": "https://doi.org/10.2307/2531595",
                    "method": (
                        "Independent pairwise indicator matrix; NumPy unbiased covariance; "
                        "normal CI; Holm adjustment"
                    ),
                },
                {
                    "metrics": "EF, GH, YA, classification, mixed no-hit PR",
                    "url": "https://docs.python.org/3/library/fractions.html",
                    "method": (
                        "Exact rational count audit v1; formulas and conventions "
                        "documented in validation-oracles.md"
                    ),
                },
            ],
            "absolute_tolerance": 1e-12,
            "no_self_oracle": True,
        },
        "scenarios": cases,
    }


if __name__ == "__main__":
    print(json.dumps(generate(), indent=2, allow_nan=False))
