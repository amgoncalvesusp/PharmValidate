from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pharmvalidate.domain.plots import PlotSpecification, PlotType
from pharmvalidate.validation.pr import PrResult

from .export import create_figure, export_csv_rows, export_figure, finalize_figure

if TYPE_CHECKING:
    from os import PathLike

PR_DATA_FIELDS = (
    "threshold",
    "threshold_kind",
    "TP",
    "FP",
    "FN",
    "precision",
    "recall",
)


def render_pr_plot(
    result: PrResult,
    specification: PlotSpecification,
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    """Render already-calculated precision/recall points."""

    _require_pr_inputs(result, specification)
    figure, axis = create_figure(specification)
    axis.plot(
        [point.recall for point in result.points],
        [point.precision for point in result.points],
        color=specification.line.color,
        linewidth=specification.line.width,
        linestyle=specification.line.style.value,
        alpha=specification.line.alpha,
        label="Precision–recall",
    )
    finalize_figure(figure, axis, specification)
    return export_figure(figure, specification, destination, overwrite=overwrite)


def pr_data_rows(result: PrResult) -> tuple[Mapping[str, object], ...]:
    if not isinstance(result, PrResult):
        raise TypeError("result must be a PrResult.")
    return tuple(
        {
            "threshold": point.threshold,
            "threshold_kind": point.threshold_kind.value,
            "TP": point.tp,
            "FP": point.fp,
            "FN": point.fn,
            "precision": point.precision,
            "recall": point.recall,
        }
        for point in result.points
    )


def export_pr_data(
    result: PrResult,
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    return export_csv_rows(
        PR_DATA_FIELDS,
        pr_data_rows(result),
        destination,
        overwrite=overwrite,
    )


def _require_pr_inputs(result: PrResult, specification: PlotSpecification) -> None:
    if not isinstance(result, PrResult):
        raise TypeError("result must be a PrResult.")
    if specification.plot_type is not PlotType.PR:
        raise ValueError("PR rendering requires the precision_recall plot type.")


render_pr = render_pr_plot

__all__: Sequence[str] = [
    "PR_DATA_FIELDS",
    "export_pr_data",
    "pr_data_rows",
    "render_pr",
    "render_pr_plot",
]
