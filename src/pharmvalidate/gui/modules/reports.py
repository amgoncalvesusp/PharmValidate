"""Report export controls routed exclusively through the application layer."""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class ReportExportProtocol(Protocol):
    def export(self, command: Any) -> Path: ...


class ReportExportModule(QWidget):
    report_exported = Signal(object)
    operation_failed = Signal(str)
    export_destination_requested = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        application_service: ReportExportProtocol | None = None,
        context_provider: Callable[[], tuple[object, str] | None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("reportExportModule")
        self.setAccessibleName("Report exports")
        self._application = application_service
        self._context_provider = context_provider
        self._status = QLabel("Choose a report format.", self)
        self._status.setObjectName("reportStatusMessage")
        self._provenance = QCheckBox("Include full provenance appendix", self)
        self._provenance.setObjectName("includeProvenanceCheckBox")
        self._provenance.setChecked(True)
        self._build_ui()

    def export_report(self, kind: str, destination: Path) -> Path | None:
        module = import_module("pharmvalidate.application.project_lifecycle")
        try:
            context = self._active_context()
            command = module.ReportExportCommand(
                kind=kind,
                destination=destination,
                project_id=context[0],
                run_id=context[1],
                include_full_provenance=self._provenance.isChecked(),
            )
            result = self._service().export(command)
        except Exception as error:
            message = _safe_message(error)
            self._status.setText(message)
            self.operation_failed.emit(message)
            return None
        self._status.setText(f"Exported {kind}: {result}")
        self.report_exported.emit(result)
        return result

    def _active_context(self) -> tuple[object, str]:
        context = None if self._context_provider is None else self._context_provider()
        if context is None:
            raise RuntimeError("No active project/run context is available.")
        return context

    def request_destination(self, kind: str) -> None:
        self.export_destination_requested.emit(kind)

    def _service(self) -> ReportExportProtocol:
        if self._application is None:
            raise RuntimeError("Validated report evidence has not been provided.")
        return self._application

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(self._provenance)
        buttons = QHBoxLayout()
        for kind, text, name in (
            ("pdf", "PDF", "exportPdfReportButton"),
            ("html", "Self-contained HTML", "exportHtmlReportButton"),
            ("workbook", "Full workbook", "exportWorkbookButton"),
            ("methods", "Methods Text", "exportMethodsTextButton"),
        ):
            button = QPushButton(text, self)
            button.setObjectName(name)
            button.setAccessibleName(text)
            button.clicked.connect(
                lambda checked=False, value=kind: self.request_destination(value)
            )
            buttons.addWidget(button)
        layout.addLayout(buttons)
        layout.addWidget(self._status)


def _safe_message(error: Exception) -> str:
    detail = " ".join(str(error).split())
    return f"Report could not be exported. {detail[:240]}".rstrip()


__all__ = ["ReportExportModule", "ReportExportProtocol"]
