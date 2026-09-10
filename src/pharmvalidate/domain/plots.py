from __future__ import annotations

import math
import re
from enum import Enum
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from .validation import RevalidatedFrozenModel

PLOT_SPECIFICATION_SCHEMA_VERSION = "1"
_HEX_COLOR = re.compile(r"(?:#[0-9a-fA-F]{3}|#[0-9a-fA-F]{6}|#[0-9a-fA-F]{8})")
_NAMED_COLORS = frozenset(
    {
        "black",
        "blue",
        "brown",
        "cyan",
        "darkgray",
        "darkgrey",
        "gray",
        "green",
        "grey",
        "lightgray",
        "lightgrey",
        "magenta",
        "navy",
        "orange",
        "pink",
        "purple",
        "red",
        "teal",
        "transparent",
        "white",
        "yellow",
    }
)


class PlotType(str, Enum):
    ROC = "roc"
    PR = "precision_recall"
    ENRICHMENT = "enrichment"
    SCORE_DISTRIBUTION = "score_distribution"


class FigureUnit(str, Enum):
    INCH = "inch"
    CENTIMETER = "centimeter"
    MILLIMETER = "millimeter"


class ExportFormat(str, Enum):
    TIFF = "tiff"
    PNG = "png"
    SVG = "svg"
    PDF = "pdf"


class LineStyle(str, Enum):
    SOLID = "solid"
    DASHED = "dashed"
    DASH_DOT = "dashdot"
    DOTTED = "dotted"


class PlotPresetId(str, Enum):
    PUBLICATION_SINGLE_COLUMN = "publication_single_column"
    PUBLICATION_DOUBLE_COLUMN = "publication_double_column"
    PRESENTATION = "presentation"
    POSTER = "poster"


