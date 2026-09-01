from __future__ import annotations

from typing import Literal, Never

from pydantic import Field, ValidationInfo, field_validator, model_validator

from pharmvalidate.domain.validation import RevalidatedFrozenModel

from .enrichment import _strict_integer, _strict_real
from .reference_registry import lookup_metric
from .reference_schema import MetricAvailability, MetricId

PHARMACOPHORE_METRIC_RESULT_SCHEMA_VERSION = "1"
YA_GH_FORMULA_VERSION = "ya-gh-cutoff-v1"
AAC_ORACLE_ID = "aac-blocked-v1"


class MetricUnavailableError(ValueError):
    """Raised when a caller requests a scientifically blocked metric."""


class UnavailableMetricResult(RevalidatedFrozenModel):
    metric_id: Literal["pharmvalidate.metric.aac.v1"]
    canonical_name: Literal["AAC (definition unresolved)"]
    availability: Literal["blocked"]
    value: None
    reason: str
    oracle_id: Literal["aac-blocked-v1"]
    schema_version: Literal["1"]

    @model_validator(mode="after")
    def _validate_registry_status(self) -> UnavailableMetricResult:
        expected = _aac_payload()
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"AAC {field_name} must match the frozen registry status.")
        return self


class PharmacophoreMetricResult(RevalidatedFrozenModel):
    database_size: int = Field(ge=1)
    total_active_count: int = Field(ge=1)
    selected_count: int = Field(ge=1)
    selected_active_count: int = Field(ge=0)
    yield_of_actives: float = Field(ge=0, le=1)
    gh_score: float = Field(ge=0, le=1)
    yield_of_actives_metric_id: Literal["pharmvalidate.metric.yield_of_actives.v1"]
    gh_metric_id: Literal["pharmvalidate.metric.gh.v1"]
    formula_version: Literal["ya-gh-cutoff-v1"]
    aac_status: UnavailableMetricResult
    schema_version: Literal["1"]

    @field_validator(
        "database_size",
        "total_active_count",
        "selected_count",
        "selected_active_count",
        mode="before",
    )
    @classmethod
    def _strict_counts(cls, value: object, info: ValidationInfo) -> int:
        return _strict_integer(value, field_name=info.field_name or "value")

    @field_validator("yield_of_actives", "gh_score", mode="before")
    @classmethod
    def _strict_metrics(cls, value: object, info: ValidationInfo) -> float:
        return _strict_real(value, field_name=info.field_name or "value")

    @field_validator("aac_status", mode="before")
    @classmethod
    def _revalidate_aac(cls, value: object) -> UnavailableMetricResult:
        payload = (
            value.model_dump(mode="json") if isinstance(value, UnavailableMetricResult) else value
        )
        return UnavailableMetricResult.model_validate(payload)

    @model_validator(mode="after")
    def _validate_derivation(self) -> PharmacophoreMetricResult:
        expected = _derive_count_payload(
            self.database_size,
            self.total_active_count,
            self.selected_count,
            self.selected_active_count,
        )
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(
                    f"Pharmacophore metric {field_name} must match derived count evidence."
                )
        return self


def calculate_pharmacophore_metrics(
    database_size: int,
    total_active_count: int,
    selected_count: int,
    selected_active_count: int,
) -> PharmacophoreMetricResult:
    """Calculate the frozen YA and GH equations and expose AAC as blocked."""

    counts = _validated_counts(
        database_size,
        total_active_count,
        selected_count,
        selected_active_count,
    )
    payload = _derive_count_payload(*counts)
    return PharmacophoreMetricResult.model_validate(
        {
            "database_size": counts[0],
            "total_active_count": counts[1],
            "selected_count": counts[2],
            "selected_active_count": counts[3],
            "yield_of_actives_metric_id": MetricId.YIELD_OF_ACTIVES.value,
            "gh_metric_id": MetricId.GH_SCORE.value,
            "formula_version": YA_GH_FORMULA_VERSION,
            "schema_version": PHARMACOPHORE_METRIC_RESULT_SCHEMA_VERSION,
            **payload,
        }
    )


def get_aac_status() -> UnavailableMetricResult:
    """Return the persisted, typed reason AAC has no numerical result."""

    return UnavailableMetricResult.model_validate(_aac_payload())


def calculate_aac(*_args: object, **_kwargs: object) -> Never:
    """Refuse calculation until the project owner freezes an AAC definition."""

    status = get_aac_status()
    raise MetricUnavailableError(f"AAC is blocked: {status.reason}")


def _derive_count_payload(
    database_size: int,
    total_active_count: int,
    selected_count: int,
    selected_active_count: int,
) -> dict[str, object]:
    database_size, total_active_count, selected_count, selected_active_count = _validated_counts(
        database_size,
        total_active_count,
        selected_count,
        selected_active_count,
    )
    yield_of_actives = selected_active_count / selected_count
    gh_score = (
        selected_active_count
        / (4 * selected_count * total_active_count)
        * (3 * total_active_count + selected_count)
        * (1 - (selected_count - selected_active_count) / (database_size - total_active_count))
    )
    return {
        "yield_of_actives": yield_of_actives,
        "gh_score": gh_score,
        "aac_status": get_aac_status(),
    }


def _validated_counts(
    database_size: object,
    total_active_count: object,
    selected_count: object,
    selected_active_count: object,
) -> tuple[int, int, int, int]:
    values = (
        _strict_integer(database_size, field_name="database_size"),
        _strict_integer(total_active_count, field_name="total_active_count"),
        _strict_integer(selected_count, field_name="selected_count"),
        _strict_integer(selected_active_count, field_name="selected_active_count"),
    )
    database, actives, selected, selected_actives = values
    if not database > actives > 0:
        raise ValueError("YA/GH require D > A > 0.")
    if not 0 < selected <= database:
        raise ValueError("The selected count must be within [1, D].")
    if not 0 <= selected_actives <= min(selected, actives):
        raise ValueError("The selected active count must be within [0, min(Ht, A)].")
    if selected - selected_actives > database - actives:
        raise ValueError("The selected decoy count cannot exceed the available decoy count.")
    return values


def _aac_payload() -> dict[str, object]:
    definition = lookup_metric(MetricId.AAC)
    if (
        definition.availability is not MetricAvailability.BLOCKED
        or definition.status_reason is None
    ):
        raise RuntimeError("The AAC registry entry must remain explicitly blocked.")
    return {
        "metric_id": definition.id.value,
        "canonical_name": definition.canonical_name,
        "availability": definition.availability.value,
        "value": None,
        "reason": definition.status_reason,
        "oracle_id": AAC_ORACLE_ID,
        "schema_version": PHARMACOPHORE_METRIC_RESULT_SCHEMA_VERSION,
    }


__all__ = [
    "MetricUnavailableError",
    "PharmacophoreMetricResult",
    "UnavailableMetricResult",
    "calculate_aac",
    "calculate_pharmacophore_metrics",
    "get_aac_status",
]
