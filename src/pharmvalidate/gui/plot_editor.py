"""Publication plot editor backed by typed application commands."""

from __future__ import annotations

import math
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class PlotEditorService(Protocol):
    def edit_plot_specification(self, command: Any) -> Any: ...

    def preview_plot(self, command: Any) -> Any: ...

    def export_plot(self, command: Any) -> Any: ...

    def export_plot_data(self, command: Any) -> Any: ...


ServiceFactory = Callable[[], PlotEditorService]


class _PreviewBridge(QObject):
    completed = Signal(int, object)
    failed = Signal(int, object)


class PlotEditor(QWidget):
    specification_changed = Signal(object)
    preview_updated = Signal(object)
    export_completed = Signal(str)
    data_export_completed = Signal(str)
    operation_failed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        service: PlotEditorService | None = None,
        service_factory: ServiceFactory | None = None,
        debounce_ms: int = 150,
    ) -> None:
        super().__init__(parent)
        if isinstance(debounce_ms, bool) or not isinstance(debounce_ms, int) or debounce_ms < 1:
            raise ValueError("debounce_ms must be a positive integer.")
        self.setObjectName("plotEditor")
        self.setAccessibleName("Publication plot editor")
        self._service = service
        self._service_factory = service_factory or _load_service
        self._source: Any | None = None
        self._base_specification: Any | None = None
        self._last_preview: Any | None = None
        self._revision = 0
        self._disposed = False
        # Matplotlib renderers are serialized; revision tokens still suppress stale work.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="plot-preview")
        executor = self._executor
        self.destroyed.connect(lambda: executor.shutdown(wait=False, cancel_futures=True))
        self._bridge = _PreviewBridge(self)
        self._bridge.completed.connect(self._accept_preview)
        self._bridge.failed.connect(self._reject_preview)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(debounce_ms)
        self._timer.timeout.connect(self._dispatch_preview)
        self._controls = _controls(self)
        self._preview = _preview_label(self)
        self._status = _label("plotEditorStatusMessage", "Plot editor status", self)
        self._preview_status = _label("plotPreviewStatus", "Plot preview status", self)
        self._build_ui()
        self._connect_controls()
        self._sync_custom_dpi()

    @property
    def last_preview(self) -> Any | None:
        return self._last_preview

    def load_plot(self, source: Any, specification: Any) -> bool:
        try:
            application = _application_module()
            application.PlotPreviewCommand(source, specification)
        except Exception as error:
            return self._reject(error, "The plot source or specification is invalid.")
        self._source = source
        self._base_specification = specification
        self._last_preview = None
        _populate_controls(self._controls, specification)
        self._sync_custom_dpi()
        self._status.setText("Plot specification loaded.")
        self._schedule_preview()
        return True

    def load_specification(self, specification: Any, source: Any | None = None) -> bool:
        selected_source = self._source if source is None else source
        if selected_source is None:
            return self._reject(ValueError("A typed plot source is required."), "Plot unavailable.")
        return self.load_plot(selected_source, specification)

    def current_specification(self) -> Any:
        base = self._require_base()
        command = _edit_command(base, self._controls)
        return self._application_service().edit_plot_specification(command)

    def export_plot(self, destination: str | Path, *, overwrite: bool = False) -> Path | None:
        try:
            application = _application_module()
            command = application.PlotExportCommand(
                self._require_source(), self.current_specification(), Path(destination), overwrite
            )
            outcome = self._application_service().export_plot(command)
        except Exception as error:
            self._reject(error, "The plot export could not be completed.")
            return None
        self._status.setText(f"Plot exported to {outcome.path}.")
        self.export_completed.emit(str(outcome.path))
        return outcome.path

    def export_plot_data(self, destination: str | Path, *, overwrite: bool = False) -> Path | None:
        try:
            application = _application_module()
            command = application.PlotDataExportCommand(
                self._require_source(), Path(destination), overwrite
            )
            outcome = self._application_service().export_plot_data(command)
        except Exception as error:
            self._reject(error, "The plot-data export could not be completed.")
            return None
        self._status.setText(f"Plot data exported to {outcome.path}.")
        self.data_export_completed.emit(str(outcome.path))
        return outcome.path

    @property
    def has_source(self) -> bool:
        return self._source is not None

    def current_document(self) -> Any:
        from pharmvalidate.application.plot_documents import PlotDocument

        return PlotDocument(self._require_source(), self.current_specification())

    def save_document(self, destination: str | Path, *, overwrite: bool = False) -> Path | None:
        from pharmvalidate.application.plot_documents import save_plot_document

        try:
            document = self.current_document()
            path = save_plot_document(document, destination, overwrite=overwrite)
        except Exception as error:
            self._reject(error, "The editable plot could not be saved.")
            return None
        self._status.setText(f"Editable plot saved to {path}.")
        return path

    def open_document(self, path: str | Path) -> bool:
        from pharmvalidate.application.plot_documents import load_plot_document

        try:
            document = load_plot_document(path)
        except Exception as error:
            return self._reject(error, "The editable plot could not be opened.")
        return self.load_plot(document.source, document.specification)

    def _document_dialog(self, *, opening: bool) -> None:
        dialog = QFileDialog.getOpenFileName if opening else QFileDialog.getSaveFileName
        path, _ = dialog(
            self,
            "Open editable plot" if opening else "Save editable plot",
            "" if opening else "curve.pharmplot.json",
            "Editable plot (*.json)",
        )
        if path:
            if opening:
                self.open_document(path)
            else:
                self.save_document(path, overwrite=True)  # Qt confirms replacement.

    def closeEvent(self, event: QCloseEvent) -> None:
        self._disposed = True
        self._revision += 1
        self._timer.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        tabs = QTabWidget(self)
        tabs.setAccessibleName("Plot editing sections")
        for title, group in (
            ("Appearance", _appearance_group(self)),
            ("Axes", _axes_group(self)),
            ("Export", _export_group(self)),
        ):
            scroll = QScrollArea(tabs)
            scroll.setWidgetResizable(True)
            scroll.setWidget(group)
            tabs.addTab(scroll, title)
        body = QHBoxLayout()
        tabs.setMaximumWidth(440)
        body.addWidget(tabs, 1)
        body.addWidget(self._preview, 1)
        layout.addLayout(body, 1)
        layout.addWidget(self._preview_status)
        layout.addWidget(self._status)

    def _connect_controls(self) -> None:
        for name in ("title", "font_family", "x_label", "y_label"):
            _line_control(self._controls, name).textChanged.connect(self._schedule_preview)
        for name in ("font_size", "title_font_size", "tick_font_size", "legend_font_size"):
            _double_control(self._controls, name).valueChanged.connect(self._schedule_preview)
        for name in ("legend_visible", "grid_visible"):
            _check_control(self._controls, name).toggled.connect(self._schedule_preview)
        _combo_control(self._controls, "line_style").currentIndexChanged.connect(
            self._combo_changed
        )
        _button_control(self._controls, "save_document").clicked.connect(
            lambda: self._document_dialog(opening=False)
        )
        _button_control(self._controls, "open_document").clicked.connect(
            lambda: self._document_dialog(opening=True)
        )
        for name in ("line_color", "x_minimum", "x_maximum", "x_interval"):
            _line_control(self._controls, name).textChanged.connect(self._schedule_preview)
        for name in ("y_minimum", "y_maximum", "y_interval"):
            _line_control(self._controls, name).textChanged.connect(self._schedule_preview)
        for name in ("line_width", "width", "height"):
            _double_control(self._controls, name).valueChanged.connect(self._schedule_preview)
        _integer_control(self._controls, "custom_dpi").valueChanged.connect(self._schedule_preview)
        for name in ("legend", "unit", "format", "dpi_preset"):
            _combo_control(self._controls, name).currentIndexChanged.connect(self._combo_changed)
        _button_control(self._controls, "export_button").clicked.connect(self._export_from_panel)
        _button_control(self._controls, "data_button").clicked.connect(self._export_data_from_panel)

    def _combo_changed(self) -> None:
        self._sync_custom_dpi()
        self._schedule_preview()

    def _sync_custom_dpi(self) -> None:
        custom = _combo_control(self._controls, "dpi_preset").currentData() == "custom"
        _integer_control(self._controls, "custom_dpi").setEnabled(custom)

    def _schedule_preview(self, *_args: object) -> None:
        if self._base_specification is None or self._disposed:
            return
        self._revision += 1
        self._timer.start()

    def _dispatch_preview(self) -> None:
        revision = self._revision
        try:
            application = _application_module()
            command = application.PlotPreviewCommand(
                self._require_source(), self.current_specification()
            )
        except Exception as error:
            self._reject_preview(revision, error)
            return
        future = self._executor.submit(self._application_service().preview_plot, command)
        future.add_done_callback(lambda item: self._preview_finished(revision, item))

    def _preview_finished(self, revision: int, future: Future[Any]) -> None:
        try:
            outcome = future.result()
        except Exception as error:
            try:
                self._bridge.failed.emit(revision, error)
            except RuntimeError:
                pass
            return
        try:
            self._bridge.completed.emit(revision, outcome)
        except RuntimeError:
            # The editor may be destroyed while a serialized render finishes.
            pass

    def _accept_preview(self, revision: int, outcome: Any) -> None:
        if self._disposed or revision != self._revision:
            return
        pixmap = QPixmap()
        if not pixmap.loadFromData(outcome.png_bytes):
            self._reject_preview(revision, ValueError("Preview output is not a readable PNG."))
            return
        self._preview.show_image(pixmap)
        self._last_preview = outcome
        self._preview_status.setText("Preview updated.")
        self._status.setText("Plot specification updated.")
        self.specification_changed.emit(outcome.specification)
        self.preview_updated.emit(outcome)

    def _reject_preview(self, revision: int, error: object) -> None:
        if self._disposed or revision != self._revision:
            return
        self._preview_status.setText("Preview preserved from the last valid specification.")
        exception = error if isinstance(error, Exception) else ValueError(str(error))
        self._reject(exception, "The plot preview could not be rendered.")

    def _export_from_panel(self) -> None:
        destination = _line_control(self._controls, "destination").text().strip()
        if not destination:
            suffix = _combo_control(self._controls, "format").currentData()
            destination, _ = QFileDialog.getSaveFileName(
                self, "Export plot", f"curve.{suffix}", f"Plot (*.{suffix})"
            )
            if not destination:
                return
            self.export_plot(destination, overwrite=True)
            return
        overwrite = _check_control(self._controls, "overwrite").isChecked()
        self.export_plot(destination, overwrite=overwrite)

    def _export_data_from_panel(self) -> None:
        destination = _line_control(self._controls, "data_destination").text().strip()
        if not destination:
            destination, _ = QFileDialog.getSaveFileName(
                self, "Export plot data", "curve.csv", "CSV (*.csv)"
            )
            if destination:
                self.export_plot_data(destination, overwrite=True)
            return
        overwrite = _check_control(self._controls, "overwrite").isChecked()
        self.export_plot_data(destination, overwrite=overwrite)

    def _application_service(self) -> PlotEditorService:
        if self._service is None:
            self._service = self._service_factory()
        return self._service

    def _require_source(self) -> Any:
        if self._source is None:
            raise ValueError("Load a typed plot source before using the editor.")
        return self._source

    def _require_base(self) -> Any:
        if self._base_specification is None:
            raise ValueError("Load a plot specification before editing it.")
        return self._base_specification

    def _reject(self, error: Exception, fallback: str) -> bool:
        message = _safe_message(error, fallback)
        self._status.setText(message)
        self.operation_failed.emit(message)
        return False


