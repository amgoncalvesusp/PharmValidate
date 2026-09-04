"""Typed application boundary for validation and model-comparison presentation."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import field_validator, model_validator

from pharmvalidate.domain import DatasetAuditResult
from pharmvalidate.domain.validation import (
    ConfusionMetrics,
    RevalidatedFrozenModel,
    RocResult,
    ThresholdMode,
    ThresholdResult,
    ValidationInput,
)
from pharmvalidate.validation.bedroc import BedrocResult
from pharmvalidate.validation.bootstrap import BootstrapMetricsResult
from pharmvalidate.validation.classification import classify_by_hit_status
from pharmvalidate.validation.comparison import ModelComparisonResult
from pharmvalidate.validation.enrichment import EnrichmentResult
from pharmvalidate.validation.pr import PrResult
from pharmvalidate.validation.robustness import RobustnessResult
from pharmvalidate.validation.thresholds import select_threshold

from .data_quality import DataQualityGateSnapshot

GROUP_TITLES = (
    "Discrimination",
    "Precision under imbalance",
    "Early recognition",
    "Classification at selected threshold",
    "Dataset quality",
    "Robustness",
)
_RANKING_REQUIRED = "Ranking requires continuous scores; binary hit/no-hit evidence is retained."


class ValidationWorkspaceCommand(RevalidatedFrozenModel):
    input_data: ValidationInput
    roc_result: RocResult | None = None
    pr_result: PrResult | None = None
    enrichment_result: EnrichmentResult | None = None
    bedroc_result: BedrocResult | None = None
    threshold_result: ThresholdResult | None = None
    classification_result: ConfusionMetrics | None = None
    data_quality: DatasetAuditResult | DataQualityGateSnapshot | None = None
    robustness_result: RobustnessResult | BootstrapMetricsResult | None = None

    @model_validator(mode="after")
    def _aligned_evidence(self) -> ValidationWorkspaceCommand:
        expected = self.input_data
        sources = _analytic_evidence(self)
        if any(item != expected for item in sources):
            raise ValueError(
                "Every validation result must reference exactly the same input evidence."
            )
        if self.threshold_result is not None:
            if self.roc_result is None or self.threshold_result.roc_result != self.roc_result:
                raise ValueError("Threshold evidence must reference the displayed ROC result.")
        if (
            self.threshold_result is not None
            and self.classification_result is not None
            and self.threshold_result.metrics != self.classification_result
        ):
            raise ValueError("Classification evidence must match the selected threshold result.")
        if self.data_quality is not None and (
            self.data_quality.active_count,
            self.data_quality.decoy_count,
        ) != (expected.active_count, expected.decoy_count):
            raise ValueError("Dataset-quality class counts do not match validation evidence.")
        if expected.valid_score_count == 0 and any(
            item is not None
            for item in (
                self.roc_result,
                self.pr_result,
                self.enrichment_result,
                self.bedroc_result,
                self.threshold_result,
            )
        ):
            raise ValueError("Binary-only evidence cannot contain ranking results.")
        return self


class ThresholdSelectionCommand(RevalidatedFrozenModel):
    roc_result: RocResult
    mode: ThresholdMode
    user_threshold: float | None = None

    @field_validator("user_threshold", mode="before")
    @classmethod
    def _strict_finite_threshold(cls, value: object) -> float | None:
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
        ):
            raise ValueError("A user-defined threshold must be finite.")
        return float(value)

    @model_validator(mode="after")
    def _mode_contract(self) -> ThresholdSelectionCommand:
        if self.mode is ThresholdMode.USER_DEFINED and self.user_threshold is None:
            raise ValueError("A user-defined threshold is required.")
        if self.mode is not ThresholdMode.USER_DEFINED and self.user_threshold is not None:
            raise ValueError("user_threshold is only valid for user_defined mode.")
        return self


class HitStatusClassificationCommand(RevalidatedFrozenModel):
    input_data: ValidationInput


class MetricValueView(RevalidatedFrozenModel):
    label: str
    value: str


class ValidationPanelView(RevalidatedFrozenModel):
    title: str
    available: bool
    values: tuple[MetricValueView, ...]
    explanation: str = ""
    limitations: tuple[str, ...] = ()


class ValidationWorkspacePresentation(RevalidatedFrozenModel):
    groups: tuple[ValidationPanelView, ...]
    binary_only: bool
    ranking_guidance: str
    threshold_enabled: bool
    classification_metrics: ConfusionMetrics | None
    limitations: tuple[str, ...]

    @model_validator(mode="after")
    def _exact_groups(self) -> ValidationWorkspacePresentation:
        if tuple(group.title for group in self.groups) != GROUP_TITLES:
            raise ValueError("Validation groups must use the exact frozen order and titles.")
        return self


class ModelMetricBundle(RevalidatedFrozenModel):
    model_name: str
    pr_result: PrResult
    enrichment_result: EnrichmentResult
    bedroc_result: BedrocResult

    @field_validator("model_name")
    @classmethod
    def _nonblank_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Model names must not be blank.")
        return normalized

    @model_validator(mode="after")
    def _same_model_input(self) -> ModelMetricBundle:
        evidence = (
            self.pr_result.input_data,
            self.enrichment_result.input_data,
            self.bedroc_result.input_data,
        )
        if any(item != evidence[0] for item in evidence[1:]):
            raise ValueError("Model metric evidence must reference one ValidationInput.")
        return self

    @property
    def input_data(self) -> ValidationInput:
        return self.pr_result.input_data


class ModelComparisonBundle(RevalidatedFrozenModel):
    comparison: ModelComparisonResult
    models: tuple[ModelMetricBundle, ...]

    @model_validator(mode="after")
    def _aligned_models(self) -> ModelComparisonBundle:
        names = tuple(item.model_name for item in self.models)
        normalized = tuple(name.casefold() for name in names)
        if len(set(normalized)) != len(normalized):
            raise ValueError("Model bundle names must be unique and unambiguous.")
        expected = tuple(row.model_name for row in self.comparison.rows)
        if set(names) != set(expected) or len(names) != len(expected):
            raise ValueError("Model bundle names must match comparison rows exactly.")
        by_name = {item.model_name: item for item in self.models}
        for name, input_data in self.comparison.model_inputs.items():
            if by_name[name].input_data != input_data:
                raise ValueError("Model metric evidence does not match comparison evidence.")
        directions = {item.input_data.score_direction for item in self.models}
        if len(directions) != 1:
            raise ValueError("Model metric evidence cannot mix score directions.")
        return self


class ModelPerformanceView(RevalidatedFrozenModel):
    model_name: str
    roc_auc: str
    ci_lower: str
    ci_upper: str
    confidence: str
    average_precision: str
    ef1: str
    ef5: str
    bedroc: str
    bedroc_alpha: str


class PairwiseComparisonView(RevalidatedFrozenModel):
    first_model: str
    second_model: str
    raw_p_value: str
    adjusted_p_value: str
    correction: Literal["holm", "benjamini-hochberg"]


class ModelComparisonPresentation(RevalidatedFrozenModel):
    models: tuple[ModelPerformanceView, ...]
    pairwise: tuple[PairwiseComparisonView, ...]


def select_workspace_threshold(command: ThresholdSelectionCommand) -> ThresholdResult:
    """Delegate threshold selection to the canonical scientific engine."""

    return select_threshold(
        command.roc_result,
        command.mode,
        user_threshold=command.user_threshold,
    )


def classify_workspace_hit_status(
    command: HitStatusClassificationCommand,
) -> ConfusionMetrics:
    """Delegate complete hit/no-hit classification to the canonical engine."""

    return classify_by_hit_status(command.input_data)


def present_validation_workspace(
    command: ValidationWorkspaceCommand,
) -> ValidationWorkspacePresentation:
    """Read aligned typed results into a display-only six-panel presentation."""

    validated = ValidationWorkspaceCommand.model_validate(command.model_dump(mode="json"))
    binary_only = _is_binary_only(validated)
    classification = _classification(validated)
    groups = (
        _discrimination_panel(validated, binary_only),
        _precision_panel(validated, binary_only),
        _early_panel(validated, binary_only),
        _classification_panel(classification, threshold_available=validated.roc_result is not None),
        _quality_panel(validated.data_quality),
        _robustness_panel(validated.robustness_result),
    )
    limitations = _collect_limitations(validated, classification)
    return ValidationWorkspacePresentation(
        groups=groups,
        binary_only=binary_only,
        ranking_guidance=_RANKING_REQUIRED if binary_only else "",
        threshold_enabled=validated.roc_result is not None and not binary_only,
        classification_metrics=classification,
        limitations=limitations,
    )


def present_model_comparison(bundle: ModelComparisonBundle) -> ModelComparisonPresentation:
    """Read exactly aligned model metrics without substituting nearby EF fractions."""

    validated = ModelComparisonBundle.model_validate(bundle.model_dump(mode="json"))
    metrics_by_name = {item.model_name: item for item in validated.models}
    models = tuple(
        _model_performance_view(row, metrics_by_name[row.model_name])
        for row in validated.comparison.rows
    )
    pairwise = tuple(
        PairwiseComparisonView(
            first_model=row.first_model,
            second_model=row.second_model,
            raw_p_value=_number(row.raw_p_value, precision=8),
            adjusted_p_value=_number(row.adjusted_p_value, precision=8),
            correction=row.correction,
        )
        for row in validated.comparison.pairwise
    )
    return ModelComparisonPresentation(models=models, pairwise=pairwise)


def _analytic_evidence(command: ValidationWorkspaceCommand) -> tuple[ValidationInput, ...]:
    evidence: list[ValidationInput] = []
    for result in (
        command.roc_result,
        command.pr_result,
        command.enrichment_result,
        command.bedroc_result,
    ):
        if result is not None:
            evidence.append(result.input_data)
    if command.threshold_result is not None:
        metrics_input = command.threshold_result.metrics.input_data
        if metrics_input is None:
            raise ValueError("Threshold classification lost its ValidationInput evidence.")
        evidence.extend((command.threshold_result.roc_result.input_data, metrics_input))
    if command.classification_result is not None:
        if command.classification_result.input_data is None:
            raise ValueError("Classification must retain ValidationInput evidence.")
        evidence.append(command.classification_result.input_data)
    robustness = command.robustness_result
    if robustness is not None:
        evidence.append(robustness.input_data)
    return tuple(item for item in evidence if item is not None)


def _classification(
    command: ValidationWorkspaceCommand,
) -> ConfusionMetrics | None:
    if command.threshold_result is not None:
        return command.threshold_result.metrics
    if command.classification_result is not None:
        return command.classification_result
    return None


def _is_binary_only(command: ValidationWorkspaceCommand) -> bool:
    return command.input_data.valid_score_count == 0


def _discrimination_panel(
    command: ValidationWorkspaceCommand,
    binary_only: bool,
) -> ValidationPanelView:
    value = _number(command.roc_result.requested_direction_auc) if command.roc_result else "pending"
    return ValidationPanelView(
        title=GROUP_TITLES[0],
        available=not binary_only,
        values=(MetricValueView(label="ROC-AUC", value=value),),
        explanation=_RANKING_REQUIRED if binary_only else "",
        limitations=_warnings(command.roc_result),
    )


def _precision_panel(
    command: ValidationWorkspaceCommand,
    binary_only: bool,
) -> ValidationPanelView:
    value = _number(command.pr_result.average_precision) if command.pr_result else "pending"
    return ValidationPanelView(
        title=GROUP_TITLES[1],
        available=not binary_only,
        values=(MetricValueView(label="Average Precision", value=value),),
        explanation=_RANKING_REQUIRED if binary_only else "",
        limitations=_warnings(command.pr_result),
    )


def _early_panel(
    command: ValidationWorkspaceCommand,
    binary_only: bool,
) -> ValidationPanelView:
    ef1 = _exact_enrichment(command.enrichment_result, 0.01)
    ef5 = _exact_enrichment(command.enrichment_result, 0.05)
    bedroc = command.bedroc_result
    bedroc_value = "pending" if bedroc is None else _number(bedroc.value)
    alpha = "pending" if bedroc is None else _number(bedroc.alpha, precision=6)
    return ValidationPanelView(
        title=GROUP_TITLES[2],
        available=not binary_only,
        values=(
            MetricValueView(label="EF1%", value=ef1),
            MetricValueView(label="EF5%", value=ef5),
            MetricValueView(label=f"BEDROC (alpha={alpha})", value=bedroc_value),
        ),
        explanation=_RANKING_REQUIRED if binary_only else "",
        limitations=(*_warnings(command.enrichment_result), *_warnings(bedroc)),
    )


def _classification_panel(
    metrics: ConfusionMetrics | None,
    *,
    threshold_available: bool,
) -> ValidationPanelView:
    return ValidationPanelView(
        title=GROUP_TITLES[3],
        available=metrics is not None or threshold_available,
        values=_confusion_values(metrics),
        explanation="Classification metrics are pending." if metrics is None else "",
        limitations=_warnings(metrics),
    )


def _quality_panel(
    result: DatasetAuditResult | DataQualityGateSnapshot | None,
) -> ValidationPanelView:
    if result is None:
        return ValidationPanelView(
            title=GROUP_TITLES[4],
            available=False,
            values=(MetricValueView(label="Dataset quality", value="pending"),),
            explanation="Dataset quality evidence is pending.",
        )
    values = (
        MetricValueView(label="Active", value=str(result.active_count)),
        MetricValueView(label="Decoy", value=str(result.decoy_count)),
        MetricValueView(label="Errors", value=str(result.error_count)),
        MetricValueView(label="Warnings", value=str(result.warning_count)),
    )
    limitations = tuple(issue.message for issue in result.issues)
    return ValidationPanelView(
        title=GROUP_TITLES[4],
        available=True,
        values=values,
        limitations=limitations,
    )


def _robustness_panel(
    result: RobustnessResult | BootstrapMetricsResult | None,
) -> ValidationPanelView:
    if result is None:
        return ValidationPanelView(
            title=GROUP_TITLES[5],
            available=False,
            values=(MetricValueView(label="Robustness", value="pending"),),
            explanation="Robustness analysis is pending.",
        )
    values = tuple(
        MetricValueView(
            label=summary.display_label,
            value=_interval(summary.median, summary.lower_ci, summary.upper_ci),
        )
        for summary in result.metric_summaries
    )
    limitations = tuple(
        f"{reason.code}: {reason.message} ({reason.count})"
        for summary in result.metric_summaries
        for reason in summary.failure_reasons
    )
    return ValidationPanelView(
        title=GROUP_TITLES[5],
        available=True,
        values=values,
        explanation=f"Bootstrap replicates: {result.replicates}",
        limitations=limitations,
    )


def _model_performance_view(row, metrics: ModelMetricBundle) -> ModelPerformanceView:
    return ModelPerformanceView(
        model_name=row.model_name,
        roc_auc=_number(row.roc_auc),
        ci_lower=_number(row.roc_auc_ci_lower),
        ci_upper=_number(row.roc_auc_ci_upper),
        confidence=_number(row.confidence_level, precision=4),
        average_precision=_number(metrics.pr_result.average_precision),
        ef1=_exact_enrichment(metrics.enrichment_result, 0.01),
        ef5=_exact_enrichment(metrics.enrichment_result, 0.05),
        bedroc=_number(metrics.bedroc_result.value),
        bedroc_alpha=_number(metrics.bedroc_result.alpha, precision=6),
    )


def _exact_enrichment(result: EnrichmentResult | None, fraction: float) -> str:
    if result is None:
        return "pending"
    entry = next((item for item in result.entries if item.fraction == fraction), None)
    return "unavailable" if entry is None else _number(entry.enrichment_factor)


def _confusion_values(metrics: ConfusionMetrics | None) -> tuple[MetricValueView, ...]:
    if metrics is None:
        return ()
    pairs = (
        ("TP", metrics.tp),
        ("TN", metrics.tn),
        ("FP", metrics.fp),
        ("FN", metrics.fn),
        ("Sensitivity", metrics.sensitivity),
        ("Specificity", metrics.specificity),
        ("Precision", metrics.precision),
        ("NPV", metrics.negative_predictive_value),
        ("Accuracy", metrics.accuracy),
        ("Balanced accuracy", metrics.balanced_accuracy),
        ("F1", metrics.f1),
        ("MCC", metrics.matthews_correlation_coefficient),
        ("FPR", metrics.false_positive_rate),
        ("FNR", metrics.false_negative_rate),
        ("Youden J", metrics.youden_j),
    )
    return tuple(
        MetricValueView(label=label, value=str(value) if isinstance(value, int) else _number(value))
        for label, value in pairs
    )


def _collect_limitations(
    command: ValidationWorkspaceCommand,
    classification: ConfusionMetrics | None,
) -> tuple[str, ...]:
    messages: list[str] = []
    for result in (
        command.roc_result,
        command.pr_result,
        command.enrichment_result,
        command.bedroc_result,
        classification,
    ):
        messages.extend(_warnings(result))
    robustness = command.robustness_result
    if robustness is not None:
        messages.extend(
            f"{reason.code}: {reason.message} ({reason.count})"
            for summary in robustness.metric_summaries
            for reason in summary.failure_reasons
        )
    quality = command.data_quality
    if quality is not None:
        messages.extend(
            f"{getattr(issue.code, 'value', issue.code)}: {issue.message}"
            for issue in quality.issues
        )
    return tuple(dict.fromkeys(messages))


def _warnings(result: object | None) -> tuple[str, ...]:
    warnings = getattr(result, "warnings", ()) if result is not None else ()
    return tuple(
        f"{getattr(item.code, 'value', item.code)}: {item.message}"
        + (f" [{', '.join(item.affected_parent_ids)}]" if item.affected_parent_ids else "")
        for item in warnings
    )


def _interval(median: float | None, lower: float | None, upper: float | None) -> str:
    if median is None or lower is None or upper is None:
        return "unavailable"
    return f"{_number(median)} [{_number(lower)}, {_number(upper)}]"


def _number(value: int | float | None, *, precision: int = 4) -> str:
    if value is None:
        return "unavailable"
    return f"{value:.{precision}g}" if precision != 4 else f"{value:.4f}"


__all__ = [
    "GROUP_TITLES",
    "HitStatusClassificationCommand",
    "MetricValueView",
    "ModelComparisonBundle",
    "ModelComparisonPresentation",
    "ModelMetricBundle",
    "ThresholdSelectionCommand",
    "ValidationPanelView",
    "ValidationWorkspaceCommand",
    "ValidationWorkspacePresentation",
    "present_model_comparison",
    "present_validation_workspace",
    "classify_workspace_hit_status",
    "select_workspace_threshold",
]
