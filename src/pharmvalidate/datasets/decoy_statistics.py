from __future__ import annotations

import math
import statistics

from .decoy_models import DistributionSummary, PropertyDistributionComparison


def compare_distributions(
    property_name: str,
    active: tuple[float, ...],
    decoy: tuple[float, ...],
) -> PropertyDistributionComparison:
    active_summary = _summary(active)
    decoy_summary = _summary(decoy)
    asmd: float | None = None
    if len(active) >= 2 and len(decoy) >= 2:
        active_variance = statistics.variance(active)
        decoy_variance = statistics.variance(decoy)
        degrees_of_freedom = len(active) + len(decoy) - 2
        pooled_variance = (
            (len(active) - 1) * active_variance + (len(decoy) - 1) * decoy_variance
        ) / degrees_of_freedom
        pooled_sd = math.sqrt(pooled_variance)
        mean_difference = abs(statistics.fmean(active) - statistics.fmean(decoy))
        asmd = (
            mean_difference / pooled_sd
            if pooled_sd > 0
            else (0.0 if mean_difference == 0 else None)
        )
    ks = _ks_statistic(active, decoy)
    if not active or not decoy:
        interpretation = (
            "One distribution is empty; ASMD is undefined and completeness must be resolved."
        )
    elif len(active) < 2 or len(decoy) < 2:
        interpretation = (
            "At least one distribution is single-observation; pooled sample SD and ASMD "
            "are undefined regardless of the observed means; inspect KS."
        )
    elif asmd is None:
        interpretation = (
            "Both distributions have zero pooled variance but unequal means; "
            "ASMD is undefined; inspect KS."
        )
    else:
        interpretation = (
            "Larger ASMD and empirical KS values indicate stronger distribution imbalance; "
            "neither is a p-value."
        )
    return PropertyDistributionComparison(
        property_name=property_name,
        active=active_summary,
        decoy=decoy_summary,
        absolute_standardized_mean_difference=asmd,
        ks_statistic=ks,
        interpretation=interpretation,
    )


def _summary(values: tuple[float, ...]) -> DistributionSummary:
    if not values:
        return DistributionSummary(
            n=0,
            mean=None,
            median=None,
            sample_sd=None,
            minimum=None,
            maximum=None,
            q1=None,
            q3=None,
        )
    ordered = sorted(values)
    quantiles = (
        statistics.quantiles(ordered, n=4, method="inclusive")
        if len(ordered) > 1
        else (ordered[0],) * 3
    )
    return DistributionSummary(
        n=len(ordered),
        mean=statistics.fmean(ordered),
        median=statistics.median(ordered),
        sample_sd=statistics.stdev(ordered) if len(ordered) > 1 else None,
        minimum=ordered[0],
        maximum=ordered[-1],
        q1=quantiles[0],
        q3=quantiles[2],
    )


def _ks_statistic(first: tuple[float, ...], second: tuple[float, ...]) -> float:
    if not first or not second:
        return 0.0
    values = sorted(set(first) | set(second))
    return max(
        abs(
            sum(item <= value for item in first) / len(first)
            - sum(item <= value for item in second) / len(second)
        )
        for value in values
    )


__all__ = ["compare_distributions"]