def _edit_command(specification: Any, controls: dict[str, QWidget]) -> Any:
    application = _application_module()
    return application.PlotEditCommand(
        base_specification=specification,
        line_color=_line_control(controls, "line_color").text(),
        line_width=_double_control(controls, "line_width").value(),
        x_minimum=_optional_float(_line_control(controls, "x_minimum").text()),
        x_maximum=_optional_float(_line_control(controls, "x_maximum").text()),
        x_tick_interval=_optional_float(_line_control(controls, "x_interval").text()),
        y_minimum=_optional_float(_line_control(controls, "y_minimum").text()),
        y_maximum=_optional_float(_line_control(controls, "y_maximum").text()),
        y_tick_interval=_optional_float(_line_control(controls, "y_interval").text()),
        legend_location=_combo_control(controls, "legend").currentData(),
        width=_double_control(controls, "width").value(),
        height=_double_control(controls, "height").value(),
        unit=_combo_control(controls, "unit").currentData(),
        export_format=_combo_control(controls, "format").currentData(),
        dpi=_selected_dpi(controls),
        title=_line_control(controls, "title").text(),
        font_family=_line_control(controls, "font_family").text(),
        font_size=_double_control(controls, "font_size").value(),
        title_font_size=_double_control(controls, "title_font_size").value(),
        tick_font_size=(
            None
            if specification.tick_font_size is None
            and _double_control(controls, "font_size").value() == specification.font_size
            and _double_control(controls, "tick_font_size").value() == specification.font_size
            else _double_control(controls, "tick_font_size").value()
        ),
        legend_font_size=_double_control(controls, "legend_font_size").value(),
        x_label=_line_control(controls, "x_label").text(),
        y_label=_line_control(controls, "y_label").text(),
        line_style=_combo_control(controls, "line_style").currentData(),
        legend_visible=_check_control(controls, "legend_visible").isChecked(),
        grid_visible=_check_control(controls, "grid_visible").isChecked(),
    )


