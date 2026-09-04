"""Molecular conversion presentation backed only by typed application services."""

from __future__ import annotations

from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QByteArray, Signal
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class MolecularApplicationService(Protocol):
    def convert(self, command: Any) -> Any: ...

    def export(self, command: Any) -> Any: ...


ServiceFactory = Callable[[], MolecularApplicationService]


class MolecularConversionModule(QWidget):
    source_selection_requested = Signal()
    export_requested = Signal(str)
    conversion_completed = Signal(object)
    export_completed = Signal(object)
    operation_failed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service: MolecularApplicationService | None = None,
        service_factory: ServiceFactory | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("molecularConversionModule")
        self.setAccessibleName("Molecular conversion")
        self._service = service
        self._service_factory = service_factory or _load_service
        self._outcome: Any | None = None
        self._record_selector = _record_selector(self)
        self._preview = _structure_preview(self)
        self._warning = _message_label(
            self,
            "molecularConfidenceWarning",
            "Molecular conversion confidence warning",
        )
        self._failure_summary = _message_label(
            self,
            "molecularFailureSummary",
            "Molecular conversion failure summary",
        )
        self._failures = _failure_list(self)
        self._status = _message_label(
            self,
            "molecularStatusMessage",
            "Molecular conversion status",
        )
        self._metadata: dict[str, QLabel] = {}
        self._build_ui()
        self._record_selector.currentIndexChanged.connect(self._render_selected)

    @property
    def conversion_outcome(self) -> Any | None:
        return self._outcome

    def load_source(self, source_path: Path | str) -> bool:
        application = import_module("pharmvalidate.application.molecular")
        self._clear_results()
        try:
            command = application.MolecularConversionCommand(source_path=str(source_path))
            outcome = self._application_service().convert(command)
            if not isinstance(outcome, application.MolecularConversionOutcome):
                raise TypeError("The conversion service returned an invalid typed outcome.")
        except Exception as error:
            return self._reject(error, "The molecular source could not be converted.")
        self._outcome = outcome
        self._render_outcome()
        self.conversion_completed.emit(outcome)
        return True

    def _clear_results(self) -> None:
        self._outcome = None
        self._record_selector.blockSignals(True)
        self._record_selector.clear()
        self._record_selector.blockSignals(False)
        self._preview.load(QByteArray())
        for label in self._metadata.values():
            label.setText("—")
        self._warning.clear()
        self._warning.hide()
        self._failure_summary.setText("0 conversion failure(s)")
        self._failures.clear()
        self._failures.hide()

    def export_records(self, output_path: Path | str, export_format: str) -> bool:
        if self._outcome is None or not self._outcome.result.results:
            return self._reject(ValueError(), "Convert at least one molecule before export.")
        application = import_module("pharmvalidate.application.molecular")
        try:
            command = application.MolecularExportCommand(
                records=self._outcome.result.results,
                output_path=str(output_path),
                format=export_format,
            )
            outcome = self._application_service().export(command)
        except Exception as error:
            return self._reject(error, "The molecular export could not be written.")
        self._status.setText(
            f"Exported {outcome.record_count} molecule(s) to {outcome.output_path}"
        )
        self.export_completed.emit(outcome)
        return True

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(_title(self))
        layout.addLayout(self._source_controls())
        layout.addWidget(self._record_selector)
        content = QHBoxLayout()
        content.addWidget(self._preview, 1)
        content.addWidget(self._metadata_group(), 1)
        layout.addLayout(content)
        layout.addWidget(self._warning)
        layout.addWidget(self._failure_summary)
        layout.addWidget(self._failures)
        layout.addLayout(self._export_controls())
        layout.addWidget(self._status)

    def _source_controls(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        select = QPushButton("Select SDF / MOL2 / PDB", self)
        select.setObjectName("molecularSelectSourceButton")
        select.setAccessibleName("Select an SDF, MOL2, or PDB molecular source")
        select.clicked.connect(self.source_selection_requested.emit)
        formats = QLabel("Supported input: .sdf, .mol2, .pdb", self)
        formats.setObjectName("molecularSupportedFormats")
        formats.setAccessibleName("Supported molecular source formats")
        layout.addWidget(select)
        layout.addWidget(formats, 1)
        return layout

    def _metadata_group(self) -> QGroupBox:
        group = QGroupBox("2D / QC metadata", self)
        group.setObjectName("molecularMetadataGroup")
        layout = QGridLayout(group)
        fields = (
            ("ID", "molecularIdValue"),
            ("Canonical SMILES", "molecularCanonicalSmilesValue"),
            ("Isomeric SMILES", "molecularIsomericSmilesValue"),
            ("Atoms", "molecularAtomCountValue"),
            ("Heavy atoms", "molecularHeavyAtomCountValue"),
            ("Formal charge", "molecularFormalChargeValue"),
            ("Defined stereocenters", "molecularStereoCountValue"),
        )
        for row, (title, object_name) in enumerate(fields):
            value = QLabel("—", group)
            value.setObjectName(object_name)
            value.setAccessibleName(title)
            value.setTextInteractionFlags(value.textInteractionFlags())
            value.setWordWrap(True)
            self._metadata[object_name] = value
            layout.addWidget(QLabel(title, group), row, 0)
            layout.addWidget(value, row, 1)
        return group

    def _export_controls(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        for export_format in ("smi", "csv", "xlsx"):
            button = QPushButton(f"Export {export_format.upper()}", self)
            button.setObjectName(f"molecularExport{export_format.upper()}Button")
            button.setAccessibleName(f"Export converted molecules as {export_format.upper()}")
            button.clicked.connect(
                lambda _checked=False, value=export_format: self.export_requested.emit(value)
            )
            layout.addWidget(button)
        return layout

    def _render_outcome(self) -> None:
        assert self._outcome is not None
        selector = self._record_selector
        selector.blockSignals(True)
        selector.clear()
        for preview in self._outcome.previews:
            selector.addItem(preview.result.record.user_id)
        selector.blockSignals(False)
        failures = self._outcome.result.failures
        self._failure_summary.setText(f"{len(failures)} conversion failure(s)")
        self._failures.clear()
        for failure in failures:
            self._failures.addItem(
                f"Record {failure.source_locator.record_index}: {failure.message}"
            )
        self._failures.setVisible(bool(failures))
        self._status.setText(
            f"Converted {self._outcome.result.success_count} of "
            f"{self._outcome.result.total_count} record(s)."
        )
        self._render_selected()

    def _render_selected(self, _index: int = -1) -> None:
        if self._outcome is None or not self._outcome.previews:
            return
        index = max(0, self._record_selector.currentIndex())
        preview = self._outcome.previews[index]
        result = preview.result
        self._preview.load(QByteArray(preview.structure_svg.encode("utf-8")))
        values = {
            "molecularIdValue": result.record.user_id,
            "molecularCanonicalSmilesValue": result.canonical_smiles,
            "molecularIsomericSmilesValue": result.isomeric_smiles,
            "molecularAtomCountValue": str(result.atom_count),
            "molecularHeavyAtomCountValue": str(result.heavy_atom_count),
            "molecularFormalChargeValue": str(result.formal_charge),
            "molecularStereoCountValue": str(result.defined_stereocenter_count),
        }
        for object_name, value in values.items():
            self._metadata[object_name].setText(value)
        warnings = tuple(item.message for item in result.warnings)
        if result.confidence.value != "high" and not warnings:
            warnings = (f"Conversion confidence is {result.confidence.value}; review bond orders.",)
        self._warning.setText(" ".join(warnings))
        self._warning.setVisible(bool(warnings))

    def _application_service(self) -> MolecularApplicationService:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def _reject(self, error: Exception, fallback: str) -> bool:
        safe = _safe_message(error, fallback)
        self._status.setText(safe)
        self.operation_failed.emit(safe)
        return False


def _load_service() -> MolecularApplicationService:
    services = import_module("pharmvalidate.application.services")
    return services.WorkflowService()


def _title(parent: QWidget) -> QLabel:
    label = QLabel("Molecular conversion", parent)
    label.setObjectName("molecularConversionTitle")
    label.setAccessibleName("Molecular conversion module title")
    return label


def _record_selector(parent: QWidget) -> QComboBox:
    selector = QComboBox(parent)
    selector.setObjectName("molecularRecordSelector")
    selector.setAccessibleName("Converted molecule selector")
    return selector


def _structure_preview(parent: QWidget) -> QSvgWidget:
    preview = QSvgWidget(parent)
    preview.setObjectName("molecularStructurePreview")
    preview.setAccessibleName("Two-dimensional molecular structure preview")
    preview.setMinimumSize(300, 190)
    return preview


def _message_label(parent: QWidget, object_name: str, accessible_name: str) -> QLabel:
    label = QLabel(parent)
    label.setObjectName(object_name)
    label.setAccessibleName(accessible_name)
    label.setWordWrap(True)
    return label


def _failure_list(parent: QWidget) -> QListWidget:
    items = QListWidget(parent)
    items.setObjectName("molecularFailureList")
    items.setAccessibleName("Molecular conversion failures")
    items.setMaximumHeight(100)
    return items


def _safe_message(error: Exception, fallback: str) -> str:
    if type(error).__name__ == "ValidationError":
        return fallback
    if isinstance(error, ValueError | FileExistsError):
        normalized = " ".join(str(error).split())
        return normalized[:300] or fallback
    return fallback


__all__ = ["MolecularApplicationService", "MolecularConversionModule"]
