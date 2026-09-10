"""Six-panel validation workspace and aligned model-comparison views."""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class ValidationApplicationService(Protocol):
    def present_validation_workspace(self, command: Any) -> Any: ...

    def select_validation_threshold(self, command: Any) -> Any: ...

    def present_model_comparison(self, bundle: Any) -> Any: ...


ServiceFactory = Callable[[], ValidationApplicationService]


class ValidationWorkspaceModule(QWidget):
    threshold_updated = Signal(object)
    comparison_updated = Signal(object)
    operation_failed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service: ValidationApplicationService | None = None,
        service_factory: ServiceFactory | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("validationWorkspaceModule")
        self.setAccessibleName("Validation and model comparison workspace")
        self._service = service
        self._service_factory = service_factory or _load_service
        self._command: Any | None = None
        self._threshold_result: Any | None = None
        self._threshold_publisher: Callable[[Any], None] | None = None
        self._comparison: Any | None = None
        self._export_context: dict[str, str] = {}
        self._export_button = QPushButton("Export current results…", self)
        self._export_button.setObjectName("exportValidationResultsButton")
        self._export_button.setEnabled(False)
        self._export_button.clicked.connect(self._choose_export)
        self._groups = _groups(self)
        self._mode = _threshold_mode(self)
        self._user_threshold = _threshold_spin(self)
        self._confusion = _table(
            self,
            "validationConfusionMetricsTable",
            "Classification confusion metrics",
            ("Metric", "Value"),
        )
        self._model_table = _table(
            self,
            "validationModelComparisonTable",
            "Aligned model performance comparison",
            _MODEL_HEADERS,
        )
        self._pairwise_table = _table(
            self,
            "validationPairwiseComparisonTable",
            "Pairwise model comparison p-values",
            _PAIRWISE_HEADERS,
        )
        self._labels = _labels(self)
        self._mode.currentIndexChanged.connect(self._sync_user_threshold)
        self._build_ui()

    @property
    def threshold_result(self) -> Any | None:
        return self._threshold_result

    def set_threshold_publisher(self, publisher: Callable[[Any], None]) -> None:
        """Managed desktop sessions publish immutable evidence before changing the display."""
        self._threshold_publisher = publisher

    def set_export_context(self, *, project_id: str, run_id: str) -> None:
        self._export_context = {"project_id": project_id, "validation_run_id": run_id}

    def show_validation(self, command: Any) -> bool:
        try:
            presentation = self._application_service().present_validation_workspace(command)
        except Exception as error:
            return self._reject(error, "The validation evidence could not be displayed.")
        self._command = command
        self._threshold_result = getattr(command, "threshold_result", None)
        self._render_workspace(presentation)
        self._labels["status"].setText("Validation evidence loaded.")
        self._export_button.setEnabled(True)
        return True

    def update_threshold(self, mode: Any, user_threshold: float | None = None) -> bool:
        if self._command is None or getattr(self._command, "roc_result", None) is None:
            return self._reject(
                ValueError("Ranking scores are unavailable."),
                "Threshold unavailable.",
            )
        mode_value = getattr(mode, "value", mode)
        if mode_value == "user_defined" and user_threshold is None:
            return self._reject(
                ValueError("A user-defined threshold is required."),
                "A user-defined threshold is required.",
            )
        application = import_module("pharmvalidate.application.validation_workspace")
        try:
            command = application.ThresholdSelectionCommand(
                roc_result=self._command.roc_result,
                mode=mode,
                user_threshold=user_threshold,
            )
            result = self._application_service().select_validation_threshold(command)
            if self._threshold_publisher is not None:
                self._threshold_publisher(result)
                self._labels["status"].setText(
                    "Saving threshold revision; displayed evidence is unchanged."
                )
                return True
        except Exception as error:
            return self._reject(error, "Threshold selection could not be completed.")
        self._threshold_result = result
        self._command = self._command.model_copy(
            update={
                "threshold_result": result,
                "classification_result": result.metrics,
            }
        )
        index = self._mode.findData(result.mode.value)
        if index >= 0:
            self._mode.setCurrentIndex(index)
        self._render_threshold_result(result)
        self._labels["status"].setText("Threshold and confusion metrics updated.")
        self.threshold_updated.emit(result)
        return True

    def show_model_comparison(self, bundle: Any) -> bool:
        try:
            presentation = self._application_service().present_model_comparison(bundle)
            self._comparison = type(bundle).model_validate(bundle.model_dump(mode="json"))
        except Exception as error:
            return self._reject(error, "The model comparison evidence could not be displayed.")
        _fill_table(self._model_table, (_model_values(item) for item in presentation.models))
        _fill_table(self._pairwise_table, (_pair_values(item) for item in presentation.pairwise))
        self._labels["status"].setText("Aligned model comparison loaded.")
        self.comparison_updated.emit(presentation)
        self._export_button.setEnabled(True)
        return True

    def export_results(self, destination: Path) -> Path | None:
        try:
            exports = import_module("pharmvalidate.application.result_exports")
            validation = None if self._command is None else self._command.model_dump(mode="json")
            comparison = (
                None if self._comparison is None else self._comparison.model_dump(mode="json")
            )
            if validation is None and comparison is None:
                raise ValueError("Load validation or comparison evidence before exporting.")
            tables = {}
            if validation is not None:
                tables["Input_samples"] = validation["input_data"]["samples"]
                if validation["roc_result"] is not None:
                    tables["ROC_points"] = validation["roc_result"]["points"]
                metrics = validation["classification_result"]
                if metrics is None and validation["threshold_result"] is not None:
                    metrics = validation["threshold_result"]["metrics"]
                if metrics is not None:
                    tables["Classification"] = [
                        {"metric": key, "value": value}
                        for key, value in metrics.items()
                        if key != "input_data"
                    ]
            if comparison is not None:
                tables["Model_comparison"] = comparison["comparison"]["rows"]
                tables["Pairwise"] = comparison["comparison"]["pairwise"]
            snapshot = exports.ResultExportSnapshot.from_payload(
                kind="validation_workspace",
                payload={"validation": validation, "comparison": comparison},
                metadata={
                    **self._export_context,
                    "comparison_scope": "Supplied model evidence; not a saved validation run.",
                },
                tables=tables,
            )
            result = exports.export_result(snapshot, destination)
        except Exception as error:
            self._reject(error, "Results could not be exported.")
            return None
        self._labels["status"].setText(f"Results exported: {result}")
        return result

    def _choose_export(self) -> None:
        filename, _ = QFileDialog.getSaveFileName(
            self,
            "Export current validation and comparison results",
            "validation-results.json",
            "JSON (*.json);;Workbook (*.xlsx);;CSV bundle (*.zip)",
        )
        if filename:
            self.export_results(Path(filename))

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(self._export_button)
        guidance = self._labels["guidance"]
        guidance.setText("")
        layout.addWidget(guidance)
        self._build_discrimination(layout)
        self._build_precision(layout)
        self._build_early(layout)
        self._build_classification(layout)
        self._build_quality(layout)
        self._build_robustness(layout)
        layout.addWidget(self._labels["limitations"])
        layout.addWidget(self._model_table)
        layout.addWidget(self._pairwise_table)
        layout.addWidget(self._labels["status"])

    def _build_discrimination(self, layout: QVBoxLayout) -> None:
        group, group_layout = self._groups[0]
        group_layout.addWidget(self._labels["roc"])
        layout.addWidget(group)

    def _build_precision(self, layout: QVBoxLayout) -> None:
        group, group_layout = self._groups[1]
        group_layout.addWidget(self._labels["ap"])
        layout.addWidget(group)

    def _build_early(self, layout: QVBoxLayout) -> None:
        group, group_layout = self._groups[2]
        group_layout.addWidget(self._labels["ef1"])
        group_layout.addWidget(self._labels["ef5"])
        group_layout.addWidget(self._labels["bedroc"])
        layout.addWidget(group)

    def _build_classification(self, layout: QVBoxLayout) -> None:
        group, group_layout = self._groups[3]
        controls = QHBoxLayout()
        controls.addWidget(self._mode)
        controls.addWidget(self._user_threshold)
        apply_button = QPushButton("Apply threshold", group)
        apply_button.setObjectName("validationApplyThresholdButton")
        apply_button.setAccessibleName("Apply selected threshold mode")
        apply_button.clicked.connect(self._apply_selected_threshold)
        controls.addWidget(apply_button)
        group_layout.addLayout(controls)
        group_layout.addWidget(self._labels["threshold"])
        group_layout.addWidget(self._confusion)
        layout.addWidget(group)

    def _build_quality(self, layout: QVBoxLayout) -> None:
        group, group_layout = self._groups[4]
        group_layout.addWidget(self._labels["quality"])
        layout.addWidget(group)

    def _build_robustness(self, layout: QVBoxLayout) -> None:
        group, group_layout = self._groups[5]
        group_layout.addWidget(self._labels["robustness"])
        group_layout.addWidget(self._labels["robustness_values"])
        layout.addWidget(group)

    def _apply_selected_threshold(self) -> None:
        value = self._user_threshold.value() if self._mode.currentData() == "user_defined" else None
        self.update_threshold(self._mode.currentData(), value)

    def _sync_user_threshold(self) -> None:
        self._user_threshold.setEnabled(
            self._mode.isEnabled() and self._mode.currentData() == "user_defined"
        )

    def _render_workspace(self, presentation: Any) -> None:
        panels = presentation.groups
        for index, panel in enumerate(panels):
            self._groups[index][0].setEnabled(panel.available)
        self._labels["guidance"].setText(presentation.ranking_guidance)
        self._render_metric_labels(panels)
        self._render_classification(presentation.classification_metrics)
        if self._threshold_result is not None:
            self._render_threshold_result(self._threshold_result)
        self._render_quality(panels[4])
        self._render_robustness(panels[5])
        self._render_limitations(presentation.limitations)
        self._mode.setEnabled(presentation.threshold_enabled)
        if self._threshold_result is not None:
            index = self._mode.findData(self._threshold_result.mode.value)
            if index >= 0:
                self._mode.setCurrentIndex(index)
            if self._threshold_result.user_threshold is not None:
                self._user_threshold.setValue(self._threshold_result.user_threshold)
        self._sync_user_threshold()

    def _render_metric_labels(self, panels: Any) -> None:
        self._labels["roc"].setText(_metric_text(panels[0], "ROC-AUC"))
        self._labels["ap"].setText(_metric_text(panels[1], "Average Precision"))
        self._labels["ef1"].setText(_metric_text(panels[2], "EF1%"))
        self._labels["ef5"].setText(_metric_text(panels[2], "EF5%"))
        bedroc = next(item for item in panels[2].values if item.label.startswith("BEDROC"))
        self._labels["bedroc"].setText(f"{bedroc.label}: {bedroc.value}")

    def _render_classification(self, metrics: Any | None) -> None:
        if metrics is None:
            self._labels["threshold"].setText("Selected threshold: pending")
            self._confusion.clearContents()
            self._confusion.setRowCount(0)
            return
        threshold = getattr(metrics, "threshold", None)
        source = getattr(metrics.source, "value", metrics.source)
        value = "not applicable" if threshold is None else _display_number(threshold)
        self._labels["threshold"].setText(f"Selected threshold: {value} ({source})")
        _fill_table(self._confusion, _confusion_values(metrics))

    def _render_threshold_result(self, result: Any) -> None:
        self._render_classification(result.metrics)
        self._labels["threshold"].setText(
            f"Selected threshold: {_display_number(result.threshold)} ({result.mode.value})"
        )

    def _render_quality(self, panel: Any) -> None:
        if len(panel.values) == 1:
            self._labels["quality"].setText(_metric_text(panel, "Dataset quality"))
            return
        values = {item.label: item.value for item in panel.values}
        self._labels["quality"].setText(
            f"Active: {values['Active']}; decoy: {values['Decoy']}; "
            f"errors: {values['Errors']}; warnings: {values['Warnings']}"
        )

    def _render_robustness(self, panel: Any) -> None:
        if not panel.available:
            self._labels["robustness"].setText(_metric_text(panel, "Robustness"))
            self._labels["robustness_values"].setText("")
            return
        self._labels["robustness"].setText(panel.explanation)
        self._labels["robustness_values"].setText(
            "\n".join(f"{item.label}: {item.value}" for item in panel.values)
        )

    def _render_limitations(self, limitations: Any) -> None:
        self._labels["limitations"].setText(
            "Limitations and warnings: " + ("\n".join(limitations) if limitations else "none")
        )

    def _application_service(self) -> ValidationApplicationService:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def _reject(self, error: Exception, fallback: str) -> bool:
        message = _safe_message(error, fallback)
        self._labels["status"].setText(message)
        self.operation_failed.emit(message)
        return False


