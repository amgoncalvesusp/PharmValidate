from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pharmvalidate.domain.plots import PlotSpecification, PlotType
from pharmvalidate.domain.validation import RocResult

from .export import create_figure, export_csv_rows, export_figure, finalize_figure

if TYPE_CHECKING:
    from os import PathLike

ROC_DATA_FIELDS = (
    "threshold",
    "TP",
    "FP",
    "TN",
    "FN",
    "TPR",
    "FPR",
    "specificity",
    "precision",
)


def render_roc_plot(
    result: RocResult,
    specification: PlotSpecification,
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    """Render already-calculated ROC points without invoking metric code."""

    _require_roc_inputs(result, specification)
    figure, axis = create_figure(specification)
    axis.plot(
        [point.false_positive_rate for point in result.points],
        [point.true_positive_rate for point in result.points],
        color=specification.line.color,
        linewidth=specification.line.width,
        linestyle=specification.line.style.value,
        alpha=specification.line.alpha,
        label="ROC",
    )
    axis.plot((0, 1), (0, 1), color="#808080", linewidth=0.8, linestyle="dotted")
    finalize_figure(figure, axis, specification)
    return export_figure(figure, specification, destination, overwrite=overwrite)


def roc_data_rows(result: RocResult) -> tuple[Mapping[str, object], ...]:
    if not isinstance(result, RocResult):
        raise TypeError("result must be a RocResult.")
    return tuple(
        {
            "threshold": point.threshold,
            "TP": point.tp,
            "FP": point.fp,
            "TN": point.tn,
            "FN": point.fn,
            "TPR": point.true_positive_rate,
            "FPR": point.false_positive_rate,
            "specificity": point.specificity,
            "precision": point.precision,
        }
        for point in result.points
    )


def export_roc_data(
    result: RocResult,
    destination: str | PathLike[str],
    *,
    overwrite: bool = False,
) -> Path:
    return export_csv_rows(
        ROC_DATA_FIELDS,
        roc_data_rows(result),
        destination,
        overwrite=overwrite,
    )


def _require_roc_inputs(result: RocResult, specification: PlotSpecification) -> None:
    if not isinstance(result, RocResult):
        raise TypeError("result must be a RocResult.")
    if specification.plot_type is not PlotType.ROC:
        raise ValueError("ROC rendering requires the roc plot type.")


render_roc = render_roc_plot

__all__: Sequence[str] = [
    "ROC_DATA_FIELDS",
    "export_roc_data",
    "render_roc",
    "render_roc_plot",
    "roc_data_rows",
]
