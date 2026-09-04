from __future__ import annotations

from collections.abc import Sequence
from enum import Enum

from .models import (
    BEDROC_METRIC_ID,
    InterpretationInput,
    InterpretationSeverity,
    InterpretationStatement,
    MetricEvidence,
)

SMALL_ACTIVE_COUNT = 20
HIGH_OBSERVED_AUC = 0.80
LARGE_DECOY_TO_ACTIVE_RATIO = 20.0
WIDE_ROBUSTNESS_INTERVAL = 0.30
BEDROC_INTERPRETATION_MIDPOINT = 0.50
MAX_EXTRA_STATEMENTS = 16


class InterpretationRuleId(str, Enum):
    COMBINED_RANKING = "pharmvalidate.interpretation.combined_ranking.v1"
    SMALL_ACTIVE_UNCERTAINTY = "pharmvalidate.interpretation.small_active_uncertainty.v1"
    EARLY_RECOGNITION = "pharmvalidate.interpretation.early_recognition.v1"
    ROBUSTNESS = "pharmvalidate.interpretation.robustness.v1"
    DATASET_WARNINGS = "pharmvalidate.interpretation.dataset_warnings.v1"


INTERPRETATION_RULE_IDS = tuple(rule.value for rule in InterpretationRuleId)


def interpret_validation(
    input_data: InterpretationInput,
    *,
    extra_statements: Sequence[InterpretationStatement] = (),
) -> tuple[InterpretationStatement, ...]:
    """Render conservative statements from supplied, already-calculated evidence."""

    validated = _validated_input(input_data)
    supplied = _validated_extra_statements(extra_statements, validated.evidence_ids)
    generated = [
        _combined_ranking_statement(validated),
        *_small_sample_statements(validated),
        *_imbalance_statements(validated),
        _early_recognition_statement(validated),
        _robustness_statement(validated),
        *_warning_statements(validated),
    ]
    statements = tuple([*generated, *supplied])
    _require_live_references(statements, validated.evidence_ids)
    return statements


def _combined_ranking_statement(input_data: InterpretationInput) -> InterpretationStatement:
    auc = input_data.roc_auc
    interval = input_data.roc_auc_ci
    pr_metric = input_data.pr_metric
    counts = input_data.class_counts
    limitation_refs = _combined_limitation_ids(input_data)
    evidence_refs = (
        auc.evidence_id,
        interval.evidence_id,
        pr_metric.evidence_id,
        counts.evidence_id,
        *(item.evidence_id for item in input_data.early_recognition_metrics),
        *(item.evidence_id for item in input_data.robustness_intervals),
        *limitation_refs,
    )
    text = _ranking_text(input_data, has_limitation=bool(limitation_refs))
    return InterpretationStatement(
        text=text,
        severity=(
            InterpretationSeverity.CAUTION
            if _combined_profile_requires_caution(input_data) or limitation_refs
            else InterpretationSeverity.INFORMATION
        ),
        evidence_refs=_deduplicated(evidence_refs),
        limitation_refs=limitation_refs,
    )


def _ranking_text(input_data: InterpretationInput, *, has_limitation: bool) -> str:
    auc = input_data.roc_auc
    interval = input_data.roc_auc_ci
    pr_metric = input_data.pr_metric
    counts = input_data.class_counts
    values = (
        f"ROC-AUC={_number(auc.value)} (95% CI {_number(interval.lower)}-"
        f"{_number(interval.upper)}) and {pr_metric.display_label}={_number(pr_metric.value)}"
    )
    population = (
        f"{counts.active_count} actives and {counts.decoy_count} decoys "
        f"({counts.active_fraction:.1%} actives)"
    )
    if interval.lower <= 0.5:
        return (
            f"{values}, evaluated on {population}, remain compatible with chance-level ranking; "
            "these results do not by themselves establish validation."
        )
    mixed_reasons = _mixed_evidence_reasons(input_data)
    if mixed_reasons:
        return (
            f"{values}, on {counts.active_count}:{counts.decoy_count} active/decoy observations, "
            f"provide mixed evidence: {mixed_reasons}; no unqualified discrimination claim "
            "is supported."
        )
    if _has_wide_robustness_interval(input_data):
        return (
            f"{values}, evaluated on {population}, are suggestive, but the wide robustness "
            "interval prevents an unqualified separation claim."
        )
    qualification = (
        ", with interpretation conditional on the stated dataset-quality limitation"
        if has_limitation
        else ""
    )
    return (
        f"{values}, evaluated on {population}, are consistent with separation in this dataset"
        f"{qualification}; these results do not by themselves establish validation."
    )


