from __future__ import annotations

import ast
import math
import os
from collections.abc import Sequence
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QLabel,
    QTableWidget,
)

from pharmvalidate.application.services import WorkflowService
from pharmvalidate.application.validation_workspace import (
    HitStatusClassificationCommand,
    ModelComparisonBundle,
    ModelMetricBundle,
    ThresholdSelectionCommand,
    ValidationWorkspaceCommand,
)
from pharmvalidate.domain import (
    ColumnMapping,
    DatasetAuditResult,
    DatasetClass,
    DatasetIssue,
    DatasetIssueCode,
    DatasetIssueSeverity,
    DatasetRow,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
    ThresholdMode,
    ValidationInput,
)
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.modules.validation import ValidationWorkspaceModule
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.bedroc import calculate_bedroc
from pharmvalidate.validation.comparison import compare_models
from pharmvalidate.validation.enrichment import calculate_enrichment
from pharmvalidate.validation.pr import run_pr_analysis
from pharmvalidate.validation.robustness import run_robustness_analysis
from pharmvalidate.validation.roc import run_roc_analysis
from pharmvalidate.validation.thresholds import select_threshold


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


def _input(
    labels: list[int],
    scores: Sequence[float | None],
    *,
    states: list[ResultState] | None = None,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
) -> ValidationInput:
    states = states or [ResultState.VALID_SCORE] * len(labels)
    parents = []
    for index, (label, score, state) in enumerate(zip(labels, scores, states, strict=True)):
        observation = PharmacophoreObservation(
            parent_molecule_id=f"P-{index:03d}",
            experimental_class=DatasetClass.ACTIVE if label else DatasetClass.DECOY,
            score=score,
            hit_status={
                ResultState.VALID_SCORE: HitStatus.HIT,
                ResultState.NO_HIT: HitStatus.NO_HIT,
                ResultState.MISSING_FAILED: HitStatus.UNKNOWN,
            }[state],
            result_state=state,
            score_direction=direction,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="results.csv",
                source_sha256=f"{index + 1:064x}",
                source_format=DatasetSourceFormat.CSV,
                header_row=1,
                source_row_number=index + 2,
                adapter_name="test",
                adapter_version="1.0.0",
                adapter_schema_version="1",
                score_direction=direction,
                column_mapping=ColumnMapping(
                    molecule_id="Molecule",
                    experimental_class="Class",
                    score="Score",
                    result_state="State",
                ),
            ),
        )
        parents.append(collapse_to_parent([observation], AggregationPolicy())[0])
    return ValidationInput.from_parent_results(parents)


def _quality(input_data: ValidationInput) -> DatasetAuditResult:
    rows = tuple(
        DatasetRow(
            source_row_number=index + 2,
            molecule_id=sample.parent_molecule_id,
            experimental_class=sample.experimental_class,
        )
        for index, sample in enumerate(input_data.samples)
    )
    return DatasetAuditResult(
        rows=rows,
        issues=(),
        active_count=input_data.active_count,
        decoy_count=input_data.decoy_count,
        error_count=0,
        warning_count=0,
        is_valid=True,
    )


def _workspace(input_data: ValidationInput) -> ValidationWorkspaceCommand:
    roc = run_roc_analysis(input_data)
    return ValidationWorkspaceCommand(
        input_data=input_data,
        roc_result=roc,
        pr_result=run_pr_analysis(input_data),
        enrichment_result=calculate_enrichment(input_data),
        bedroc_result=calculate_bedroc(input_data, 20.0),
        threshold_result=select_threshold(roc, ThresholdMode.YOUDEN_J),
        data_quality=_quality(input_data),
        robustness_result=run_robustness_analysis(input_data, seed=17, replicates=12),
    )


def _model_bundle(name: str, input_data: ValidationInput) -> ModelMetricBundle:
    return ModelMetricBundle(
        model_name=name,
        pr_result=run_pr_analysis(input_data),
        enrichment_result=calculate_enrichment(input_data),
        bedroc_result=calculate_bedroc(input_data, 20.0),
    )


