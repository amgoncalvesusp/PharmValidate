"""Typed application boundary for publication-plot editing and export."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Self

from pharmvalidate.domain.plots import (
    AxisSpecification,
    ExportFormat,
    FigureUnit,
    LegendSpecification,
    LineSpecification,
    PlotSpecification,
    PlotType,
)
from pharmvalidate.domain.validation import RocResult, ValidationInput
from pharmvalidate.validation.enrichment import EnrichmentResult
from pharmvalidate.validation.pr import PrResult

MAX_AXIS_TICKS = 1_000


@dataclass(frozen=True, slots=True)
class PlotSource:
    """Immutable, explicitly typed already-calculated plot evidence."""

    plot_type: PlotType
    payload: object

    def __post_init__(self) -> None:
        if not isinstance(self.plot_type, PlotType):
            raise TypeError("plot_type must be a PlotType.")
        normalized = _normalize_source_payload(self.plot_type, self.payload)
        object.__setattr__(self, "payload", normalized)

    @classmethod
    def roc(cls, result: RocResult) -> Self:
        return cls(PlotType.ROC, result)

    @classmethod
    def precision_recall(cls, result: PrResult) -> Self:
        return cls(PlotType.PR, result)

    @classmethod
    def enrichment(cls, results: Mapping[str, EnrichmentResult]) -> Self:
        return cls(PlotType.ENRICHMENT, results)

    @classmethod
    def score_distribution(cls, results: Mapping[str, ValidationInput]) -> Self:
        return cls(PlotType.SCORE_DISTRIBUTION, results)

    @property
    def series(self) -> dict[str, object]:
        if self.plot_type not in {PlotType.ENRICHMENT, PlotType.SCORE_DISTRIBUTION}:
            raise TypeError("Only overlay plot sources contain named series.")
        return dict(self.payload)  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class PlotEditCommand:
    base_specification: PlotSpecification
    line_color: str
    line_width: float
    x_minimum: float | None
    x_maximum: float | None
    x_tick_interval: float | None
    y_minimum: float | None
    y_maximum: float | None
    y_tick_interval: float | None
    legend_location: str
    width: float
    height: float
    unit: str
    export_format: str
    dpi: int
    title: str | None = None
    font_family: str | None = None
    font_size: float | None = None
    title_font_size: float | None = None
    tick_font_size: float | None = None
    x_label: str | None = None
    y_label: str | None = None
    line_style: str | None = None
    legend_font_size: float | None = None
    legend_visible: bool | None = None
    grid_visible: bool | None = None


@dataclass(frozen=True, slots=True)
class PlotPreviewCommand:
    source: PlotSource
    specification: PlotSpecification

    def __post_init__(self) -> None:
        _validate_command(self.source, self.specification)


@dataclass(frozen=True, slots=True)
class PlotExportCommand:
    source: PlotSource
    specification: PlotSpecification
    destination: Path
    overwrite: bool = False

    def __post_init__(self) -> None:
        _validate_command(self.source, self.specification)
        object.__setattr__(self, "destination", Path(self.destination))
        if not isinstance(self.overwrite, bool):
            raise TypeError("overwrite must be a boolean.")


@dataclass(frozen=True, slots=True)
class PlotDataExportCommand:
    source: PlotSource
    destination: Path
    overwrite: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "destination", Path(self.destination))
        if not isinstance(self.overwrite, bool):
            raise TypeError("overwrite must be a boolean.")


@dataclass(frozen=True, slots=True)
class PlotPreviewOutcome:
    source: PlotSource
    specification: PlotSpecification
    png_bytes: bytes

    def __post_init__(self) -> None:
        _validate_command(self.source, self.specification)
        if not isinstance(self.png_bytes, bytes) or not self.png_bytes.startswith(b"\x89PNG"):
            raise ValueError("Preview output must contain PNG bytes.")


@dataclass(frozen=True, slots=True)
class PlotExportOutcome:
    path: Path
    specification: PlotSpecification


@dataclass(frozen=True, slots=True)
class PlotDataExportOutcome:
    path: Path
    plot_type: PlotType


class PlotApplicationService:
    """Edit specifications and dispatch already-calculated evidence to safe exporters."""

    def edit_plot_specification(self, command: PlotEditCommand) -> PlotSpecification:
        return build_plot_specification(command)

    def preview_plot(self, command: PlotPreviewCommand) -> PlotPreviewOutcome:
        preview_spec = command.specification.model_copy(update={"export_format": ExportFormat.PNG})
        with TemporaryDirectory(prefix="pharmvalidate-preview-") as directory:
            destination = Path(directory) / "preview.png"
            _render_plot(command.source, preview_spec, destination, overwrite=False)
            content = destination.read_bytes()
        return PlotPreviewOutcome(command.source, command.specification, content)

    def export_plot(self, command: PlotExportCommand) -> PlotExportOutcome:
        path = _render_plot(
            command.source,
            command.specification,
            command.destination,
            overwrite=command.overwrite,
        )
        return PlotExportOutcome(path, command.specification)

    def export_plot_data(self, command: PlotDataExportCommand) -> PlotDataExportOutcome:
        path = _export_plot_data(command)
        return PlotDataExportOutcome(path, command.source.plot_type)


def build_plot_specification(command: PlotEditCommand) -> PlotSpecification:
    if not isinstance(command, PlotEditCommand):
        raise TypeError("command must be a PlotEditCommand.")
    base = command.base_specification
    x_axis = _edited_axis(
        base.x_axis, command.x_minimum, command.x_maximum, command.x_tick_interval
    )
    y_axis = _edited_axis(
        base.y_axis, command.y_minimum, command.y_maximum, command.y_tick_interval
    )
    payload = base.model_dump(mode="json", round_trip=True)
    payload.update(_edited_plot_payload(command, base, x_axis, y_axis))
    for name in (
        "title",
        "font_family",
        "font_size",
        "title_font_size",
        "tick_font_size",
        "grid_visible",
    ):
        value = getattr(command, name)
        if value is not None:
            payload[name] = value
    if command.x_label is not None:
        payload["x_axis"] = x_axis.model_copy(update={"label": command.x_label})
    if command.y_label is not None:
        payload["y_axis"] = y_axis.model_copy(update={"label": command.y_label})
    candidate = PlotSpecification.model_validate(payload)
    if _without_preset(candidate) == _without_preset(base):
        return base
    return candidate.model_copy(update={"preset_id": None})


def generate_axis_ticks(
    minimum: float,
    maximum: float,
    interval: float,
) -> tuple[float, ...]:
    lower = _finite_number(minimum, "Axis minimum")
    upper = _finite_number(maximum, "Axis maximum")
    step = _finite_number(interval, "Tick interval")
    if lower >= upper:
        raise ValueError("Axis minimum must be less than maximum.")
    if step <= 0:
        raise ValueError("Tick interval must be positive.")
    lower_decimal = Decimal(str(lower))
    span = Decimal(str(upper)) - lower_decimal
    step_decimal = Decimal(str(step))
    step_count = int((span / step_decimal).to_integral_value(rounding=ROUND_FLOOR))
    count = step_count + 1
    if count > MAX_AXIS_TICKS:
        raise ValueError("An axis may contain at most 1,000 ticks.")
    return tuple(float(lower_decimal + step_decimal * index) for index in range(count))


def _edited_axis(
    base: AxisSpecification,
    minimum: float | None,
    maximum: float | None,
    interval: float | None,
) -> AxisSpecification:
    ticks = _axis_ticks(base, minimum, maximum, interval)
    return AxisSpecification(
        minimum=minimum,
        maximum=maximum,
        ticks=ticks,
        label=base.label,
    )


def _axis_ticks(
    base: AxisSpecification,
    minimum: float | None,
    maximum: float | None,
    interval: float | None,
) -> tuple[float, ...]:
    if interval is None:
        return base.ticks if (minimum, maximum) == (base.minimum, base.maximum) else ()
    if minimum is None or maximum is None:
        raise ValueError("Tick intervals require both axis minimum and maximum.")
    return generate_axis_ticks(minimum, maximum, interval)


def _edited_plot_payload(
    command: PlotEditCommand,
    base: PlotSpecification,
    x_axis: AxisSpecification,
    y_axis: AxisSpecification,
) -> dict[str, object]:
    line = LineSpecification(
        color=command.line_color,
        width=command.line_width,
        style=command.line_style or base.line.style,  # type: ignore[arg-type]
        alpha=base.line.alpha,
    )
    legend = LegendSpecification(
        visible=base.legend.visible if command.legend_visible is None else command.legend_visible,
        location=command.legend_location,  # type: ignore[arg-type]
        title=base.legend.title,
        font_size=base.legend.font_size
        if command.legend_font_size is None
        else command.legend_font_size,
    )
    return {
        "width": command.width,
        "height": command.height,
        "unit": FigureUnit(command.unit),
        "x_axis": x_axis,
        "y_axis": y_axis,
        "line": line,
        "legend": legend,
        "dpi": command.dpi,
        "export_format": ExportFormat(command.export_format),
    }


def _without_preset(specification: PlotSpecification) -> dict[str, object]:
    payload = specification.model_dump(mode="json", round_trip=True)
    payload.pop("preset_id", None)
    return payload


def _normalize_source_payload(plot_type: PlotType, payload: object) -> object:
    expected = {
        PlotType.ROC: RocResult,
        PlotType.PR: PrResult,
    }.get(plot_type)
    if expected is not None:
        if not isinstance(payload, expected):
            raise TypeError(f"{plot_type.value} source contains the wrong result type.")
        return payload
    item_type = EnrichmentResult if plot_type is PlotType.ENRICHMENT else ValidationInput
    return _immutable_series(payload, item_type, plot_type)


def _immutable_series(
    payload: object,
    item_type: type[object],
    plot_type: PlotType,
) -> tuple[tuple[str, object], ...]:
    if not isinstance(payload, Mapping) or not payload:
        raise ValueError(f"{plot_type.value} source requires at least one named series.")
    if len(payload) > 64:
        raise ValueError("At most 64 plot series are supported.")
    normalized: list[tuple[str, object]] = []
    labels: set[str] = set()
    for label, result in payload.items():
        if not isinstance(label, str) or not label.strip():
            raise ValueError("Plot series labels must be non-blank strings.")
        if not isinstance(result, item_type):
            raise TypeError(f"{plot_type.value} source contains the wrong result type.")
        clean_label = label.strip()
        if clean_label in labels:
            raise ValueError("Plot series labels must remain unique after trimming.")
        labels.add(clean_label)
        normalized.append((clean_label, result))
    return tuple(normalized)


def _validate_command(source: PlotSource, specification: PlotSpecification) -> None:
    if not isinstance(source, PlotSource):
        raise TypeError("source must be a PlotSource.")
    if not isinstance(specification, PlotSpecification):
        raise TypeError("specification must be a PlotSpecification.")
    if source.plot_type is not specification.plot_type:
        raise ValueError("Plot source and plot type must match.")


def _render_plot(
    source: PlotSource,
    specification: PlotSpecification,
    destination: Path,
    *,
    overwrite: bool,
) -> Path:
    plotting = import_module("pharmvalidate.plotting")
    renderer, payload = _renderer_and_payload(plotting, source)
    return renderer(payload, specification, destination, overwrite=overwrite)


def _renderer_and_payload(plotting: Any, source: PlotSource) -> tuple[Any, object]:
    if source.plot_type is PlotType.ROC:
        return plotting.render_roc_plot, source.payload
    if source.plot_type is PlotType.PR:
        return plotting.render_pr_plot, source.payload
    if source.plot_type is PlotType.ENRICHMENT:
        return plotting.render_enrichment_plot, source.series
    return plotting.render_score_distribution_plot, source.series


def _export_plot_data(command: PlotDataExportCommand) -> Path:
    plotting = import_module("pharmvalidate.plotting")
    source = command.source
    exporter = {
        PlotType.ROC: plotting.export_roc_data,
        PlotType.PR: plotting.export_pr_data,
        PlotType.ENRICHMENT: plotting.export_enrichment_data,
        PlotType.SCORE_DISTRIBUTION: plotting.export_score_distribution_data,
    }[source.plot_type]
    payload = source.payload if source.plot_type in {PlotType.ROC, PlotType.PR} else source.series
    return exporter(payload, command.destination, overwrite=command.overwrite)


def _finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name} must be a number.")
    normalized = float(value)
    if not math.isfinite(normalized):
        raise ValueError(f"{name} must be finite.")
    return normalized


__all__ = [
    "MAX_AXIS_TICKS",
    "PlotApplicationService",
    "PlotDataExportCommand",
    "PlotDataExportOutcome",
    "PlotEditCommand",
    "PlotExportCommand",
    "PlotExportOutcome",
    "PlotPreviewCommand",
    "PlotPreviewOutcome",
    "PlotSource",
    "build_plot_specification",
    "generate_axis_ticks",
]
