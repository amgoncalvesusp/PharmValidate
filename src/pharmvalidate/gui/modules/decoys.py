"""Decoy property-audit and selection-trace presentation."""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from typing import Any, Protocol

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class DecoyApplicationService(Protocol):
    def present_decoy_audit(self, result: Any, selection: Any | None = None) -> Any: ...


ServiceFactory = Callable[[], DecoyApplicationService]


class DecoyAuditModule(QWidget):
    audit_rendered = Signal(object)
    operation_failed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service: DecoyApplicationService | None = None,
        service_factory: ServiceFactory | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("decoyAuditModule")
        self.setAccessibleName("Decoy property audit and selection trace")
        self._service = service
        self._service_factory = service_factory or _load_service
        self._counts = _label(self, "decoyAuditCounts", "Decoy audit counts")
        self._status = _label(self, "decoyAuditStatus", "Decoy audit status")
        self._properties = _properties_table(self)
        self._issues = _table(
            self,
            "decoyIssueTable",
            "Decoy audit warnings and errors",
            ("Severity", "Code", "Rows", "Molecule IDs", "Message"),
        )
        self._trace = _table(
            self,
            "decoySelectionTrace",
            "Selected-decoy candidate trace",
            (
                "Source row",
                "Candidate ID",
                "Outcome",
                "Source active IDs",
                "Source similarities",
                "Maximum similarity",
                "Most similar active",
                "Failed tolerances",
            ),
        )
        self._build_ui()

    def show_results(self, audit_result: Any, selection_result: Any | None = None) -> bool:
        try:
            view = self._application_service().present_decoy_audit(
                audit_result,
                selection_result,
            )
        except Exception as error:
            return self._reject(error, "The decoy audit could not be displayed.")
        self._counts.setText(
            f"Actives: {view.active_count}; decoys: {view.decoy_count}; "
            f"errors: {view.error_count}; warnings: {view.warning_count}"
        )
        self._status.setText(
            "Valid decoy audit." if view.error_count == 0 else "Invalid decoy audit."
        )
        _fill(self._properties, (_property_row(item) for item in view.properties))
        _fill(
            self._issues,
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
        _fill(self._trace, (_trace_row(item) for item in view.trace))
        self.audit_rendered.emit(view)
        return True

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = _label(self, "decoyAuditTitle", "Decoy audit title")
        title.setText("Decoy audit")
        layout.addWidget(title)
        layout.addWidget(self._counts)
        layout.addWidget(self._status)
        layout.addWidget(_section(self, "Descriptor distribution comparison"))
        layout.addWidget(self._properties)
        layout.addWidget(_section(self, "Warnings and errors"))
        layout.addWidget(self._issues)
        layout.addWidget(_section(self, "Candidate-to-active trace"))
        layout.addWidget(self._trace)

    def _application_service(self) -> DecoyApplicationService:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def _reject(self, error: Exception, fallback: str) -> bool:
        message = _safe_message(error, fallback)
        self._status.setText(message)
        self.operation_failed.emit(message)
        return False


def _load_service() -> DecoyApplicationService:
    services = import_module("pharmvalidate.application.services")
    return services.WorkflowService()


def _properties_table(parent: QWidget) -> QTableWidget:
    summary = ("n", "mean", "median", "SD", "min", "max", "Q1", "Q3")
    headers = (
        "Property",
        *(f"Active {name}" for name in summary),
        *(f"Decoy {name}" for name in summary),
        "ASMD",
        "KS",
        "Interpretation",
    )
    return _table(
        parent,
        "decoyDistributionTable",
        "Active and decoy descriptor distribution comparisons",
        tuple(headers),
    )


def _property_row(item: Any) -> tuple[object, ...]:
    return (
        item.property_name,
        item.active_n,
        item.active_mean,
        item.active_median,
        item.active_sample_sd,
        item.active_minimum,
        item.active_maximum,
        item.active_q1,
        item.active_q3,
        item.decoy_n,
        item.decoy_mean,
        item.decoy_median,
        item.decoy_sample_sd,
        item.decoy_minimum,
        item.decoy_maximum,
        item.decoy_q1,
        item.decoy_q3,
        item.asmd,
        item.ks,
        item.interpretation,
    )


def _trace_row(item: Any) -> tuple[object, ...]:
    return (
        item.source_row_number,
        item.candidate_id,
        item.outcome,
        ", ".join(item.source_active_ids),
        ", ".join(_number(value) for value in item.selected_source_similarities),
        item.maximum_similarity,
        item.most_similar_active_id,
        ", ".join(item.failed_tolerances),
    )


def _label(parent: QWidget, name: str, accessible_name: str) -> QLabel:
    label = QLabel(parent)
    label.setObjectName(name)
    label.setAccessibleName(accessible_name)
    label.setWordWrap(True)
    return label


def _section(parent: QWidget, text: str) -> QLabel:
    label = QLabel(text, parent)
    label.setAccessibleName(text)
    return label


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


def _fill(table: QTableWidget, rows) -> None:
    materialized = tuple(rows)
    table.clearContents()
    table.setRowCount(len(materialized))
    for row_index, row in enumerate(materialized):
        for column_index, value in enumerate(row):
            table.setItem(row_index, column_index, QTableWidgetItem(_number(value)))


def _number(value: object) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _safe_message(error: Exception, fallback: str) -> str:
    if type(error).__name__ == "ValidationError":
        return fallback
    if isinstance(error, ValueError):
        normalized = " ".join(str(error).split())
        return normalized[:300] or fallback
    return fallback


__all__ = ["DecoyApplicationService", "DecoyAuditModule"]
