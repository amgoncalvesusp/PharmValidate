"""CrossMiner and generic pharmacophore-result import presentation."""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class PharmacophoreApplicationService(Protocol):
    def import_pharmacophore(self, command: Any) -> Any: ...

    def import_generic_pharmacophore(self, command: Any) -> Any: ...

    def present_pharmacophore_import(self, result: Any) -> Any: ...


ServiceFactory = Callable[[], PharmacophoreApplicationService]


class PharmacophoreResultsModule(QWidget):
    crossminer_source_requested = Signal()
    generic_source_requested = Signal()
    import_completed = Signal(object)
    operation_failed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service: PharmacophoreApplicationService | None = None,
        service_factory: ServiceFactory | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("pharmacophoreResultsModule")
        self.setAccessibleName("Pharmacophore result import")
        self._service = service
        self._service_factory = service_factory or _load_service
        self._mode = _mode_selector(self)
        self._direction = _label(
            self,
            "pharmacophoreScoreDirection",
            "Explicit pharmacophore score direction",
        )
        self._counts = _label(self, "pharmacophoreImportCounts", "Pharmacophore import counts")
        self._status = _label(self, "pharmacophoreImportStatus", "Pharmacophore import status")
        self._table = _result_table(self)
        self._outcome: Any | None = None
        self._build_ui()

    @property
    def import_outcome(self) -> Any | None:
        return self._outcome

    def import_crossminer(
        self,
        source_path: Path | str,
        score_field: str,
        *,
        sheet_name: str | None = None,
        header_row: int = 1,
    ) -> bool:
        application = import_module("pharmvalidate.application.data_quality")
        try:
            command = application.make_crossminer_import_command(
                str(source_path),
                score_field,
                sheet_name=sheet_name,
                header_row=header_row,
            )
            outcome = self._application_service().import_pharmacophore(command)
        except Exception as error:
            return self._reject(error, "The CrossMiner results could not be imported.")
        self._mode.setCurrentIndex(0)
        return self._accept(outcome)

    def import_generic(
        self,
        source_path: Path | str,
        mapping: Any,
        score_direction: Any,
        *,
        sheet_name: str | None = None,
        header_row: int = 1,
        dataset: Any = None,
    ) -> bool:
        application = import_module("pharmvalidate.application.data_quality")
        try:
            command = application.GenericPharmacophoreImportCommand(
                source_path=str(source_path),
                mapping=mapping,
                score_direction=score_direction,
                sheet_name=sheet_name,
                header_row=header_row,
                dataset=dataset,
            )
            outcome = self._application_service().import_generic_pharmacophore(command)
        except Exception as error:
            return self._reject(error, "The generic pharmacophore results could not be imported.")
        self._mode.setCurrentIndex(1)
        return self._accept(outcome)

    def _accept(self, outcome: Any) -> bool:
        try:
            view = self._application_service().present_pharmacophore_import(outcome.result)
        except Exception as error:
            return self._reject(error, "The pharmacophore import result is invalid.")
        self._outcome = outcome
        direction = view.score_direction
        direction_text = "unresolved" if direction is None else direction.value.replace("_", " ")
        self._direction.setText(f"Score direction: {direction_text}")
        self._counts.setText(
            f"Rows: {view.source_row_count}; valid scores: {view.valid_score_count}; "
            f"no-hit: {view.no_hit_count}; missing/failed: {view.missing_failed_count}; "
            f"issues: {view.issue_count}"
        )
        _fill_results(self._table, view.rows)
        self._status.setText(
            f"Imported with {view.adapter_name}; no-hit and missing/failed remain distinct."
        )
        self.import_completed.emit(outcome)
        return True

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = _label(self, "pharmacophoreResultsTitle", "Pharmacophore result import title")
        title.setText("Pharmacophore result import")
        guidance = _label(
            self,
            "pharmacophoreImportGuidance",
            "Pharmacophore import semantic guidance",
        )
        guidance.setText(
            "Import results directly: CrossMiner tables, or SDF/MOL2/CSV/XLSX with generic "
            "mapping and an explicit score direction. Molecular files need experimental "
            "classes, scores and hit/result-state evidence; add a metadata table if missing. "
            "A completed no-hit is not a missing or failed calculation."
        )
        layout.addWidget(title)
        layout.addWidget(self._mode)
        layout.addLayout(self._source_controls())
        layout.addWidget(guidance)
        layout.addWidget(self._direction)
        layout.addWidget(self._counts)
        layout.addWidget(self._table)
        layout.addWidget(self._status)

    def _source_controls(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        crossminer = QPushButton("Import CrossMiner", self)
        crossminer.setObjectName("pharmacophoreImportCrossMinerButton")
        crossminer.setAccessibleName("Select a CrossMiner result spreadsheet")
        crossminer.clicked.connect(self.crossminer_source_requested.emit)
        generic = QPushButton("Import SDF / MOL2 / CSV / XLSX…", self)
        generic.setObjectName("pharmacophoreImportGenericButton")
        generic.setAccessibleName("Import molecular or tabular results with confirmed mapping")
        generic.clicked.connect(self.generic_source_requested.emit)
        layout.addWidget(crossminer)
        layout.addWidget(generic)
        return layout

    def _application_service(self) -> PharmacophoreApplicationService:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def _reject(self, error: Exception, fallback: str) -> bool:
        message = _safe_message(error, fallback)
        self._status.setText(message)
        self.operation_failed.emit(message)
        return False


def _load_service() -> PharmacophoreApplicationService:
    services = import_module("pharmvalidate.application.services")
    return services.WorkflowService()


def _mode_selector(parent: QWidget) -> QComboBox:
    selector = QComboBox(parent)
    selector.setObjectName("pharmacophoreImportMode")
    selector.setAccessibleName("Pharmacophore result source mode")
    selector.addItem("CrossMiner", "crossminer")
    selector.addItem("Generic spreadsheet", "generic")
    return selector


def _result_table(parent: QWidget) -> QTableWidget:
    headers = (
        "Source row",
        "Parent molecule ID",
        "Class",
        "Score",
        "Result state",
        "Issue code",
        "Evidence",
    )
    table = QTableWidget(0, len(headers), parent)
    table.setObjectName("pharmacophoreResultRows")
    table.setAccessibleName("Pharmacophore observations and invalid source rows")
    table.setHorizontalHeaderLabels(list(headers))
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSortingEnabled(False)
    return table


def _fill_results(table: QTableWidget, rows) -> None:
    table.clearContents()
    table.setRowCount(len(rows))
    for row_index, row in enumerate(rows):
        values = (
            row.source_row_number,
            row.parent_molecule_id,
            row.experimental_class,
            row.score,
            row.result_state,
            row.issue_code,
            row.message,
        )
        for column_index, value in enumerate(values):
            table.setItem(row_index, column_index, QTableWidgetItem(_display(value)))


def _label(parent: QWidget, name: str, accessible_name: str) -> QLabel:
    label = QLabel(parent)
    label.setObjectName(name)
    label.setAccessibleName(accessible_name)
    label.setWordWrap(True)
    return label


def _display(value: object) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, float):
        return f"{value:.10g}"
    return str(value)


def _safe_message(error: Exception, fallback: str) -> str:
    if type(error).__name__ == "ValidationError":
        return fallback
    if isinstance(error, ValueError | OSError):
        normalized = " ".join(str(error).split())
        return normalized[:300] or fallback
    return fallback


__all__ = ["PharmacophoreApplicationService", "PharmacophoreResultsModule"]