def _controls(parent: QWidget) -> dict[str, QWidget]:
    return {
        "title": _line("plotTitle", "Figure title", parent),
        "font_family": _line("plotFontFamily", "Font family", parent),
        "font_size": _double("plotFontSize", "Axis label size", 0.01, 100, parent),
        "title_font_size": _double("plotTitleFontSize", "Title size", 0.01, 150, parent),
        "tick_font_size": _double("plotTickFontSize", "Tick label size", 0.01, 100, parent),
        "legend_font_size": _double("plotLegendFontSize", "Legend size", 0.01, 100, parent),
        "x_label": _line("plotXAxisLabel", "X-axis label", parent),
        "y_label": _line("plotYAxisLabel", "Y-axis label", parent),
        "line_style": _combo(
            "plotLineStyle",
            "Line style",
            tuple((s, s) for s in ("solid", "dashed", "dashdot", "dotted")),
            parent,
        ),
        "legend_visible": _check("plotLegendVisible", "Show legend", parent),
        "grid_visible": _check("plotGridVisible", "Show grid", parent),
        "save_document": _button("plotSaveDocument", "Save editable plot…", parent),
        "open_document": _button("plotOpenDocument", "Open editable plot…", parent),
        "line_color": _line("plotLineColor", "Line color", parent),
        "line_width": _double("plotLineWidth", "Line width", 0.01, 20.0, parent),
        "x_minimum": _line("plotXAxisMinimum", "X-axis minimum", parent),
        "x_maximum": _line("plotXAxisMaximum", "X-axis maximum", parent),
        "x_interval": _line("plotXAxisTickInterval", "X-axis tick interval", parent),
        "y_minimum": _line("plotYAxisMinimum", "Y-axis minimum", parent),
        "y_maximum": _line("plotYAxisMaximum", "Y-axis maximum", parent),
        "y_interval": _line("plotYAxisTickInterval", "Y-axis tick interval", parent),
        "width": _double("plotWidth", "Figure width", 0.01, 100.0, parent),
        "height": _double("plotHeight", "Figure height", 0.01, 100.0, parent),
        "legend": _combo("plotLegendPosition", "Legend position", _LEGEND_ITEMS, parent),
        "unit": _combo("plotFigureUnit", "Figure unit", _UNIT_ITEMS, parent),
        "format": _combo("plotExportFormat", "Export format", _FORMAT_ITEMS, parent),
        "dpi_preset": _combo("plotDpiPreset", "DPI preset", _DPI_ITEMS, parent),
        "custom_dpi": _integer("plotCustomDpi", "Custom DPI", 72, 2400, parent),
        "destination": _line("plotExportDestination", "Plot export destination", parent),
        "data_destination": _line("plotDataExportDestination", "Plot-data CSV destination", parent),
        "overwrite": _check("plotExportOverwrite", "Overwrite existing plot", parent),
        "export_button": _button("plotExportButton", "Export plot", parent),
        "data_button": _button("plotDataExportButton", "Export Plot Data", parent),
    }