_MODEL_HEADERS = (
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
)
_PAIRWISE_HEADERS = (
    "First model",
    "Second model",
    "Raw p-value",
    "Adjusted p-value",
    "Correction",
)


def _load_service() -> ValidationApplicationService:
    services = import_module("pharmvalidate.application.services")
    return services.WorkflowService()


def _groups(parent: QWidget) -> list[tuple[QGroupBox, QVBoxLayout]]:
    specs = (
        ("validationDiscriminationGroup", "Discrimination"),
        ("validationPrecisionGroup", "Precision under imbalance"),
        ("validationEarlyRecognitionGroup", "Early recognition"),
        ("validationClassificationGroup", "Classification at selected threshold"),
        ("validationDatasetQualityGroup", "Dataset quality"),
        ("validationRobustnessGroup", "Robustness"),
    )
    groups = []
    for name, title in specs:
        group = QGroupBox(title, parent)
        group.setObjectName(name)
        group.setAccessibleName(title)
        groups.append((group, QVBoxLayout(group)))
    return groups


def _labels(parent: QWidget) -> dict[str, QLabel]:
    specs = {
        "guidance": ("validationRankingGuidance", "Ranking availability guidance"),
        "roc": ("validationRocAuc", "ROC area under the curve"),
        "ap": ("validationAveragePrecision", "Average Precision"),
        "ef1": ("validationEf1", "Enrichment factor at one percent"),
        "ef5": ("validationEf5", "Enrichment factor at five percent"),
        "bedroc": ("validationBedroc", "BEDROC value and alpha"),
        "threshold": ("validationSelectedThreshold", "Selected classification threshold"),
        "quality": ("validationDatasetQuality", "Dataset quality summary"),
        "robustness": ("validationRobustnessSummary", "Robustness summary"),
        "robustness_values": ("validationRobustnessValues", "Robustness metric intervals"),
        "limitations": ("validationLimitations", "Validation limitations and warnings"),
        "status": ("validationStatusMessage", "Validation workspace status"),
    }
    labels = {}
    for key, (name, accessible) in specs.items():
        label = QLabel(parent)
        label.setObjectName(name)
        label.setAccessibleName(accessible)
        label.setWordWrap(True)
        labels[key] = label
    return labels