def _mixed_evidence_reasons(input_data: InterpretationInput) -> str:
    reasons: list[str] = []
    if input_data.pr_metric.value <= input_data.class_counts.active_fraction:
        reasons.append(f"{input_data.pr_metric.display_label} does not exceed class prevalence")
    enrichment_factors = tuple(
        item for item in input_data.early_recognition_metrics if ".ef_" in item.metric_id
    )
    if not any(item.value > 1.0 for item in enrichment_factors):
        reasons.append("EF does not exceed the random-ranking reference of 1")
    bedroc = next(
        item for item in input_data.early_recognition_metrics if item.metric_id == BEDROC_METRIC_ID
    )
    if bedroc.value < BEDROC_INTERPRETATION_MIDPOINT:
        reasons.append(
            f"BEDROC={_number(bedroc.value)} is below the normalized-scale midpoint used only "
            "as an interpretation guard, not a validation criterion"
        )
    return "; ".join(reasons)


def _combined_profile_requires_caution(input_data: InterpretationInput) -> bool:
    return bool(
        input_data.roc_auc_ci.lower <= 0.5
        or _mixed_evidence_reasons(input_data)
        or _has_wide_robustness_interval(input_data)
    )


def _small_sample_statements(
    input_data: InterpretationInput,
) -> tuple[InterpretationStatement, ...]:
    counts = input_data.class_counts
    auc = input_data.roc_auc
    if counts.active_count >= SMALL_ACTIVE_COUNT or auc.value < HIGH_OBSERVED_AUC:
        return ()
    return (
        InterpretationStatement(
            text=(
                f"Despite ROC-AUC={_number(auc.value)}, only {counts.active_count} actives were "
                "analyzed; the estimate therefore carries substantial uncertainty and should "
                "be interpreted with its confidence interval."
            ),
            severity=InterpretationSeverity.CAUTION,
            evidence_refs=(auc.evidence_id, input_data.roc_auc_ci.evidence_id, counts.evidence_id),
            limitation_refs=(counts.evidence_id,),
        ),
    )


def _imbalance_statements(
    input_data: InterpretationInput,
) -> tuple[InterpretationStatement, ...]:
    counts = input_data.class_counts
    ratio = counts.decoy_count / counts.active_count
    if ratio < LARGE_DECOY_TO_ACTIVE_RATIO:
        return ()
    return (
        InterpretationStatement(
            text=(
                f"The dataset contains {counts.decoy_count} decoys for {counts.active_count} "
                f"actives ({_number(ratio)}:1), a substantial class imbalance and "
                "dataset-quality limitation that qualifies discrimination claims."
            ),
            severity=InterpretationSeverity.LIMITATION,
            evidence_refs=(counts.evidence_id,),
            limitation_refs=(counts.evidence_id,),
        ),
    )


def _early_recognition_statement(input_data: InterpretationInput) -> InterpretationStatement:
    metrics = tuple(sorted(input_data.early_recognition_metrics, key=lambda item: item.metric_id))
    values = ", ".join(_metric_value(item) for item in metrics)
    return InterpretationStatement(
        text=(
            f"The supplied early-recognition results were {values}; these descriptive values "
            "should be interpreted jointly with ranking uncertainty and dataset composition."
        ),
        severity=InterpretationSeverity.INFORMATION,
        evidence_refs=tuple(item.evidence_id for item in metrics),
        limitation_refs=(),
    )


