from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.pharmacophore import ResultState
from pharmvalidate.domain.plots import PlotSpecification, PlotType
from pharmvalidate.domain.validation import ValidationInput

from .enrichment_plot import _series_color, _series_label
from .export import create_figure, export_csv_rows, export_figure, finalize_figure

if TYPE_CHECKING:
    from os import PathLike

    from matplotlib.axes import Axes

SCORE_DISTRIBUTION_DATA_FIELDS = (
    "series",
    "parent_molecule_id",
    "experimental_class",
    "result_state",
    "score",
    "score_direction",
)


def render_score_distributions(
    results: Mapping[str, ValidationInput],
    specification: PlotSpecification,
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    series = _validated_results(results)
    if specification.plot_type is not PlotType.SCORE_DISTRIBUTION:
        raise ValueError("Score rendering requires the score_distribution plot type.")
    if not any(
        _scores(result, dataset_class) for _, result in series for dataset_class in DatasetClass
    ):
        raise ValueError("Score distributions require at least one finite valid score.")
    shared_bins = _shared_histogram_bins(series)
    figure, axis = create_figure(specification)
    for index, (label, result) in enumerate(series):
        _plot_classes(axis, result, label, index, specification, shared_bins)
    finalize_figure(figure, axis, specification)
    return export_figure(figure, specification, destination, overwrite=overwrite)


def score_distribution_data_rows(
    results: Mapping[str, ValidationInput],
) -> tuple[Mapping[str, object], ...]:
    return tuple(
        {
            "series": label,
            "parent_molecule_id": sample.parent_molecule_id,
            "experimental_class": sample.experimental_class.value,
            "result_state": sample.result_state.value,
            "score": sample.score,
            "score_direction": sample.score_direction.value,
        }
        for label, result in _validated_results(results)
        for sample in result.samples
    )


def export_score_distribution_data(
    results: Mapping[str, ValidationInput],
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    return export_csv_rows(
        SCORE_DISTRIBUTION_DATA_FIELDS,
        score_distribution_data_rows(results),
        destination,
        overwrite=overwrite,
    )


def _plot_classes(
    axis: Axes,
    result: ValidationInput,
    label: str,
    index: int,
    spec: PlotSpecification,
    shared_bins: tuple[float, ...],
) -> None:
    for dataset_class, line_style in (
        (DatasetClass.ACTIVE, spec.line.style.value),
        (DatasetClass.DECOY, "dashed"),
    ):
        values = _scores(result, dataset_class)
        if values:
            axis.hist(
                values,
                bins=shared_bins,
                histtype="step",
                color=_series_color(index, spec),
                linewidth=spec.line.width,
                linestyle=line_style,
                alpha=spec.line.alpha,
                label=f"{label} — {dataset_class.value}",
            )


def _shared_histogram_bins(
    results: tuple[tuple[str, ValidationInput], ...],
) -> tuple[float, ...]:
    all_scores = tuple(
        score
        for _, result in results
        for dataset_class in DatasetClass
        for score in _scores(result, dataset_class)
    )
    if not all_scores:
        raise ValueError("Score distributions require at least one finite valid score.")
    lower = min(all_scores)
    upper = max(all_scores)
    if lower == upper:
        margin = 0.5 if lower == 0 else abs(lower) * 0.05
        lower -= margin
        upper += margin
    bin_count = min(20, max(1, len(all_scores)))
    step = (upper - lower) / bin_count
    return tuple(lower + (step * index) for index in range(bin_count + 1))


def _scores(result: ValidationInput, dataset_class: DatasetClass) -> tuple[float, ...]:
    return tuple(
        sample.score
        for sample in result.samples
        if sample.experimental_class is dataset_class
        and sample.result_state is ResultState.VALID_SCORE
        and sample.score is not None
    )


def _validated_results(
    results: Mapping[str, ValidationInput],
) -> tuple[tuple[str, ValidationInput], ...]:
    if not isinstance(results, Mapping) or not results:
        raise ValueError("Score plotting requires at least one named result.")
    if len(results) > 64:
        raise ValueError("At most 64 score-distribution overlays are supported.")
    normalized: list[tuple[str, ValidationInput]] = []
    for label, result in results.items():
        if not isinstance(result, ValidationInput):
            raise TypeError("Every score series must contain a ValidationInput.")
        normalized.append((_series_label(label), result))
    return tuple(normalized)


render_score_distribution_plot = render_score_distributions

__all__: Sequence[str] = [
    "SCORE_DISTRIBUTION_DATA_FIELDS",
    "export_score_distribution_data",
    "render_score_distribution_plot",
    "render_score_distributions",
    "score_distribution_data_rows",
]