def _threshold_mode(parent: QWidget) -> QComboBox:
    selector = QComboBox(parent)
    selector.setObjectName("validationThresholdMode")
    selector.setAccessibleName("Threshold selection mode")
    for label, value in (
        ("User-defined", "user_defined"),
        ("Youden J", "youden_j"),
        ("Maximum balanced accuracy", "max_balanced_accuracy"),
        ("Maximum F1", "max_f1"),
    ):
        selector.addItem(label, value)
    return selector


def _threshold_spin(parent: QWidget) -> QDoubleSpinBox:
    spin = QDoubleSpinBox(parent)
    spin.setObjectName("validationUserThreshold")
    spin.setAccessibleName("Finite user-defined score threshold")
    spin.setDecimals(8)
    spin.setRange(-1_000_000_000.0, 1_000_000_000.0)
    return spin


def _table(
    parent: QWidget,
    name: str,
    accessible_name: str,
    headers: tuple[str, ...],
) -> QTableWidget:
    table = QTableWidget(0, len(headers), parent)
    table.setObjectName(name)
    table.setAccessibleName(accessible_name)
    table.setHorizontalHeaderLabels(list(headers))
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSortingEnabled(False)
    return table


def _metric_text(panel: Any, label: str) -> str:
    item = next(value for value in panel.values if value.label == label)
    return f"{item.label}: {item.value}"


