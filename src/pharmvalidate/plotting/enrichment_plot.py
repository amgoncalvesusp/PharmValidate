from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pharmvalidate.domain.plots import PlotSpecification, PlotType
from pharmvalidate.validation.enrichment import EnrichmentResult

from .export import create_figure, export_csv_rows, export_figure, finalize_figure

if TYPE_CHECKING:
    from os import PathLike

ENRICHMENT_DATA_FIELDS = (
    "series",
    "fraction",
    "top_count",
    "active_count",
    "enrichment_factor",
    "metric_id",
    "formula_id",
)
_OVERLAY_COLORS = (
    "#0B5AA5",
    "#DC3220",
    "#008837",
    "#7B3294",
    "#E08214",
    "#4D4D4D",
    "#1B9E77",
    "#D95F02",
)


def render_enrichment_plot(
    results: Mapping[str, EnrichmentResult],
    specification: PlotSpecification,
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    series = _validated_results(results)
    if specification.plot_type is not PlotType.ENRICHMENT:
        raise ValueError("Enrichment rendering requires the enrichment plot type.")
    figure, axis = create_figure(specification)
    for index, (label, result) in enumerate(series):
        axis.plot(
            [entry.fraction for entry in result.entries],
            [entry.enrichment_factor for entry in result.entries],
            color=_series_color(index, specification),
            linewidth=specification.line.width,
            linestyle=specification.line.style.value,
            alpha=specification.line.alpha,
            marker="o",
            label=label,
        )
    finalize_figure(figure, axis, specification)
    return export_figure(figure, specification, destination, overwrite=overwrite)


def enrichment_data_rows(
    results: Mapping[str, EnrichmentResult],
) -> tuple[Mapping[str, object], ...]:
    return tuple(
        {
            "series": label,
            "fraction": entry.fraction,
            "top_count": entry.top_count,
            "active_count": entry.active_count,
            "enrichment_factor": entry.enrichment_factor,
            "metric_id": entry.metric_id,
            "formula_id": entry.formula_id,
        }
        for label, result in _validated_results(results)
        for entry in result.entries
    )


def export_enrichment_data(
    results: Mapping[str, EnrichmentResult],
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    return export_csv_rows(
        ENRICHMENT_DATA_FIELDS,
        enrichment_data_rows(results),
        destination,
        overwrite=overwrite,
    )


def _validated_results(
    results: Mapping[str, EnrichmentResult],
) -> tuple[tuple[str, EnrichmentResult], ...]:
    if not isinstance(results, Mapping) or not results:
        raise ValueError("Enrichment plotting requires at least one named result.")
    if len(results) > 64:
        raise ValueError("At most 64 enrichment overlays are supported.")
    normalized: list[tuple[str, EnrichmentResult]] = []
    for label, result in results.items():
        clean_label = _series_label(label)
        if not isinstance(result, EnrichmentResult):
            raise TypeError("Every enrichment series must contain an EnrichmentResult.")
        normalized.append((clean_label, result))
    return tuple(normalized)


def _series_label(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Overlay series labels must be non-blank strings.")
    return value.strip()


def _series_color(index: int, specification: PlotSpecification) -> str:
    if index == 0:
        return specification.line.color
    return _OVERLAY_COLORS[index % len(_OVERLAY_COLORS)]


render_enrichment = render_enrichment_plot

__all__: Sequence[str] = [
    "ENRICHMENT_DATA_FIELDS",
    "enrichment_data_rows",
    "export_enrichment_data",
    "render_enrichment",
    "render_enrichment_plot",
]