def test_workspace_renders_six_exact_groups_and_canonical_values(qapp: QApplication) -> None:
    input_data = _input([1, 1, 0, 0], [0.9, 0.8, 0.3, 0.1])
    widget = ValidationWorkspaceModule()
    widget.show()

    assert widget.show_validation(_workspace(input_data))

    assert [group.title() for group in widget.findChildren(QGroupBox)] == [
        "Discrimination",
        "Precision under imbalance",
        "Early recognition",
        "Classification at selected threshold",
        "Dataset quality",
        "Robustness",
    ]
    assert _label(widget, "validationRocAuc").text() == "ROC-AUC: 1.0000"
    assert _label(widget, "validationAveragePrecision").text() == "Average Precision: 1.0000"
    assert _label(widget, "validationEf1").text().startswith("EF1%:")
    assert "alpha=20" in _label(widget, "validationBedroc").text()
    assert _label(widget, "validationDatasetQuality").text() == (
        "Active: 2; decoy: 2; errors: 0; warnings: 0"
    )
    assert "replicates: 12" in _label(widget, "validationRobustnessSummary").text()
    _dispose(widget, qapp)


@pytest.mark.parametrize("mode", [ThresholdMode.YOUDEN_J, ThresholdMode.MAX_F1])
def test_precomputed_threshold_shows_canonical_mode_on_initial_render(
    qapp: QApplication,
    mode: ThresholdMode,
) -> None:
    input_data = _input([1, 1, 0, 0], [0.9, 0.8, 0.3, 0.1])
    roc = run_roc_analysis(input_data)
    widget = ValidationWorkspaceModule()

    assert widget.show_validation(
        ValidationWorkspaceCommand(
            input_data=input_data,
            roc_result=roc,
            threshold_result=select_threshold(roc, mode),
        )
    )

    threshold_label = _label(widget, "validationSelectedThreshold").text()
    assert mode.value in threshold_label
    assert "score_threshold" not in threshold_label
    _dispose(widget, qapp)


@pytest.mark.parametrize(
    ("direction", "scores", "expected"),
    [
        (ScoreDirection.HIGHER_IS_BETTER, [0.9, 0.8, 0.3, 0.1], 0.8),
        (ScoreDirection.LOWER_IS_BETTER, [0.1, 0.2, 0.8, 0.9], 0.2),
    ],
)
def test_threshold_controls_delegate_all_modes_and_refresh_every_confusion_value(
    qapp: QApplication,
    direction: ScoreDirection,
    scores: list[float],
    expected: float,
) -> None:
    input_data = _input([1, 1, 0, 0], scores, direction=direction)
    widget = ValidationWorkspaceModule()
    assert widget.show_validation(_workspace(input_data))
    selector = _combo(widget, "validationThresholdMode")
    assert [selector.itemData(i) for i in range(selector.count())] == [
        "user_defined",
        "youden_j",
        "max_balanced_accuracy",
        "max_f1",
    ]

    assert widget.update_threshold("youden_j")
    result = widget.threshold_result

    assert result is not None and result.threshold == expected
    expected_metrics = result.metrics
    displayed = _metrics(widget)
    assert displayed == {
        "TP": str(expected_metrics.tp),
        "TN": str(expected_metrics.tn),
        "FP": str(expected_metrics.fp),
        "FN": str(expected_metrics.fn),
        "Sensitivity": _display(expected_metrics.sensitivity),
        "Specificity": _display(expected_metrics.specificity),
        "Precision": _display(expected_metrics.precision),
        "NPV": _display(expected_metrics.negative_predictive_value),
        "Accuracy": _display(expected_metrics.accuracy),
        "Balanced accuracy": _display(expected_metrics.balanced_accuracy),
        "F1": _display(expected_metrics.f1),
        "MCC": _display(expected_metrics.matthews_correlation_coefficient),
        "FPR": _display(expected_metrics.false_positive_rate),
        "FNR": _display(expected_metrics.false_negative_rate),
        "Youden J": _display(expected_metrics.youden_j),
    }
    _dispose(widget, qapp)