_LEGEND_ITEMS = tuple(
    (value, value)
    for value in (
        "best",
        "upper right",
        "upper left",
        "lower left",
        "lower right",
        "center right",
        "center left",
        "lower center",
        "upper center",
        "center",
    )
)
_UNIT_ITEMS = (("Inch", "inch"), ("Centimeter", "centimeter"), ("Millimeter", "millimeter"))
_FORMAT_ITEMS = (("TIFF", "tiff"), ("PNG", "png"), ("SVG", "svg"), ("PDF", "pdf"))
_DPI_ITEMS = (("300", "300"), ("600", "600"), ("1200", "1200"), ("Custom", "custom"))


def _appearance_group(editor: PlotEditor) -> QGroupBox:
    group = QGroupBox("Appearance", editor)
    group.setObjectName("plotAppearanceGroup")
    group.setAccessibleName("Plot appearance controls")
    form = QFormLayout(group)
    for label, name in (
        ("Title", "title"),
        ("Font family", "font_family"),
        ("Axis label size (pt)", "font_size"),
        ("Title size (pt)", "title_font_size"),
        ("Tick label size (pt)", "tick_font_size"),
        ("Legend size (pt)", "legend_font_size"),
        ("Line color", "line_color"),
        ("Line width", "line_width"),
        ("Line style", "line_style"),
        ("", "legend_visible"),
        ("", "grid_visible"),
        ("Legend position", "legend"),
        ("Width", "width"),
        ("Height", "height"),
        ("Unit", "unit"),
    ):
        form.addRow(label, editor._controls[name])
    return group


