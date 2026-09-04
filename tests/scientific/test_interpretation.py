from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from pharmvalidate.reports.interpretation import INTERPRETATION_RULE_IDS, interpret_validation
from pharmvalidate.reports.models import (
    ClassCountEvidence,
    InterpretationInput,
    InterpretationSeverity,
    InterpretationStatement,
    IntervalEvidence,
    MetricEvidence,
    WarningEvidence,
)


def _input(
    *,
    auc: float = 0.86,
    lower: float = 0.70,
    upper: float = 0.95,
    actives: int = 40,
    decoys: int = 400,
    robustness_lower: float = 0.71,
    robustness_upper: float = 0.94,
    pr_value: float = 0.52,
    ef_value: float = 8.0,
    bedroc_value: float = 0.64,
    warnings: tuple[WarningEvidence, ...] = (),
) -> InterpretationInput:
    return InterpretationInput(
        roc_auc=MetricEvidence(
            evidence_id="metric.roc_auc",
            metric_id="pharmvalidate.metric.roc_auc.v1",
            display_label="ROC-AUC",
            value=auc,
        ),
        roc_auc_ci=IntervalEvidence(
            evidence_id="metric.roc_auc.ci95",
            metric_id="pharmvalidate.metric.roc_auc_ci95.v1",
            display_label="ROC-AUC 95% CI",
            point_estimate=auc,
            lower=lower,
            upper=upper,
        ),
        pr_metric=MetricEvidence(
            evidence_id="metric.average_precision",
            metric_id="pharmvalidate.metric.average_precision.v1",
            display_label="Average Precision",
            value=pr_value,
        ),
        early_recognition_metrics=(
            MetricEvidence(
                evidence_id="metric.ef_1_percent",
                metric_id="pharmvalidate.metric.ef_1_percent.v1",
                display_label="EF1%",
                value=ef_value,
            ),
            MetricEvidence(
                evidence_id="metric.bedroc",
                metric_id="pharmvalidate.metric.bedroc.v1",
                display_label="BEDROC (alpha=20)",
                value=bedroc_value,
            ),
        ),
        class_counts=ClassCountEvidence(
            evidence_id="dataset.class_counts",
            active_count=actives,
            decoy_count=decoys,
            total_count=actives + decoys,
            active_fraction=actives / (actives + decoys),
        ),
        robustness_intervals=(
            IntervalEvidence(
                evidence_id="robustness.roc_auc.bootstrap_ci95",
                metric_id="pharmvalidate.metric.roc_auc.v1",
                display_label="Bootstrap ROC-AUC 95% interval",
                point_estimate=0.84,
                lower=robustness_lower,
                upper=robustness_upper,
            ),
        ),
        dataset_warnings=warnings,
    )


def test_statement_requires_metric_or_warning_evidence() -> None:
    with pytest.raises(ValidationError, match="at least one evidence reference"):
        InterpretationStatement(
            text="An unsupported interpretation.",
            severity=InterpretationSeverity.INFORMATION,
            evidence_refs=(),
            limitation_refs=(),
        )


def test_engine_is_deterministic_and_every_sentence_has_live_evidence() -> None:
    input_data = _input()

    first = interpret_validation(input_data)
    second = interpret_validation(input_data.model_copy())

    assert first == second
    assert first
    known_ids = input_data.evidence_ids
    for statement in first:
        assert statement.evidence_refs
        assert set(statement.evidence_refs) <= known_ids
        assert set(statement.limitation_refs) <= known_ids
        assert statement.text.endswith(".")
    assert all("validated" not in statement.text.casefold() for statement in first)
    assert INTERPRETATION_RULE_IDS == (
        "pharmvalidate.interpretation.combined_ranking.v1",
        "pharmvalidate.interpretation.small_active_uncertainty.v1",
        "pharmvalidate.interpretation.early_recognition.v1",
        "pharmvalidate.interpretation.robustness.v1",
        "pharmvalidate.interpretation.dataset_warnings.v1",
    )