def _confusion_values(metrics: Any):
    values = (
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
    return ((label, _display_metric(value)) for label, value in values)


def _model_values(item: Any) -> tuple[str, ...]:
    return (
        item.model_name,
        item.roc_auc,
        item.ci_lower,
        item.ci_upper,
        item.confidence,
        item.average_precision,
        item.ef1,
        item.ef5,
        item.bedroc,
        item.bedroc_alpha,
    )


def _pair_values(item: Any) -> tuple[str, ...]:
    return (
        item.first_model,
        item.second_model,
        item.raw_p_value,
        item.adjusted_p_value,
        item.correction,
    )


def _fill_table(table: QTableWidget, rows: Any) -> None:
    materialized = tuple(rows)
    table.clearContents()
    table.setRowCount(len(materialized))
    for row_index, row in enumerate(materialized):
        for column_index, value in enumerate(row):
            table.setItem(row_index, column_index, QTableWidgetItem(str(value)))


def _display_metric(value: int | float | None) -> str:
    if value is None:
        return "unavailable"
    return str(value) if isinstance(value, int) else f"{value:.4f}"


def _display_number(value: float) -> str:
    return f"{value:.8g}"


def _safe_message(error: Exception, fallback: str) -> str:
    if isinstance(error, ValueError | OSError):
        normalized = " ".join(str(error).split())
        return normalized[:300] or fallback
    return fallback


__all__ = ["ValidationApplicationService", "ValidationWorkspaceModule"]