def test_user_threshold_is_required_only_for_user_defined_and_must_be_finite(
    qapp: QApplication,
) -> None:
    input_data = _input([1, 0], [0.9, 0.1])
    widget = ValidationWorkspaceModule()
    assert widget.show_validation(_workspace(input_data))
    spin = widget.findChild(QDoubleSpinBox, "validationUserThreshold")
    assert spin is not None
    assert not spin.isEnabled()
    _combo(widget, "validationThresholdMode").setCurrentIndex(0)
    assert spin.isEnabled()
    _combo(widget, "validationThresholdMode").setCurrentIndex(3)
    assert not spin.isEnabled()

    assert not widget.update_threshold("user_defined", None)
    assert "required" in _label(widget, "validationStatusMessage").text().lower()
    assert widget.update_threshold("max_f1", None)
    assert widget.update_threshold("user_defined", 0.5)
    assert widget.threshold_result is not None
    assert widget.threshold_result.threshold == 0.5
    with pytest.raises(Exception, match="finite"):
        ThresholdSelectionCommand(
            roc_result=run_roc_analysis(input_data),
            mode=ThresholdMode.USER_DEFINED,
            user_threshold=math.inf,
        )
    _dispose(widget, qapp)


def test_roc_without_selected_threshold_keeps_threshold_controls_available(
    qapp: QApplication,
) -> None:
    input_data = _input([1, 1, 0, 0], [0.9, 0.8, 0.3, 0.1])
    widget = ValidationWorkspaceModule()

    assert widget.show_validation(
        ValidationWorkspaceCommand(input_data=input_data, roc_result=run_roc_analysis(input_data))
    )

    assert _group(widget, "validationClassificationGroup").isEnabled()
    assert _combo(widget, "validationThresholdMode").isEnabled()
    assert widget.update_threshold("max_balanced_accuracy")
    assert _metrics(widget)["TP"] == "2"
    assert _metrics(widget)["TN"] == "2"
    _dispose(widget, qapp)


@pytest.mark.parametrize(
    ("direction", "scores"),
    [
        (ScoreDirection.HIGHER_IS_BETTER, [0.9, 0.8, 0.7, 0.1]),
        (ScoreDirection.LOWER_IS_BETTER, [0.1, 0.2, 0.3, 0.9]),
    ],
)
def test_application_threshold_service_preserves_core_ties_and_direction(
    direction: ScoreDirection,
    scores: list[float],
) -> None:
    input_data = _input([1, 0, 1, 0], scores, direction=direction)
    roc = run_roc_analysis(input_data)
    command = ThresholdSelectionCommand(roc_result=roc, mode=ThresholdMode.MAX_F1)

    actual = WorkflowService().select_validation_threshold(command)
    expected = select_threshold(roc, ThresholdMode.MAX_F1)

    assert actual == expected
    assert actual.tie_break_rule == expected.tie_break_rule


def test_model_comparison_shows_exact_metrics_and_every_pairwise_value(
    qapp: QApplication,
) -> None:
    inputs = {
        "Model A": _input([1, 1, 0, 0], [0.9, 0.7, 0.6, 0.1]),
        "Model B": _input([1, 1, 0, 0], [0.8, 0.5, 0.7, 0.2]),
        "Model C": _input([1, 1, 0, 0], [0.6, 0.4, 0.9, 0.3]),
    }
    comparison = compare_models(inputs, correction="holm")
    model_metrics = tuple(_model_bundle(name, data) for name, data in inputs.items())
    missing_ef1 = calculate_enrichment(inputs["Model A"], (0.02, 0.05, 0.10))
    model_metrics = (
        model_metrics[0].model_copy(update={"enrichment_result": missing_ef1}),
        *model_metrics[1:],
    )
    bundle = ModelComparisonBundle(comparison=comparison, models=model_metrics)
    widget = ValidationWorkspaceModule()

    assert widget.show_model_comparison(bundle)
    models = _table(widget, "validationModelComparisonTable")
    pairs = _table(widget, "validationPairwiseComparisonTable")

    assert _headers(models) == [
        "Model",
        "ROC-AUC",
        "CI lower",
        "CI upper",
        "Confidence",
        "Average Precision",
        "EF1%",
        "EF5%",
        "BEDROC",
        "BEDROC alpha",
    ]
    assert _cell(models, 0, 6) == "unavailable"
    assert _cell(models, 0, 7) != "unavailable"
    assert pairs.rowCount() == 3
    assert _headers(pairs) == [
        "First model",
        "Second model",
        "Raw p-value",
        "Adjusted p-value",
        "Correction",
    ]
    assert {_cell(pairs, row, 4) for row in range(3)} == {"holm"}
    for index, pair in enumerate(comparison.pairwise):
        if pair.raw_p_value > 0:
            assert _cell(pairs, index, 2) != "0"
        if pair.adjusted_p_value > 0:
            assert _cell(pairs, index, 3) != "0"
    _dispose(widget, qapp)