def _strict_finite(value: object, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{field_name} must be a JSON number.")
    normalized = float(value)
    if not math.isfinite(normalized):
        raise ValueError(f"{field_name} must be finite.")
    return normalized


def validate_color(value: str) -> str:
    normalized = value.strip()
    if _HEX_COLOR.fullmatch(normalized) or normalized.lower() in _NAMED_COLORS:
        return normalized
    raise ValueError("Colors must be supported names or #RGB, #RRGGBB, or #RRGGBBAA values.")


class AxisSpecification(RevalidatedFrozenModel):
    minimum: float | None = None
    maximum: float | None = None
    ticks: tuple[float, ...] = ()
    label: str

    @field_validator("minimum", "maximum", mode="before")
    @classmethod
    def _validate_optional_finite(cls, value: object, info: ValidationInfo) -> float | None:
        if value is None:
            return None
        return _strict_finite(value, field_name=info.field_name or "axis bound")

    @field_validator("ticks", mode="before")
    @classmethod
    def _validate_ticks(cls, value: object) -> tuple[float, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("Axis ticks must be a sequence.")
        return tuple(_strict_finite(item, field_name="axis tick") for item in value)

    @field_validator("label")
    @classmethod
    def _normalize_label(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Axis labels must not be blank.")
        return normalized

    @model_validator(mode="after")
    def _validate_range(self) -> AxisSpecification:
        if self.minimum is not None and self.maximum is not None:
            if self.minimum >= self.maximum:
                raise ValueError("Axis minimum must be less than maximum.")
        if any(right <= left for left, right in zip(self.ticks, self.ticks[1:])):
            raise ValueError("Axis ticks must be strictly increasing.")
        if any(not self._contains(tick) for tick in self.ticks):
            raise ValueError("Axis ticks must fall within configured bounds.")
        return self

    def _contains(self, value: float) -> bool:
        above_minimum = self.minimum is None or value >= self.minimum
        below_maximum = self.maximum is None or value <= self.maximum
        return above_minimum and below_maximum


class LineSpecification(RevalidatedFrozenModel):
    color: str = "#0B5AA5"
    width: float = Field(default=1.5, gt=0, le=20)
    style: LineStyle = LineStyle.SOLID
    alpha: float = Field(default=1.0, gt=0, le=1)

    @field_validator("color")
    @classmethod
    def _validate_color(cls, value: str) -> str:
        return validate_color(value)

    @field_validator("width", "alpha", mode="before")
    @classmethod
    def _validate_finite(cls, value: object, info: ValidationInfo) -> float:
        return _strict_finite(value, field_name=info.field_name or "line setting")


class LegendSpecification(RevalidatedFrozenModel):
    visible: bool = True
    location: Literal[
        "best",
        "upper right",
        "upper left",
        "lower left",
        "lower right",
        "center right",
        "center left",
        "lower center",
        "upper center",
        "center",
    ] = "best"
    title: str | None = None
    font_size: float = Field(default=8.0, gt=0, le=100)

    @field_validator("title")
    @classmethod
    def _normalize_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("font_size", mode="before")
    @classmethod
    def _validate_font_size(cls, value: object) -> float:
        return _strict_finite(value, field_name="legend font size")


class StatisticalAnnotation(RevalidatedFrozenModel):
    text: str
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    font_size: float | None = Field(default=None, gt=0, le=100)

    @field_validator("text")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Statistical annotation text must not be blank.")
        return normalized

    @field_validator("x", "y", "font_size", mode="before")
    @classmethod
    def _validate_coordinates(cls, value: object, info: ValidationInfo) -> float | None:
        if value is None:
            return None
        return _strict_finite(value, field_name=info.field_name or "annotation setting")


class PlotSpecification(RevalidatedFrozenModel):
    plot_type: PlotType
    width: float = Field(gt=0, le=100)
    height: float = Field(gt=0, le=100)
    unit: FigureUnit = FigureUnit.INCH
    x_axis: AxisSpecification
    y_axis: AxisSpecification
    line: LineSpecification = Field(default_factory=LineSpecification)
    legend: LegendSpecification = Field(default_factory=LegendSpecification)
    title: str | None = None
    font_family: str = "DejaVu Sans"
    font_size: float = Field(default=9.0, gt=0, le=100)
    title_font_size: float = Field(default=11.0, gt=0, le=150)
    tick_font_size: float | None = Field(default=None, gt=0, le=100)
    grid_visible: bool = False
    annotations: tuple[StatisticalAnnotation, ...] = ()
    background_color: str = "white"
    dpi: int = Field(default=300, ge=72, le=2400)
    export_format: ExportFormat = ExportFormat.PNG
    preset_id: PlotPresetId | None = None
    schema_version: Literal["1"] = PLOT_SPECIFICATION_SCHEMA_VERSION

    @field_validator("tick_font_size", mode="before")
    @classmethod
    def _validate_tick_font_size(cls, value: object) -> float | None:
        return None if value is None else _strict_finite(value, field_name="tick font size")

    @field_validator("width", "height", "font_size", "title_font_size", mode="before")
    @classmethod
    def _validate_finite(cls, value: object, info: ValidationInfo) -> float:
        return _strict_finite(value, field_name=info.field_name or "plot setting")

    @field_validator("dpi", mode="before")
    @classmethod
    def _validate_dpi(cls, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("DPI must be an integer.")
        return value

    @field_validator("title")
    @classmethod
    def _normalize_optional_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("font_family")
    @classmethod
    def _normalize_font_family(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Font family must not be blank.")
        return normalized

    @field_validator("background_color")
    @classmethod
    def _validate_background_color(cls, value: str) -> str:
        return validate_color(value)

    @model_validator(mode="after")
    def _validate_physical_dimensions(self) -> PlotSpecification:
        width_inches, height_inches = self.size_inches
        if min(width_inches, height_inches) < 0.25:
            raise ValueError("Figure dimensions must each be at least 0.25 inch.")
        if max(width_inches, height_inches) > 40:
            raise ValueError("Figure dimensions must each be at most 40 inches.")
        if self.export_format in {ExportFormat.PNG, ExportFormat.TIFF}:
            width_pixels = width_inches * self.dpi
            height_pixels = height_inches * self.dpi
            if max(width_pixels, height_pixels) > 50_000:
                raise ValueError("Raster dimensions cannot exceed 50,000 pixels per side.")
            if width_pixels * height_pixels > 100_000_000:
                raise ValueError("Raster exports cannot exceed 100 million pixels.")
        return self

    @property
    def size_inches(self) -> tuple[float, float]:
        divisor = {
            FigureUnit.INCH: 1.0,
            FigureUnit.CENTIMETER: 2.54,
            FigureUnit.MILLIMETER: 25.4,
        }[self.unit]
        return self.width / divisor, self.height / divisor


__all__ = [
    "AxisSpecification",
    "ExportFormat",
    "FigureUnit",
    "LegendSpecification",
    "LineSpecification",
    "LineStyle",
    "PLOT_SPECIFICATION_SCHEMA_VERSION",
    "PlotPresetId",
    "PlotSpecification",
    "PlotType",
    "StatisticalAnnotation",
    "validate_color",
]
