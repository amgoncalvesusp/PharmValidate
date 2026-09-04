from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator, model_validator

from pharmvalidate.domain.validation import RevalidatedFrozenModel, ValidationInput

from .bootstrap import (
    BOOTSTRAP_SCHEMA_VERSION,
    DEFAULT_BEDROC_ALPHA,
    DEFAULT_BOOTSTRAP_METRICS,
    DEFAULT_BOOTSTRAP_REPLICATES,
    DEFAULT_CONFIDENCE_LEVEL,
    BootstrapMetric,
    BootstrapMetricsResult,
    BootstrapMetricSummary,
    bootstrap_metrics,
)
from .enrichment import _strict_integer

ROBUSTNESS_ALGORITHM_VERSION = "pharmacophore-robustness-v1"


class RobustnessResult(RevalidatedFrozenModel):
    input_data: ValidationInput
    bootstrap: BootstrapMetricsResult
    replicates: int = Field(ge=1)
    metric_summaries: tuple[BootstrapMetricSummary, ...]
    pr_metric: Literal[BootstrapMetric.AVERAGE_PRECISION]
    algorithm_version: Literal["pharmacophore-robustness-v1"]
    schema_version: Literal["1"]

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator("bootstrap", mode="before")
    @classmethod
    def _revalidate_bootstrap(cls, value: object) -> BootstrapMetricsResult:
        payload = (
            value.model_dump(mode="json") if isinstance(value, BootstrapMetricsResult) else value
        )
        return BootstrapMetricsResult.model_validate(payload)

    @field_validator("metric_summaries", mode="before")
    @classmethod
    def _revalidate_summaries(cls, value: object) -> tuple[BootstrapMetricSummary, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("metric_summaries must be a sequence.")
        return tuple(
            BootstrapMetricSummary.model_validate(
                item.model_dump(mode="json") if isinstance(item, BootstrapMetricSummary) else item
            )
            for item in value
        )

    @field_validator("replicates", mode="before")
    @classmethod
    def _strict_replicates(cls, value: object) -> int:
        return _strict_integer(value, field_name="replicates")

    @model_validator(mode="after")
    def _validate_derivation(self) -> RobustnessResult:
        if self.bootstrap.input_data != self.input_data:
            raise ValueError("Robustness bootstrap evidence must match input_data.")
        if self.bootstrap.requested_metrics != DEFAULT_BOOTSTRAP_METRICS:
            raise ValueError("Robustness requires the frozen v1 metric set.")
        if self.replicates != self.bootstrap.replicates:
            raise ValueError("Robustness replicates must match derived bootstrap evidence.")
        if self.metric_summaries != self.bootstrap.metric_summaries:
            raise ValueError("Robustness metric_summaries must match derived bootstrap evidence.")
        return self

    @property
    def requested_metrics(self) -> tuple[BootstrapMetric, ...]:
        return self.bootstrap.requested_metrics


def run_robustness_analysis(
    input_data: ValidationInput,
    *,
    seed: int,
    replicates: int = DEFAULT_BOOTSTRAP_REPLICATES,
    confidence_level: float = DEFAULT_CONFIDENCE_LEVEL,
    bedroc_alpha: float = DEFAULT_BEDROC_ALPHA,
) -> RobustnessResult:
    """Bootstrap the frozen v1 pharmacophore robustness metric panel."""

    bootstrap = bootstrap_metrics(
        input_data,
        seed=seed,
        replicates=replicates,
        confidence_level=confidence_level,
        metrics=DEFAULT_BOOTSTRAP_METRICS,
        bedroc_alpha=bedroc_alpha,
    )
    return RobustnessResult.model_validate(
        {
            "input_data": bootstrap.input_data.model_dump(mode="json"),
            "bootstrap": bootstrap.model_dump(mode="json"),
            "replicates": bootstrap.replicates,
            "metric_summaries": [
                summary.model_dump(mode="json") for summary in bootstrap.metric_summaries
            ],
            "pr_metric": BootstrapMetric.AVERAGE_PRECISION.value,
            "algorithm_version": ROBUSTNESS_ALGORITHM_VERSION,
            "schema_version": BOOTSTRAP_SCHEMA_VERSION,
        }
    )


__all__ = ["RobustnessResult", "run_robustness_analysis"]