def test_model_bundle_rejects_swapped_evidence_duplicate_names_and_mixed_directions() -> None:
    first = _input([1, 1, 0, 0], [0.9, 0.7, 0.6, 0.1])
    second = _input([1, 1, 0, 0], [0.8, 0.5, 0.7, 0.2])
    comparison = compare_models({"A": first, "B": second})

    with pytest.raises(Exception, match="evidence"):
        ModelComparisonBundle(
            comparison=comparison,
            models=(_model_bundle("A", second), _model_bundle("B", first)),
        )
    with pytest.raises(Exception, match="unique"):
        ModelComparisonBundle(
            comparison=comparison,
            models=(_model_bundle("A", first), _model_bundle(" a ", second)),
        )
    lower = _input(
        [1, 1, 0, 0],
        [0.1, 0.2, 0.8, 0.9],
        direction=ScoreDirection.LOWER_IS_BETTER,
    )
    with pytest.raises(Exception, match="evidence|direction"):
        ModelComparisonBundle(
            comparison=comparison,
            models=(_model_bundle("A", lower), _model_bundle("B", second)),
        )


def test_workspace_rejects_analytic_results_from_another_input() -> None:
    first = _input([1, 1, 0, 0], [0.9, 0.8, 0.3, 0.1])
    second = _input([1, 1, 0, 0], [0.8, 0.7, 0.4, 0.2])

    with pytest.raises(Exception, match="evidence"):
        ValidationWorkspaceCommand(
            input_data=first,
            roc_result=run_roc_analysis(first),
            pr_result=run_pr_analysis(second),
        )


def test_binary_only_disables_ranking_but_keeps_hit_status_classification_and_exclusions(
    qapp: QApplication,
) -> None:
    input_data = _input(
        [1, 0, 1],
        [None, None, None],
        states=[ResultState.NO_HIT, ResultState.NO_HIT, ResultState.MISSING_FAILED],
    )
    widget = ValidationWorkspaceModule()
    widget.show()

    assert widget.show_validation(ValidationWorkspaceCommand(input_data=input_data))

    for name in (
        "validationDiscriminationGroup",
        "validationPrecisionGroup",
        "validationEarlyRecognitionGroup",
    ):
        assert not _group(widget, name).isEnabled()
    assert _group(widget, "validationClassificationGroup").isEnabled()
    assert not _combo(widget, "validationThresholdMode").isEnabled()
    guidance = _label(widget, "validationRankingGuidance").text().lower()
    assert "continuous" in guidance and "scores" in guidance
    assert _metrics(widget)["TN"] == "1"
    assert _metrics(widget)["FN"] == "1"
    limitations = _label(widget, "validationLimitations").text().lower()
    assert "missing_failed" in limitations and "p-002" in limitations
    assert "not applicable (hit_status)" in _label(widget, "validationSelectedThreshold").text()
    _dispose(widget, qapp)