def test_high_auc_with_few_actives_explicitly_reports_uncertainty() -> None:
    statements = interpret_validation(_input(actives=8, decoys=160, auc=0.93, lower=0.65))
    combined = " ".join(statement.text for statement in statements).casefold()

    assert "uncertainty" in combined
    uncertainty = next(statement for statement in statements if "uncertainty" in statement.text)
    assert "dataset.class_counts" in uncertainty.evidence_refs
    assert "metric.roc_auc.ci95" in uncertainty.evidence_refs


def test_auc_is_interpreted_with_ci_pr_and_class_ratio_not_as_a_single_threshold() -> None:
    statements = interpret_validation(_input(auc=0.91, lower=0.48, upper=0.99))
    overview = statements[0]

    assert "compatible with chance-level ranking" in overview.text
    assert {
        "metric.roc_auc",
        "metric.roc_auc.ci95",
        "metric.average_precision",
        "dataset.class_counts",
    } <= set(overview.evidence_refs)
    assert "validated" not in overview.text.casefold()


def test_contradictory_pr_and_early_enrichment_prevent_separation_claim() -> None:
    overview = interpret_validation(
        _input(
            auc=0.90,
            lower=0.75,
            upper=0.97,
            pr_value=0.01,
            ef_value=0.0,
            bedroc_value=0.01,
        )
    )[0]

    assert "mixed" in overview.text
    assert "does not exceed class prevalence" in overview.text
    assert "random-ranking reference of 1" in overview.text
    assert "consistent with separation" not in overview.text
    assert "metric.average_precision" in overview.evidence_refs
    assert "metric.ef_1_percent" in overview.evidence_refs
    assert "metric.bedroc" in overview.evidence_refs
    assert "robustness.roc_auc.bootstrap_ci95" in overview.evidence_refs


def test_low_bedroc_alone_qualifies_otherwise_favorable_metrics() -> None:
    overview = interpret_validation(
        _input(
            auc=0.90,
            lower=0.75,
            upper=0.97,
            pr_value=0.52,
            ef_value=8.0,
            bedroc_value=0.01,
        )
    )[0]

    assert "mixed" in overview.text
    assert "BEDROC=0.01" in overview.text
    assert "normalized-scale midpoint" in overview.text
    assert "interpretation guard" in overview.text
    assert "consistent with separation" not in overview.text
    assert "validated" not in overview.text.casefold()


def test_decoy_imbalance_blocks_unqualified_discrimination_claim() -> None:
    warning = WarningEvidence(
        evidence_id="warning.decoy_property_imbalance",
        code="DECOY_PROPERTY_IMBALANCE",
        message="Decoy property distributions differ from the active set.",
    )
    statements = interpret_validation(
        _input(actives=10, decoys=500, auc=0.90, lower=0.75, warnings=(warning,))
    )

    overview = statements[0]
    assert "dataset-quality limitation" in overview.text
    assert "warning.decoy_property_imbalance" in overview.limitation_refs
    for statement in statements:
        if "separation" in statement.text.casefold():
            assert statement.limitation_refs
            assert "limitation" in statement.text.casefold()


def test_class_imbalance_is_named_even_without_external_warning() -> None:
    statements = interpret_validation(
        _input(actives=10, decoys=500, auc=0.90, lower=0.75, warnings=())
    )
    imbalance = next(item for item in statements if "50:1" in item.text)

    assert "class imbalance" in imbalance.text
    assert "dataset-quality limitation" in imbalance.text
    assert imbalance.limitation_refs == ("dataset.class_counts",)


def test_early_recognition_and_robustness_are_described_from_supplied_results() -> None:
    statements = interpret_validation(_input(robustness_lower=0.39, robustness_upper=0.96))
    combined = " ".join(statement.text for statement in statements)

    assert "EF1%=8" in combined
    assert "BEDROC (alpha=20)=0.64" in combined
    assert "wide robustness interval" in combined
    assert "metric.ef_1_percent" in next(
        item.evidence_refs for item in statements if "EF1%" in item.text
    )
    assert "robustness.roc_auc.bootstrap_ci95" in next(
        item.evidence_refs for item in statements if "wide robustness interval" in item.text
    )


