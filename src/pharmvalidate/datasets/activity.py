from __future__ import annotations

import math
from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType

from pydantic import field_validator, model_validator

from pharmvalidate.domain.ids import FrozenDomainModel


class ActivityAssay(str, Enum):
    KI = "Ki"
    IC50 = "IC50"
    EC50 = "EC50"


class ActivityScale(str, Enum):
    CONCENTRATION = "concentration"
    NEGATIVE_LOG_MOLAR = "negative_log_molar"


class ActivityConversionError(ValueError):
    """An activity cannot be converted without changing its scientific meaning."""


ACTIVITY_UNIT_TO_MOLAR: Mapping[str, float] = MappingProxyType(
    {
        "M": 1.0,
        "mM": 1e-3,
        "uM": 1e-6,
        "µM": 1e-6,
        "μM": 1e-6,
        "microM": 1e-6,
        "nM": 1e-9,
        "pM": 1e-12,
    }
)

SERIALIZED_ACTIVITY_UNIT_TO_MOLAR: Mapping[str, str] = MappingProxyType(
    {unit: format(multiplier, ".12g") for unit, multiplier in ACTIVITY_UNIT_TO_MOLAR.items()}
)


class ConvertedActivity(FrozenDomainModel):
    assay_type: ActivityAssay
    negative_log_molar: float
    original_value: float
    original_unit: str | None
    original_scale: ActivityScale

    @field_validator("negative_log_molar", "original_value", mode="before")
    @classmethod
    def _require_finite(cls, value: object) -> float:
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("Persisted activity values must be JSON numbers.")
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError("Activity values must be finite JSON numbers.")
        return numeric

    @model_validator(mode="after")
    def _validate_conversion_evidence(self) -> ConvertedActivity:
        if self.original_scale is ActivityScale.NEGATIVE_LOG_MOLAR:
            if self.original_unit is not None:
                raise ValueError("Negative-log activities cannot record a concentration unit.")
            if self.negative_log_molar != self.original_value:
                raise ValueError("Negative-log activities must not be reconverted.")
            return self
        if self.original_value <= 0.0:
            raise ValueError("Concentration activities must be positive.")
        if self.original_unit not in ACTIVITY_UNIT_TO_MOLAR:
            raise ValueError("Concentration activities require an exact supported unit alias.")
        assert self.original_unit is not None
        molar = self.original_value * ACTIVITY_UNIT_TO_MOLAR[self.original_unit]
        if not math.isfinite(molar) or molar <= 0.0:
            raise ValueError("Converted molar activity must be positive and finite.")
        expected = -math.log10(molar)
        if not math.isclose(self.negative_log_molar, expected, rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError("negative_log_molar is inconsistent with its source concentration.")
        return self


def convert_activity_to_negative_log(
    *,
    value: object,
    assay_type: object,
    unit: object,
    scale: object,
) -> ConvertedActivity:
    assay = _parse_assay(assay_type)
    activity_scale = _parse_scale(scale)
    numeric_value = _parse_finite_number(value)
    if activity_scale is ActivityScale.NEGATIVE_LOG_MOLAR:
        if unit is not None:
            raise ActivityConversionError("Negative-log activities must not specify a unit.")
        return ConvertedActivity(
            assay_type=assay,
            negative_log_molar=numeric_value,
            original_value=numeric_value,
            original_unit=None,
            original_scale=activity_scale,
        )
    if numeric_value <= 0.0:
        raise ActivityConversionError("Concentration activities must be positive.")
    if not isinstance(unit, str) or not unit.strip():
        raise ActivityConversionError("Concentration activities require a known unit.")
    normalized_unit = unit.strip()
    multiplier = ACTIVITY_UNIT_TO_MOLAR.get(normalized_unit)
    if multiplier is None:
        raise ActivityConversionError(f"Unsupported concentration unit {unit!r}.")
    molar_value = numeric_value * multiplier
    if not math.isfinite(molar_value) or molar_value <= 0.0:
        raise ActivityConversionError("Converted molar activity must be positive and finite.")
    return ConvertedActivity(
        assay_type=assay,
        negative_log_molar=-math.log10(molar_value),
        original_value=numeric_value,
        original_unit=normalized_unit,
        original_scale=activity_scale,
    )


def _parse_assay(value: object) -> ActivityAssay:
    if not isinstance(value, str) or not value.strip():
        raise ActivityConversionError("An explicit assay type is required.")
    normalized = value.strip().casefold()
    lookup = {assay.value.casefold(): assay for assay in ActivityAssay}
    assay = lookup.get(normalized)
    if assay is None:
        raise ActivityConversionError("Only Ki, IC50, and EC50 assay types are supported.")
    return assay


def _parse_scale(value: object) -> ActivityScale:
    if isinstance(value, ActivityScale):
        return value
    if not isinstance(value, str):
        raise ActivityConversionError("Activity scale must be explicit.")
    try:
        return ActivityScale(value.strip().casefold())
    except ValueError as exc:
        raise ActivityConversionError(f"Unsupported activity scale {value!r}.") from exc


def _parse_finite_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ActivityConversionError("Activity value must be numeric.")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ActivityConversionError("Activity value must be numeric.") from exc
    if not math.isfinite(numeric):
        raise ActivityConversionError("Activity value must be finite.")
    return numeric


__all__ = [
    "ACTIVITY_UNIT_TO_MOLAR",
    "ActivityAssay",
    "ActivityConversionError",
    "ActivityScale",
    "ConvertedActivity",
    "SERIALIZED_ACTIVITY_UNIT_TO_MOLAR",
    "convert_activity_to_negative_log",
]