def test_hit_status_classification_with_continuous_scores_leaves_ranking_panels_pending(
    qapp: QApplication,
) -> None:
    input_data = _input([1, 0, 1, 0], [0.9, 0.7, 0.4, 0.1])
    service = WorkflowService()
    metrics = service.classify_validation_hit_status(
        HitStatusClassificationCommand(input_data=input_data)
    )
    widget = ValidationWorkspaceModule(service=service)

    assert widget.show_validation(
        ValidationWorkspaceCommand(input_data=input_data, classification_result=metrics)
    )

    assert _group(widget, "validationDiscriminationGroup").isEnabled()
    assert _group(widget, "validationPrecisionGroup").isEnabled()
    assert _group(widget, "validationEarlyRecognitionGroup").isEnabled()
    assert _label(widget, "validationRocAuc").text() == "ROC-AUC: pending"
    assert _label(widget, "validationAveragePrecision").text() == "Average Precision: pending"
    assert _metrics(widget)["TP"] == "2"
    assert _metrics(widget)["TN"] == "0"
    assert _metrics(widget)["FP"] == "2"
    _dispose(widget, qapp)


def test_pending_and_undefined_values_are_never_rendered_as_zero(qapp: QApplication) -> None:
    input_data = _input([1, 0], [0.9, 0.1])
    widget = ValidationWorkspaceModule()

    assert widget.show_validation(ValidationWorkspaceCommand(input_data=input_data))

    assert _label(widget, "validationRocAuc").text() == "ROC-AUC: pending"
    assert _label(widget, "validationAveragePrecision").text() == "Average Precision: pending"
    assert _label(widget, "validationEf1").text() == "EF1%: pending"
    assert _label(widget, "validationRobustnessSummary").text() == "Robustness: pending"
    _dispose(widget, qapp)


def test_dataset_quality_warning_is_visible_with_its_canonical_code(
    qapp: QApplication,
) -> None:
    input_data = _input([1, 0], [0.9, 0.1])
    quality = _quality(input_data).model_copy(
        update={
            "issues": (
                DatasetIssue(
                    code=DatasetIssueCode.UNEXPECTED_CLASS_RATIO,
                    severity=DatasetIssueSeverity.WARNING,
                    message="Class ratio needs review.",
                ),
            ),
            "warning_count": 1,
        }
    )
    widget = ValidationWorkspaceModule()

    assert widget.show_validation(
        ValidationWorkspaceCommand(input_data=input_data, data_quality=quality)
    )

    assert "UNEXPECTED_CLASS_RATIO" in _label(widget, "validationLimitations").text()
    assert "Class ratio needs review." in _label(widget, "validationLimitations").text()
    _dispose(widget, qapp)


def test_gui_validation_module_has_no_scientific_import_or_metric_calculation() -> None:
    path = Path("src/pharmvalidate/gui/modules/validation.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    forbidden = (
        "pharmvalidate.validation",
        "pharmvalidate.datasets",
        "pharmvalidate.projects",
        "pharmvalidate.adapters",
    )
    assert not any(
        name == blocked or name.startswith(blocked + ".")
        for name in imported
        for blocked in forbidden
    )
    calls = {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert calls.isdisjoint({"sum", "min", "max", "statistics", "mean"})


def _label(widget: ValidationWorkspaceModule, name: str) -> QLabel:
    item = widget.findChild(QLabel, name)
    assert item is not None
    return item


def _group(widget: ValidationWorkspaceModule, name: str) -> QGroupBox:
    item = widget.findChild(QGroupBox, name)
    assert item is not None
    return item


def _combo(widget: ValidationWorkspaceModule, name: str) -> QComboBox:
    item = widget.findChild(QComboBox, name)
    assert item is not None
    return item


def _table(widget: ValidationWorkspaceModule, name: str) -> QTableWidget:
    item = widget.findChild(QTableWidget, name)
    assert item is not None
    return item


def _headers(table: QTableWidget) -> list[str]:
    headers = []
    for index in range(table.columnCount()):
        item = table.horizontalHeaderItem(index)
        assert item is not None
        headers.append(item.text())
    return headers


def _cell(table: QTableWidget, row: int, column: int) -> str:
    item = table.item(row, column)
    assert item is not None
    return item.text()


def _metrics(widget: ValidationWorkspaceModule) -> dict[str, str]:
    table = _table(widget, "validationConfusionMetricsTable")
    return {_cell(table, row, 0): _cell(table, row, 1) for row in range(table.rowCount())}


def _display(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.4f}"


def _dispose(widget: ValidationWorkspaceModule, qapp: QApplication) -> None:
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
