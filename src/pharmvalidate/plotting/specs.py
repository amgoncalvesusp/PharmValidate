from __future__ import annotations

from collections.abc import Mapping

from pharmvalidate.domain.plots import (
    AxisSpecification,
    ExportFormat,
    FigureUnit,
    LegendSpecification,
    LineSpecification,
    PlotPresetId,
    PlotSpecification,
    PlotType,
)

_PRESET_DIMENSIONS: Mapping[PlotPresetId, tuple[float, float, float, int]] = {
    PlotPresetId.PUBLICATION_SINGLE_COLUMN: (3.5, 3.0, 8.0, 600),
    PlotPresetId.PUBLICATION_DOUBLE_COLUMN: (7.2, 4.5, 9.0, 600),
    PlotPresetId.PRESENTATION: (10.0, 5.625, 14.0, 300),
    PlotPresetId.POSTER: (14.0, 10.0, 20.0, 300),
}


def get_plot_preset(preset_id: str | PlotPresetId, plot_type: PlotType) -> PlotSpecification:
    """Return a validated, immutable starting point that callers may copy and edit."""

    try:
        normalized_id = PlotPresetId(preset_id)
    except ValueError as error:
        raise ValueError(f"Unknown plot preset ID: {preset_id!r}.") from error
    if not isinstance(plot_type, PlotType):
        raise ValueError("plot_type must be a PlotType value.")
    width, height, font_size, dpi = _PRESET_DIMENSIONS[normalized_id]
    x_axis, y_axis = _default_axes(plot_type)
    return PlotSpecification(
        plot_type=plot_type,
        width=width,
        height=height,
        unit=FigureUnit.INCH,
        x_axis=x_axis,
        y_axis=y_axis,
        line=LineSpecification(width=1.5 if font_size < 12 else 2.5),
        legend=LegendSpecification(font_size=max(7.0, font_size - 1)),
        font_size=font_size,
        title_font_size=font_size + 2,
        dpi=dpi,
        export_format=ExportFormat.TIFF,
        preset_id=normalized_id,
    )


def _default_axes(plot_type: PlotType) -> tuple[AxisSpecification, AxisSpecification]:
    if plot_type is PlotType.ROC:
        return _unit_axes("False positive rate", "True positive rate")
    if plot_type is PlotType.PR:
        return _unit_axes("Recall", "Precision")
    if plot_type is PlotType.ENRICHMENT:
        return (
            AxisSpecification(minimum=0, maximum=1, label="Screened fraction"),
            AxisSpecification(minimum=0, label="Enrichment factor"),
        )
    return (
        AxisSpecification(label="Score"),
        AxisSpecification(minimum=0, label="Molecule count"),
    )


def _unit_axes(x_label: str, y_label: str) -> tuple[AxisSpecification, AxisSpecification]:
    ticks = (0.0, 0.25, 0.5, 0.75, 1.0)
    return (
        AxisSpecification(minimum=0, maximum=1, ticks=ticks, label=x_label),
        AxisSpecification(minimum=0, maximum=1, ticks=ticks, label=y_label),
    )


publication_preset = get_plot_preset

__all__ = ["get_plot_preset", "publication_preset"]