def _axes_group(editor: PlotEditor) -> QGroupBox:
    group = QGroupBox("Axes", editor)
    group.setObjectName("plotAxesGroup")
    group.setAccessibleName("Plot axis controls")
    form = QFormLayout(group)
    for label, name in (
        ("X label", "x_label"),
        ("Y label", "y_label"),
        ("X minimum", "x_minimum"),
        ("X maximum", "x_maximum"),
        ("X tick interval", "x_interval"),
        ("Y minimum", "y_minimum"),
        ("Y maximum", "y_maximum"),
        ("Y tick interval", "y_interval"),
    ):
        form.addRow(label, editor._controls[name])
    return group


def _export_group(editor: PlotEditor) -> QGroupBox:
    group = QGroupBox("Export", editor)
    group.setObjectName("plotExportGroup")
    group.setAccessibleName("Plot and plot-data export controls")
    layout = QVBoxLayout(group)
    form = QFormLayout()
    for label, name in (
        ("Format", "format"),
        ("DPI", "dpi_preset"),
        ("Custom DPI", "custom_dpi"),
        ("Plot destination", "destination"),
        ("Plot-data destination", "data_destination"),
    ):
        form.addRow(label, editor._controls[name])
    layout.addLayout(form)
    footer = QHBoxLayout()
    for name in ("overwrite", "export_button", "data_button"):
        footer.addWidget(editor._controls[name])
    layout.addLayout(footer)
    documents = QHBoxLayout()
    for name in ("save_document", "open_document"):
        documents.addWidget(editor._controls[name])
    layout.addLayout(documents)
    return group


def _populate_controls(controls: dict[str, QWidget], specification: Any) -> None:
    blockers = [QSignalBlocker(control) for control in controls.values()]
    for name in ("title", "font_family"):
        _line_control(controls, name).setText(getattr(specification, name) or "")
    for name in ("font_size", "title_font_size"):
        _double_control(controls, name).setValue(getattr(specification, name))
    _double_control(controls, "tick_font_size").setValue(
        specification.tick_font_size or specification.font_size
    )
    _double_control(controls, "legend_font_size").setValue(specification.legend.font_size)
    _line_control(controls, "x_label").setText(specification.x_axis.label)
    _line_control(controls, "y_label").setText(specification.y_axis.label)
    _set_combo(_combo_control(controls, "line_style"), specification.line.style.value)
    _check_control(controls, "legend_visible").setChecked(specification.legend.visible)
    _check_control(controls, "grid_visible").setChecked(specification.grid_visible)
    _line_control(controls, "line_color").setText(specification.line.color)
    _double_control(controls, "line_width").setValue(specification.line.width)
    _double_control(controls, "width").setValue(specification.width)
    _double_control(controls, "height").setValue(specification.height)
    _set_combo(_combo_control(controls, "legend"), specification.legend.location)
    _set_combo(_combo_control(controls, "unit"), specification.unit.value)
    _set_combo(_combo_control(controls, "format"), specification.export_format.value)
    _set_dpi(controls, specification.dpi)
    _set_axis(controls, "x", specification.x_axis)
    _set_axis(controls, "y", specification.y_axis)
    del blockers


def _set_axis(controls: dict[str, QWidget], prefix: str, axis: Any) -> None:
    _line_control(controls, f"{prefix}_minimum").setText(_optional_text(axis.minimum))
    _line_control(controls, f"{prefix}_maximum").setText(_optional_text(axis.maximum))
    _line_control(controls, f"{prefix}_interval").setText(_optional_text(_interval(axis.ticks)))


def _set_dpi(controls: dict[str, QWidget], dpi: int) -> None:
    preset = str(dpi) if dpi in {300, 600, 1200} else "custom"
    _set_combo(_combo_control(controls, "dpi_preset"), preset)
    _integer_control(controls, "custom_dpi").setValue(dpi)


def _selected_dpi(controls: dict[str, QWidget]) -> int:
    value = _combo_control(controls, "dpi_preset").currentData()
    return _integer_control(controls, "custom_dpi").value() if value == "custom" else int(value)