def test_input_rejects_duplicate_or_contradictory_evidence() -> None:
    payload = _input().model_dump(mode="json")
    payload["pr_metric"]["evidence_id"] = "metric.roc_auc"
    with pytest.raises(ValidationError, match="Evidence IDs must be unique"):
        InterpretationInput.model_validate(payload)

    payload = _input().model_dump(mode="json")
    payload["roc_auc_ci"]["point_estimate"] = 0.85
    with pytest.raises(ValidationError, match="ROC-AUC point estimates must agree"):
        InterpretationInput.model_validate(payload)

    payload = _input().model_dump(mode="json")
    payload["roc_auc_ci"]["lower"] = 0.90
    with pytest.raises(ValidationError, match="lower <= point_estimate <= upper"):
        InterpretationInput.model_validate(payload)

    payload = _input().model_dump(mode="json")
    payload["class_counts"]["total_count"] += 1
    with pytest.raises(ValidationError, match="Total count must equal"):
        InterpretationInput.model_validate(payload)


@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf, True, "0.8"])
def test_models_reject_nonfinite_or_coerced_metric_values(bad_value: object) -> None:
    with pytest.raises(ValidationError, match="finite real number"):
        MetricEvidence(
            evidence_id="metric.roc_auc",
            metric_id="pharmvalidate.metric.roc_auc.v1",
            display_label="ROC-AUC",
            value=bad_value,  # type: ignore[arg-type]
        )


def test_models_reject_orphan_refs_and_model_copy_bypasses() -> None:
    with pytest.raises(ValueError, match="known evidence IDs"):
        interpret_validation(
            _input(),
            extra_statements=(
                InterpretationStatement(
                    text="A syntactically valid but orphaned statement.",
                    severity=InterpretationSeverity.CAUTION,
                    evidence_refs=("missing.evidence",),
                    limitation_refs=(),
                ),
            ),
        )

    statement = InterpretationStatement(
        text="A supported statement.",
        severity=InterpretationSeverity.INFORMATION,
        evidence_refs=("metric.roc_auc",),
        limitation_refs=(),
    )
    with pytest.raises(ValidationError, match="at least one evidence reference"):
        statement.model_copy(update={"evidence_refs": ()})

    input_data = _input()
    with pytest.raises(ValidationError, match="ROC-AUC point estimates must agree"):
        input_data.model_copy(
            update={
                "roc_auc": input_data.roc_auc.model_copy(update={"value": 0.1}),
            }
        )


def test_text_and_identifiers_are_bounded_and_warning_content_is_not_interpolated() -> None:
    warning = WarningEvidence(
        evidence_id="warning.template_probe",
        code="DECOY_TEMPLATE_PROBE",
        message="{{7 * 7}} do not render me",
    )
    statements = interpret_validation(_input(warnings=(warning,)))
    combined = " ".join(item.text for item in statements)

    assert "{{" not in combined
    assert "49" not in combined
    with pytest.raises(ValidationError, match="at most 500 characters"):
        InterpretationStatement(
            text="x" * 501,
            severity=InterpretationSeverity.INFORMATION,
            evidence_refs=("metric.roc_auc",),
            limitation_refs=(),
        )
    with pytest.raises(ValidationError, match="stable identifier"):
        WarningEvidence(
            evidence_id="../../escape",
            code="WARNING",
            message="unsafe ID",
        )
    payload = _input().model_dump(mode="json")
    payload["dataset_warnings"] = [
        {
            "evidence_id": f"warning.limit_{index}",
            "code": f"LIMIT_{index}",
            "message": "bounded warning",
        }
        for index in range(33)
    ]
    with pytest.raises(ValidationError, match="at most 32 items"):
        InterpretationInput.model_validate(payload)


def test_strict_json_round_trip_preserves_immutable_models() -> None:
    input_data = _input()
    restored = InterpretationInput.model_validate_json(input_data.model_dump_json())
    statement = interpret_validation(restored)[0]
    restored_statement = InterpretationStatement.model_validate_json(statement.model_dump_json())

    assert restored == input_data
    assert restored_statement == statement
    with pytest.raises(ValidationError, match="true integer"):
        ClassCountEvidence(
            evidence_id="dataset.class_counts",
            active_count=10.0,  # type: ignore[arg-type]
            decoy_count=100,
            total_count=110,
            active_fraction=10 / 110,
        )
