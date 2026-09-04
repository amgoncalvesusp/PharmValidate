"""Dataset audit, active-selection, and pre-ROC gate presentation."""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class DatasetApplicationService(Protocol):
    def present_dataset_audit(self, result: Any) -> Any: ...

    def present_active_selection(self, result: Any) -> Any: ...

    def build_data_quality_gate(self, command: Any) -> Any: ...

    def review_data_quality_warnings(self, command: Any) -> Any: ...


ServiceFactory = Callable[[], DatasetApplicationService]


class DatasetValidationModule(QWidget):
    dataset_rendered = Signal(object)
    selection_rendered = Signal(object)
    gate_updated = Signal(object)
    warning_review_requested = Signal()
    operation_failed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service: DatasetApplicationService | None = None,
        service_factory: ServiceFactory | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("datasetValidationModule")
        self.setAccessibleName("Dataset validation and pre-ROC data quality gate")
        self._service = service
        self._service_factory = service_factory or _load_service
        self._gate_snapshot: Any | None = None
        self._gate_command: Any | None = None
        self._labels: dict[str, QLabel] = {}
        self._dataset_table = _table(
            self,
            "datasetAuditRows",
            "Dataset audit rows",
            ("Row", "Molecule ID", "Class", "Disposition", "Issue codes", "Evidence"),
        )
        self._dataset_issues = _table(
            self,
            "datasetAuditIssues",
            "Dataset audit warnings and errors",
            ("Severity", "Code", "Rows", "Molecule IDs", "Message"),
        )
        self._selection_table = _table(
            self,
            "activeSelectionTrace",
            "Active-selection trace",
            ("Row", "Molecule ID", "Outcome", "Details"),
        )
        self._review_button = QPushButton("Review current warnings", self)
        self._review_button.setObjectName("dataQualityReviewWarningsButton")
        self._review_button.setAccessibleName("Review every current data quality warning")
        self._review_button.setEnabled(False)
        self._review_button.clicked.connect(self.warning_review_requested.emit)
        self._build_ui()

    @property
    def gate_snapshot(self) -> Any | None:
        return self._gate_snapshot

    def show_dataset_audit(self, result: Any) -> bool:
        try:
            view = self._application_service().present_dataset_audit(result)
        except Exception as error:
            return self._reject(error, "The dataset audit could not be displayed.")
        self._render_dataset_summary(view)
        _fill_table(
            self._dataset_table,
            (
                (
                    row.source_row_number,
                    row.molecule_id,
                    row.experimental_class,
                    row.disposition,
                    ", ".join(row.issue_codes),
                    " | ".join(row.evidence),
                )
                for row in view.rows
            ),
        )
        _fill_table(
            self._dataset_issues,
            (
                (
                    item.severity,
                    item.code,
                    ", ".join(map(str, item.source_row_numbers)),
                    ", ".join(item.molecule_ids),
                    item.message,
                )
                for item in view.issues
            ),
        )
        self.dataset_rendered.emit(view)
        return True

    def show_active_selection(self, result: Any) -> bool:
        try:
            view = self._application_service().present_active_selection(result)
        except Exception as error:
            return self._reject(error, "The active-selection trace could not be displayed.")
        self._labels["activeSelectionFunnel"].setText(view.funnel_text)
        self._labels["activeSelectionStages"].setText(
            "; ".join(f"{stage.label}: {stage.count}" for stage in view.stages)
        )
        self._labels["activeSelectionWarnings"].setText(
            "\n".join(f"{item.code}: {item.message}" for item in view.warnings)
        )
        _fill_table(
            self._selection_table,
            (
                (item.source_row_number, item.molecule_id, item.outcome, item.details)
                for item in view.trace
            ),
        )
        self.selection_rendered.emit(view)
        return True

    def show_data_quality_gate(self, command: Any) -> Any | None:
        try:
            snapshot = self._application_service().build_data_quality_gate(command)
        except Exception as error:
            self._reject(error, "The data quality gate could not be evaluated.")
            return None
        self._gate_snapshot = snapshot
        self._gate_command = command
        self._render_gate(snapshot)
        self.gate_updated.emit(snapshot)
        return snapshot

    def review_gate_warnings(
        self,
        *,
        project_root: Path | str,
        run_id: str,
        reviewed_by: str,
    ) -> bool:
        if self._gate_snapshot is None or self._gate_command is None:
            return self._reject(ValueError(), "Evaluate the data quality gate before review.")
        application = import_module("pharmvalidate.application.data_quality")
        try:
            command = application.DataQualityWarningReviewCommand(
                gate_command=self._gate_command,
                expected_input_digest=self._gate_snapshot.input_digest,
                warning_ids=self._gate_snapshot.warning_ids,
                project_root=str(project_root),
                run_id=run_id,
                reviewed_by=reviewed_by,
            )
            snapshot = self._application_service().review_data_quality_warnings(command)
        except Exception as error:
            return self._reject(error, "The warning review was not recorded.")
        self._gate_snapshot = snapshot
        self._render_gate(snapshot)
        self.gate_updated.emit(snapshot)
        return True

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = _label(self, "datasetValidationTitle", "Dataset validation title")
        title.setText("Dataset validation")
        layout.addWidget(title)
        tabs = QTabWidget(self)
        tabs.setObjectName("datasetValidationTabs")
        tabs.setAccessibleName("Dataset audit, active selection, and data quality gate")
        tabs.addTab(self._dataset_tab(), "Dataset audit")
        tabs.addTab(self._selection_tab(), "Active selection")
        tabs.addTab(self._gate_tab(), "Pre-ROC gate")
        layout.addWidget(tabs)

    def _dataset_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        summary = QGroupBox("Audit summary", tab)
        grid = QGridLayout(summary)
        fields = (
            ("datasetActiveCount", "Active count"),
            ("datasetDecoyCount", "Decoy count"),
            ("datasetClassRatio", "Active-to-decoy class ratio"),
            ("datasetDuplicateCount", "Duplicate ID row count"),
            ("datasetConflictCount", "Class conflict row count"),
            ("datasetMissingCount", "Missing value row count"),
            ("datasetIssueCount", "Dataset error and warning counts"),
        )
        for index, (name, accessible) in enumerate(fields):
            label = _label(summary, name, accessible)
            self._labels[name] = label
            grid.addWidget(label, index // 2, index % 2)
        layout.addWidget(summary)
        layout.addWidget(self._dataset_table)
        layout.addWidget(self._dataset_issues)
        return tab

    def _selection_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        funnel = _label(tab, "activeSelectionFunnel", "Active-selection stage counts")
        funnel.setText("No selection loaded")
        stages = _label(tab, "activeSelectionStages", "Named active-selection stages")
        warnings = _label(tab, "activeSelectionWarnings", "Active-selection warnings")
        self._labels.update(
            activeSelectionFunnel=funnel,
            activeSelectionStages=stages,
            activeSelectionWarnings=warnings,
        )
        layout.addWidget(funnel)
        layout.addWidget(stages)
        layout.addWidget(warnings)
        layout.addWidget(self._review_button)
        layout.addWidget(self._selection_table)
        return tab

    def _gate_tab(self) -> QWidget:
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        summary = _label(tab, "dataQualityGateCounts", "Pre-ROC data quality counts")
        status = _label(tab, "dataQualityGateStatus", "Pre-ROC data quality status")
        digest = _label(tab, "dataQualityGateDigest", "Pre-ROC input evidence digest")
        warnings = _label(tab, "dataQualityGateWarnings", "Warnings requiring review")
        self._labels.update(
            dataQualityGateCounts=summary,
            dataQualityGateStatus=status,
            dataQualityGateDigest=digest,
            dataQualityGateWarnings=warnings,
        )
        layout.addWidget(summary)
        layout.addWidget(status)
        layout.addWidget(digest)
        layout.addWidget(warnings)
        return tab

    def _render_dataset_summary(self, view: Any) -> None:
        ratio = "undefined (no decoys)" if view.class_ratio is None else f"{view.class_ratio:.6g}"
        values = {
            "datasetActiveCount": f"Active: {view.active_count}",
            "datasetDecoyCount": f"Decoy: {view.decoy_count}",
            "datasetClassRatio": f"Active/decoy ratio: {ratio}",
            "datasetDuplicateCount": f"Duplicate rows: {view.duplicate_count}",
            "datasetConflictCount": f"Conflict rows: {view.conflict_count}",
            "datasetMissingCount": f"Missing-value rows: {view.missing_value_count}",
            "datasetIssueCount": f"Errors: {view.error_count}; warnings: {view.warning_count}",
        }
        for name, text in values.items():
            self._labels[name].setText(text)

    def _render_gate(self, snapshot: Any) -> None:
        self._labels["dataQualityGateCounts"].setText(
            f"Active: {snapshot.active_count}; decoy: {snapshot.decoy_count}; "
            f"valid scores: {snapshot.hit_count}; no-hit: {snapshot.no_hit_count}; "
            f"missing/failed: {snapshot.missing_failed_count}; duplicate IDs: "
            f"{snapshot.duplicate_id_count}; conflicts: {snapshot.conflict_count}; "
            f"errors: {snapshot.error_count}; warnings: {snapshot.warning_count}"
        )
        self._labels["dataQualityGateDigest"].setText(f"Input SHA-256: {snapshot.input_digest}")
        self._labels["dataQualityGateWarnings"].setText(
            "\n".join(
                f"{item.code}: {item.message} [{item.issue_id}]"
                for item in snapshot.issues
                if item.severity == "warning"
            )
        )
        self._labels["dataQualityGateStatus"].setText(_gate_status(snapshot))
        self._review_button.setEnabled(
            bool(snapshot.warning_ids) and not snapshot.critical_ids and snapshot.review is None
        )

    def _application_service(self) -> DatasetApplicationService:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def _reject(self, error: Exception, fallback: str) -> bool:
        message = _safe_message(error, fallback)
        status = self._labels.get("dataQualityGateStatus")
        if status is not None:
            status.setText(message)
        self.operation_failed.emit(message)
        return False


def _load_service() -> DatasetApplicationService:
    services = import_module("pharmvalidate.application.services")
    return services.WorkflowService()


def _label(parent: QWidget, object_name: str, accessible_name: str) -> QLabel:
    label = QLabel(parent)
    label.setObjectName(object_name)
    label.setAccessibleName(accessible_name)
    label.setWordWrap(True)
    return label


def _table(
    parent: QWidget,
    object_name: str,
    accessible_name: str,
    headers: tuple[str, ...],
) -> QTableWidget:
    table = QTableWidget(0, len(headers), parent)
    table.setObjectName(object_name)
    table.setAccessibleName(accessible_name)
    table.setHorizontalHeaderLabels(list(headers))
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSortingEnabled(False)
    return table


def _fill_table(table: QTableWidget, rows) -> None:
    materialized = tuple(rows)
    table.clearContents()
    table.setRowCount(len(materialized))
    for row_index, row in enumerate(materialized):
        for column_index, value in enumerate(row):
            table.setItem(row_index, column_index, QTableWidgetItem(_display(value)))


def _display(value: object) -> str:
    if value is None or value == "":
        return "—"
    return str(value)


def _gate_status(snapshot: Any) -> str:
    if snapshot.critical_ids:
        return "Blocked: critical data quality errors must be corrected."
    if snapshot.review_is_stale:
        return "Blocked: the warning review is stale for the current input digest."
    if snapshot.warning_ids and snapshot.review is None:
        return "Blocked: explicit review of every current warning is required."
    return "Ready for ROC validation."


def _safe_message(error: Exception, fallback: str) -> str:
    if type(error).__name__ == "ValidationError":
        return fallback
    if isinstance(error, ValueError | OSError):
        normalized = " ".join(str(error).split())
        return normalized[:300] or fallback
    return fallback


__all__ = ["DatasetApplicationService", "DatasetValidationModule"]