def _interval(ticks: tuple[float, ...]) -> float | None:
    if len(ticks) < 2:
        return None
    step = ticks[1] - ticks[0]
    if step <= 0 or any(right - left != step for left, right in zip(ticks, ticks[1:])):
        return None
    return step


def _optional_float(text: str) -> float | None:
    stripped = text.strip()
    if not stripped:
        return None
    value = float(stripped)
    if not math.isfinite(value):
        raise ValueError("Axis values and tick intervals must be finite.")
    return value


def _optional_text(value: float | None) -> str:
    return "" if value is None else repr(value)


def _load_service() -> PlotEditorService:
    return _application_module().PlotApplicationService()


def _application_module() -> Any:
    return import_module("pharmvalidate.application.plot_editor")


def _safe_message(error: Exception, fallback: str) -> str:
    if isinstance(error, ValueError | TypeError | OSError):
        message = " ".join(str(error).split())
        return (message or fallback)[:300]
    return fallback


class _PreviewLabel(QLabel):
    _original: QPixmap | None = None

    def show_image(self, pixmap: QPixmap) -> None:
        self._original = pixmap
        self.setPixmap(
            pixmap.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._original is not None:
            self.show_image(self._original)


def _preview_label(parent: QWidget) -> _PreviewLabel:
    label = _PreviewLabel(parent)
    _identify(label, "plotPreviewImage", "Plot preview image")
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setMinimumSize(240, 160)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
    label.setText("Preview pending.")
    return label


def _line(name: str, accessible: str, parent: QWidget) -> QLineEdit:
    widget = QLineEdit(parent)
    _identify(widget, name, accessible)
    return widget


class _ConciseDoubleSpinBox(QDoubleSpinBox):
    def textFromValue(self, value: float) -> str:
        return self.locale().toString(value, "g", 15)


def _double(
    name: str, accessible: str, minimum: float, maximum: float, parent: QWidget
) -> QDoubleSpinBox:
    widget = _ConciseDoubleSpinBox(parent)
    _identify(widget, name, accessible)
    widget.setRange(minimum, maximum)
    widget.setDecimals(17)
    return widget


def _integer(name: str, accessible: str, minimum: int, maximum: int, parent: QWidget) -> QSpinBox:
    widget = QSpinBox(parent)
    _identify(widget, name, accessible)
    widget.setRange(minimum, maximum)
    return widget


def _combo(
    name: str,
    accessible: str,
    items: tuple[tuple[str, str], ...],
    parent: QWidget,
) -> QComboBox:
    widget = QComboBox(parent)
    _identify(widget, name, accessible)
    for label, value in items:
        widget.addItem(label, value)
    return widget


def _check(name: str, text: str, parent: QWidget) -> QCheckBox:
    widget = QCheckBox(text, parent)
    _identify(widget, name, text)
    return widget


def _button(name: str, text: str, parent: QWidget) -> QPushButton:
    widget = QPushButton(text, parent)
    _identify(widget, name, text)
    return widget


def _label(name: str, accessible: str, parent: QWidget) -> QLabel:
    widget = QLabel(parent)
    _identify(widget, name, accessible)
    widget.setWordWrap(True)
    return widget


def _identify(widget: QWidget, name: str, accessible: str) -> None:
    widget.setObjectName(name)
    widget.setAccessibleName(accessible)


def _set_combo(combo: QComboBox, value: str) -> None:
    index = combo.findData(value)
    if index < 0:
        raise ValueError(f"Unsupported plot control value: {value!r}.")
    combo.setCurrentIndex(index)


def _line_control(controls: dict[str, QWidget], name: str) -> QLineEdit:
    control = controls[name]
    assert isinstance(control, QLineEdit)
    return control


def _double_control(controls: dict[str, QWidget], name: str) -> QDoubleSpinBox:
    control = controls[name]
    assert isinstance(control, QDoubleSpinBox)
    return control


def _integer_control(controls: dict[str, QWidget], name: str) -> QSpinBox:
    control = controls[name]
    assert isinstance(control, QSpinBox)
    return control


def _combo_control(controls: dict[str, QWidget], name: str) -> QComboBox:
    control = controls[name]
    assert isinstance(control, QComboBox)
    return control


def _button_control(controls: dict[str, QWidget], name: str) -> QPushButton:
    control = controls[name]
    assert isinstance(control, QPushButton)
    return control


def _check_control(controls: dict[str, QWidget], name: str) -> QCheckBox:
    control = controls[name]
    assert isinstance(control, QCheckBox)
    return control


__all__ = ["PlotEditor", "PlotEditorService"]