def _robustness_statement(input_data: InterpretationInput) -> InterpretationStatement:
    intervals = tuple(sorted(input_data.robustness_intervals, key=lambda item: item.evidence_id))
    widest = max(intervals, key=lambda item: (item.width, item.evidence_id))
    width = _number(widest.width)
    if widest.width > WIDE_ROBUSTNESS_INTERVAL:
        text = (
            f"The widest supplied robustness interval has width {width}; this wide robustness "
            "interval indicates substantial uncertainty around the corresponding point estimate."
        )
        severity = InterpretationSeverity.CAUTION
    else:
        text = (
            f"The supplied robustness intervals have a maximum width of {width}; interval "
            "uncertainty should still be considered alongside point estimates."
        )
        severity = InterpretationSeverity.INFORMATION
    return InterpretationStatement(
        text=text,
        severity=severity,
        evidence_refs=tuple(item.evidence_id for item in intervals),
        limitation_refs=(),
    )


def _warning_statements(
    input_data: InterpretationInput,
) -> tuple[InterpretationStatement, ...]:
    warnings = input_data.dataset_warnings
    if not warnings:
        return ()
    references = tuple(sorted(item.evidence_id for item in warnings))
    noun = "warning" if len(warnings) == 1 else "warnings"
    return (
        InterpretationStatement(
            text=(
                f"The dataset carries {len(warnings)} recorded {noun}; all metric interpretations "
                "remain conditional on resolving or contextualizing these dataset limitations."
            ),
            severity=InterpretationSeverity.LIMITATION,
            evidence_refs=references,
            limitation_refs=references,
        ),
    )


def _dataset_limitation_ids(input_data: InterpretationInput) -> tuple[str, ...]:
    limitations = [item.evidence_id for item in input_data.dataset_warnings]
    counts = input_data.class_counts
    if counts.decoy_count / counts.active_count >= LARGE_DECOY_TO_ACTIVE_RATIO:
        limitations.append(counts.evidence_id)
    return tuple(sorted(set(limitations)))


def _combined_limitation_ids(input_data: InterpretationInput) -> tuple[str, ...]:
    limitations = list(_dataset_limitation_ids(input_data))
    limitations.extend(
        item.evidence_id
        for item in input_data.robustness_intervals
        if item.width > WIDE_ROBUSTNESS_INTERVAL
    )
    return tuple(sorted(set(limitations)))


def _has_wide_robustness_interval(input_data: InterpretationInput) -> bool:
    return any(item.width > WIDE_ROBUSTNESS_INTERVAL for item in input_data.robustness_intervals)


def _validated_input(value: object) -> InterpretationInput:
    if not isinstance(value, InterpretationInput):
        raise TypeError("input_data must be an InterpretationInput.")
    return InterpretationInput.model_validate(value.model_dump(mode="json"))


def _validated_extra_statements(
    values: Sequence[InterpretationStatement], known_ids: frozenset[str]
) -> tuple[InterpretationStatement, ...]:
    if isinstance(values, str | bytes | bytearray) or len(values) > MAX_EXTRA_STATEMENTS:
        raise ValueError("extra_statements must be a bounded statement sequence.")
    statements = tuple(
        InterpretationStatement.model_validate(item.model_dump(mode="json"))
        if isinstance(item, InterpretationStatement)
        else InterpretationStatement.model_validate(item)
        for item in values
    )
    _require_live_references(statements, known_ids)
    return statements


def _require_live_references(
    statements: Sequence[InterpretationStatement], known_ids: frozenset[str]
) -> None:
    for statement in statements:
        references = set(statement.evidence_refs) | set(statement.limitation_refs)
        if not references <= known_ids:
            raise ValueError("Interpretation references must resolve to known evidence IDs.")


def _metric_value(metric: MetricEvidence) -> str:
    return f"{metric.display_label}={_number(metric.value)}"


def _number(value: float) -> str:
    return format(value, ".4g")


def _deduplicated(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


__all__ = [
    "INTERPRETATION_RULE_IDS",
    "InterpretationRuleId",
    "interpret_validation",
]
