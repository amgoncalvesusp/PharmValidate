from __future__ import annotations

import ast
import csv
import os
import threading
from concurrent.futures import Future
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
)

from pharmvalidate.application.plot_editor import (
    PlotApplicationService,
    PlotDataExportCommand,
    PlotEditCommand,
    PlotExportCommand,
    PlotPreviewCommand,
    PlotPreviewOutcome,
    PlotSource,
    build_plot_specification,
    generate_axis_ticks,
)
from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.domain.plots import ExportFormat, PlotSpecification, PlotType
from pharmvalidate.domain.validation import ValidationInput
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.plot_editor import PlotEditor
from pharmvalidate.plotting import get_plot_preset
from pharmvalidate.validation import AggregationPolicy, collapse_to_parent
from pharmvalidate.validation.roc import run_roc_analysis


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


class FakePlotService:
    def __init__(self) -> None:
        self.preview_commands: list[PlotPreviewCommand] = []
        self.export_commands: list[PlotExportCommand] = []
        self.data_commands: list[PlotDataExportCommand] = []

    def edit_plot_specification(self, command: PlotEditCommand) -> PlotSpecification:
        return build_plot_specification(command)

    def preview_plot(self, command: PlotPreviewCommand) -> PlotPreviewOutcome:
        self.preview_commands.append(command)
        return PlotPreviewOutcome(command.source, command.specification, _PNG_BYTES)

    def export_plot(self, command: PlotExportCommand):
        self.export_commands.append(command)
        return type("Outcome", (), {"path": command.destination})()

    def export_plot_data(self, command: PlotDataExportCommand):
        self.data_commands.append(command)
        return type("Outcome", (), {"path": command.destination})()


_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc````\x00"
    b"\x00\x00\x05\x00\x01\xa5\xf6E@\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_gui_controls_serialize_every_requested_value_exactly(qapp: QApplication) -> None:
    source = PlotSource.roc(_roc_result())
    base = get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={"title": "Preserved title", "annotations": ()}
    )
    editor = PlotEditor(service=FakePlotService(), debounce_ms=30)
    assert editor.load_plot(source, base)

    _line(editor, "plotLineColor").setText("#112233")
    _double(editor, "plotLineWidth").setValue(2.25)
    _line(editor, "plotXAxisMinimum").setText("-0.25")
    _line(editor, "plotXAxisMaximum").setText("1.25")
    _line(editor, "plotXAxisTickInterval").setText("0.5")
    _line(editor, "plotYAxisMinimum").setText("0")
    _line(editor, "plotYAxisMaximum").setText("1")
    _line(editor, "plotYAxisTickInterval").setText("0.2")
    _select(editor, "plotLegendPosition", "lower left")
    _double(editor, "plotWidth").setValue(8.9)
    _double(editor, "plotHeight").setValue(7.1)
    _select(editor, "plotFigureUnit", "centimeter")
    _select(editor, "plotExportFormat", "pdf")
    _select(editor, "plotDpiPreset", "custom")
    _integer(editor, "plotCustomDpi").setValue(475)

    payload = editor.current_specification().model_dump(mode="json")

    assert payload["line"] == {
        "color": "#112233",
        "width": 2.25,
        "style": "solid",
        "alpha": 1.0,
    }
    assert payload["x_axis"] == {
        "minimum": -0.25,
        "maximum": 1.25,
        "ticks": [-0.25, 0.25, 0.75, 1.25],
        "label": "False positive rate",
    }
    assert payload["y_axis"]["ticks"] == [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    assert payload["legend"]["location"] == "lower left"
    assert (payload["width"], payload["height"]) == (8.9, 7.1)
    assert payload["unit"] == "centimeter"
    assert payload["export_format"] == "pdf"
    assert payload["dpi"] == 475
    assert payload["title"] == "Preserved title"
    assert payload["preset_id"] is None
    _dispose(editor, qapp)


def test_unedited_controls_preserve_the_complete_base_specification(qapp: QApplication) -> None:
    base = get_plot_preset("publication_double_column", PlotType.ROC).model_copy(
        update={
            "width": 7.123456789012345,
            "height": 4.123456789012345,
            "line": {
                "color": "#0B5AA5",
                "width": 1.123456789012345,
                "style": "solid",
                "alpha": 1.0,
            },
        }
    )
    editor = PlotEditor(service=FakePlotService())
    assert editor.load_plot(PlotSource.roc(_roc_result()), base)
    assert editor.current_specification() == base
    _dispose(editor, qapp)


def test_typography_controls_and_editable_document_roundtrip(qapp, tmp_path):
    editor = PlotEditor(service=FakePlotService())
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    for name, text in (
        ("plotTitle", "My ROC"),
        ("plotFontFamily", "DejaVu Serif"),
        ("plotXAxisLabel", "FPR"),
        ("plotYAxisLabel", "TPR"),
    ):
        _line(editor, name).setText(text)
    for name, value in (
        ("plotFontSize", 13),
        ("plotTitleFontSize", 18),
        ("plotTickFontSize", 10),
        ("plotLegendFontSize", 11),
    ):
        _double(editor, name).setValue(value)
    _select(editor, "plotLineStyle", "dashed")
    grid = editor.findChild(QCheckBox, "plotGridVisible")
    assert grid is not None
    grid.setChecked(True)
    spec = editor.current_specification()
    assert (spec.title, spec.font_family, spec.font_size) == ("My ROC", "DejaVu Serif", 13)
    assert (spec.title_font_size, spec.tick_font_size, spec.legend.font_size) == (18, 10, 11)
    assert spec.x_axis.label == "FPR" and spec.y_axis.label == "TPR"
    assert spec.grid_visible and spec.line.style.value == "dashed"
    path = tmp_path / "roc.pharmplot.json"
    assert editor.save_document(path) == path
    reopened = PlotEditor(service=FakePlotService())
    assert reopened.open_document(path)
    assert reopened.current_specification() == spec
    assert reopened._source == editor._source
    _dispose(editor, qapp)
    _dispose(reopened, qapp)


def test_editable_plot_document_rejects_untrusted_payloads(qapp, tmp_path):
    from pharmvalidate.application.plot_documents import load_plot_document

    path = tmp_path / "bad.json"
    for content in (
        '{"schema_version":"1","schema_version":"2"}',
        '{"x":NaN}',
        "[" * 100 + "0" + "]" * 100,
    ):
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            load_plot_document(path)


@pytest.mark.parametrize("kind", tuple(PlotType))
def test_all_plot_documents_roundtrip_with_validated_evidence(qapp, tmp_path, kind):
    from pharmvalidate.application.plot_documents import (
        PlotDocument,
        load_plot_document,
        save_plot_document,
    )
    from pharmvalidate.validation.enrichment import calculate_enrichment
    from pharmvalidate.validation.pr import run_pr_analysis

    data = _validation_input()
    source = {
        PlotType.ROC: PlotSource.roc(_roc_result()),
        PlotType.PR: PlotSource.precision_recall(run_pr_analysis(data)),
        PlotType.ENRICHMENT: PlotSource.enrichment({"model": calculate_enrichment(data)}),
        PlotType.SCORE_DISTRIBUTION: PlotSource.score_distribution({"model": data}),
    }[kind]
    document = PlotDocument(source, get_plot_preset("publication_single_column", kind))
    path = save_plot_document(document, tmp_path / "plot.json")
    assert load_plot_document(path) == document
    with pytest.raises(FileExistsError):
        save_plot_document(document, path)
    assert load_plot_document(path) == document


def test_plot_document_size_limit_and_tampered_result(qapp, tmp_path, monkeypatch):
    import json

    from pharmvalidate.application import plot_documents as documents

    path = tmp_path / "plot.json"
    documents.save_plot_document(
        documents.PlotDocument(PlotSource.roc(_roc_result()), _spec()), path
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["source"]["requested_direction_auc"] = 0.1
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError):
        documents.load_plot_document(path)
    monkeypatch.setattr(documents, "MAX_DOCUMENT_BYTES", 1)
    with pytest.raises(ValueError, match="20 MiB"):
        documents.load_plot_document(path)


def test_export_uses_file_dialog_when_destination_empty(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    service = FakePlotService()
    editor = PlotEditor(service=service)
    editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    path = tmp_path / "curve.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(path), ""))
    editor._export_from_panel()
    assert service.export_commands[-1].destination == path
    assert service.export_commands[-1].overwrite
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: ("", ""))
    editor._export_from_panel()
    assert len(service.export_commands) == 1
    _dispose(editor, qapp)


def test_compact_plot_editor_keeps_preview_beside_concise_controls(qapp):
    editor = PlotEditor(service=FakePlotService())
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    editor.resize(880, 300)
    editor.show()
    qapp.processEvents()
    title = _line(editor, "plotTitle")
    preview = _label(editor, "plotPreviewImage")
    assert editor.height() <= 320
    assert (
        preview.mapTo(editor, preview.rect().topLeft()).x()
        > title.mapTo(editor, title.rect().topLeft()).x()
    )
    assert _double(editor, "plotFontSize").text() == "8"
    _dispose(editor, qapp)


def test_axis_ticks_are_deterministic_and_only_include_a_coherent_upper_endpoint() -> None:
    assert generate_axis_ticks(0.0, 1.0, 0.3) == (0.0, 0.3, 0.6, 0.9)
    assert generate_axis_ticks(-0.25, 1.25, 0.5) == (-0.25, 0.25, 0.75, 1.25)


def test_named_plot_sources_are_snapshotted_and_normalized_labels_stay_unique() -> None:
    input_data = _validation_input()
    mutable = {"model-a": input_data}

    source = PlotSource.score_distribution(mutable)
    mutable["later"] = input_data

    assert source.series == {"model-a": input_data}
    with pytest.raises(ValueError, match="unique"):
        PlotSource.score_distribution({" model-a": input_data, "model-a ": input_data})


@pytest.mark.parametrize(
    ("minimum", "maximum", "interval", "message"),
    [
        (0.0, 1.0, 0.0, "positive"),
        (0.0, 1.0, float("inf"), "finite"),
        (1.0, 0.0, 0.1, "less"),
        (0.0, 1.0, 0.0001, "1,000"),
    ],
)
def test_axis_tick_validation_rejects_invalid_or_explosive_inputs(
    minimum: float, maximum: float, interval: float, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        generate_axis_ticks(minimum, maximum, interval)


def test_invalid_inputs_are_user_visible_and_do_not_preview(qapp: QApplication) -> None:
    service = FakePlotService()
    editor = PlotEditor(service=service, debounce_ms=20)
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    _wait(qapp, 80)
    service.preview_commands.clear()

    _line(editor, "plotLineColor").setText("not-a-color")
    _line(editor, "plotXAxisMinimum").setText("NaN")
    _wait(qapp, 80)

    assert service.preview_commands == []
    assert "finite" in _label(editor, "plotEditorStatusMessage").text().lower()
    _dispose(editor, qapp)


def test_preview_is_single_shot_debounced_and_uses_latest_specification(
    qapp: QApplication,
) -> None:
    service = FakePlotService()
    editor = PlotEditor(service=service, debounce_ms=60)
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    _wait(qapp, 120)
    service.preview_commands.clear()

    _double(editor, "plotLineWidth").setValue(1.75)
    _double(editor, "plotWidth").setValue(4.0)
    _double(editor, "plotHeight").setValue(3.2)
    qapp.processEvents()
    assert service.preview_commands == []
    _wait(qapp, 120)

    assert len(service.preview_commands) == 1
    latest = service.preview_commands[0].specification
    assert (latest.line.width, latest.width, latest.height) == (1.75, 4.0, 3.2)
    assert _label(editor, "plotPreviewStatus").text() == "Preview updated."
    _dispose(editor, qapp)


def test_stale_preview_completion_is_suppressed(qapp: QApplication) -> None:
    first_started = threading.Event()
    release_first = threading.Event()
    service = _BlockingPreviewService(first_started, release_first)
    editor = PlotEditor(service=service, debounce_ms=15)
    shown: list[float] = []
    editor.preview_updated.connect(lambda outcome: shown.append(outcome.specification.line.width))
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    _wait_until(qapp, first_started.is_set)

    _double(editor, "plotLineWidth").setValue(3.0)
    _wait(qapp, 60)
    release_first.set()
    _wait_until(qapp, lambda: 3.0 in shown)
    _wait(qapp, 120)

    assert shown == [3.0]
    assert editor.last_preview is not None
    assert editor.last_preview.specification.line.width == 3.0
    _dispose(editor, qapp)


def test_closing_editor_invalidates_in_flight_preview_and_shuts_down_safely(
    qapp: QApplication,
) -> None:
    first_started = threading.Event()
    release_first = threading.Event()
    service = _BlockingPreviewService(first_started, release_first)
    editor = PlotEditor(service=service, debounce_ms=15)
    shown: list[object] = []
    editor.preview_updated.connect(shown.append)
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    _wait_until(qapp, first_started.is_set)

    editor.close()
    release_first.set()
    _wait(qapp, 100)

    assert shown == []
    editor.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_late_success_signal_is_not_reclassified_as_a_render_failure(
    qapp: QApplication,
) -> None:
    editor = PlotEditor(service=FakePlotService())
    source = PlotSource.roc(_roc_result())
    outcome = PlotPreviewOutcome(source, _spec(), _PNG_BYTES)
    bridge = _DestroyedSuccessBridge()
    editor._bridge = bridge  # type: ignore[assignment]
    future: Future[PlotPreviewOutcome] = Future()
    future.set_result(outcome)

    editor._preview_finished(1, future)

    assert bridge.failures == []
    _dispose(editor, qapp)


@pytest.mark.parametrize(
    ("format_value", "suffix", "dpi_value"),
    [("tiff", ".tiff", 300), ("png", ".png", 600), ("svg", ".svg", 1200), ("pdf", ".pdf", 525)],
)
def test_export_panel_routes_all_formats_and_dpi(
    qapp: QApplication,
    tmp_path: Path,
    format_value: str,
    suffix: str,
    dpi_value: int,
) -> None:
    service = FakePlotService()
    editor = PlotEditor(service=service)
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    _select(editor, "plotExportFormat", format_value)
    preset = str(dpi_value) if dpi_value in {300, 600, 1200} else "custom"
    _select(editor, "plotDpiPreset", preset)
    if preset == "custom":
        _integer(editor, "plotCustomDpi").setValue(dpi_value)
    destination = tmp_path / f"plot{suffix}"

    assert editor.export_plot(destination) == destination
    command = service.export_commands[-1]
    assert command.specification.export_format.value == format_value
    assert command.specification.dpi == dpi_value
    assert command.overwrite is False
    _dispose(editor, qapp)


def test_real_export_rejects_extension_mismatch_and_existing_destination(tmp_path: Path) -> None:
    service = PlotApplicationService()
    source = PlotSource.roc(_roc_result())
    pdf_spec = _spec().model_copy(update={"export_format": ExportFormat.PDF})

    with pytest.raises(ValueError, match="extension"):
        service.export_plot(PlotExportCommand(source, pdf_spec, tmp_path / "roc.png"))
    existing = tmp_path / "roc.pdf"
    existing.write_bytes(b"user-owned")
    with pytest.raises(FileExistsError):
        service.export_plot(PlotExportCommand(source, pdf_spec, existing))
    assert existing.read_bytes() == b"user-owned"


def test_source_type_mismatch_is_rejected_before_render(tmp_path: Path) -> None:
    source = PlotSource.roc(_roc_result())
    wrong = get_plot_preset("presentation", PlotType.PR)
    service = PlotApplicationService()

    with pytest.raises(ValueError, match="source.*plot type|plot type.*source"):
        service.preview_plot(PlotPreviewCommand(source, wrong))
    with pytest.raises(ValueError, match="source.*plot type|plot type.*source"):
        service.export_plot(PlotExportCommand(source, wrong, tmp_path / "wrong.tiff"))


def test_real_preview_uses_precomputed_result_without_mutating_or_recomputing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _roc_result()
    before = result.model_dump(mode="json")
    source = PlotSource.roc(result)
    specification = _spec()
    monkeypatch.setattr(
        "pharmvalidate.validation.roc.run_roc_analysis",
        lambda *_args, **_kwargs: pytest.fail("preview must not recalculate ROC"),
    )

    outcome = PlotApplicationService().preview_plot(PlotPreviewCommand(source, specification))

    assert outcome.png_bytes.startswith(b"\x89PNG")
    assert outcome.specification == specification
    assert result.model_dump(mode="json") == before


def test_plot_data_export_routes_to_existing_safe_csv_exporter(tmp_path: Path) -> None:
    source = PlotSource.score_distribution({"=danger": _validation_input()})
    destination = tmp_path / "distribution.csv"

    outcome = PlotApplicationService().export_plot_data(PlotDataExportCommand(source, destination))

    assert outcome.path == destination
    with destination.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert rows[0]["series"] == "'=danger"
    assert rows[0]["parent_molecule_id"].startswith("'=parent")
    with pytest.raises(FileExistsError):
        PlotApplicationService().export_plot_data(PlotDataExportCommand(source, destination))


def test_gui_plot_data_action_uses_typed_command_without_overwrite(
    qapp: QApplication, tmp_path: Path
) -> None:
    service = FakePlotService()
    editor = PlotEditor(service=service)
    source = PlotSource.roc(_roc_result())
    assert editor.load_plot(source, _spec())
    destination = tmp_path / "roc.csv"

    assert editor.export_plot_data(destination) == destination

    command = service.data_commands[-1]
    assert command.source == source
    assert command.destination == destination
    assert command.overwrite is False
    _dispose(editor, qapp)


def test_plot_data_panel_honors_explicit_overwrite_selection(
    qapp: QApplication, tmp_path: Path
) -> None:
    service = FakePlotService()
    editor = PlotEditor(service=service)
    assert editor.load_plot(PlotSource.roc(_roc_result()), _spec())
    _line(editor, "plotDataExportDestination").setText(str(tmp_path / "roc.csv"))
    overwrite = editor.findChild(QCheckBox, "plotExportOverwrite")
    button = editor.findChild(QPushButton, "plotDataExportButton")
    assert overwrite is not None and button is not None
    overwrite.setChecked(True)

    button.click()

    assert service.data_commands[-1].overwrite is True
    _dispose(editor, qapp)


def test_gui_has_no_direct_scientific_core_or_plotting_imports() -> None:
    tree = ast.parse(Path("src/pharmvalidate/gui/plot_editor.py").read_text(encoding="utf-8"))
    modules = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    forbidden = ("pharmvalidate.domain", "pharmvalidate.validation", "pharmvalidate.plotting")
    assert not any(name.startswith(forbidden) for name in modules)


class _BlockingPreviewService(FakePlotService):
    def __init__(self, started: threading.Event, release: threading.Event) -> None:
        super().__init__()
        self._started = started
        self._release = release
        self._count = 0

    def preview_plot(self, command: PlotPreviewCommand) -> PlotPreviewOutcome:
        self._count += 1
        if self._count == 1:
            self._started.set()
            assert self._release.wait(3)
        return super().preview_plot(command)


class _RaisingSignal:
    def emit(self, *_args: object) -> None:
        raise RuntimeError("wrapped C/C++ object has been deleted")


class _RecordingSignal:
    def __init__(self, calls: list[object]) -> None:
        self._calls = calls

    def emit(self, _revision: int, error: object) -> None:
        self._calls.append(error)


class _DestroyedSuccessBridge:
    def __init__(self) -> None:
        self.failures: list[object] = []
        self.completed = _RaisingSignal()
        self.failed = _RecordingSignal(self.failures)


def _spec() -> PlotSpecification:
    return get_plot_preset("publication_single_column", PlotType.ROC).model_copy(
        update={"export_format": ExportFormat.PNG, "dpi": 150}
    )


def _roc_result():
    return run_roc_analysis(_validation_input())


def _validation_input() -> ValidationInput:
    parents = []
    for index, (active, score) in enumerate(((True, 0.9), (False, 0.1))):
        observation = PharmacophoreObservation(
            parent_molecule_id=f"=parent-{index}",
            experimental_class=DatasetClass.ACTIVE if active else DatasetClass.DECOY,
            score=score,
            hit_status=HitStatus.HIT,
            result_state=ResultState.VALID_SCORE,
            score_direction=ScoreDirection.HIGHER_IS_BETTER,
            source_provenance=PharmacophoreSourceProvenance(
                source_path="results.csv",
                source_sha256=f"{index + 1:064x}",
                source_format=DatasetSourceFormat.CSV,
                header_row=1,
                source_row_number=index + 2,
                adapter_name="plot-editor-test",
                adapter_version="1.0.0",
                adapter_schema_version="1",
                score_direction=ScoreDirection.HIGHER_IS_BETTER,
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


def _select(editor: PlotEditor, name: str, value: str) -> None:
    combo = editor.findChild(QComboBox, name)
    assert combo is not None
    index = combo.findData(value)
    assert index >= 0
    combo.setCurrentIndex(index)


def _line(editor: PlotEditor, name: str) -> QLineEdit:
    widget = editor.findChild(QLineEdit, name)
    assert widget is not None
    return widget


def _double(editor: PlotEditor, name: str) -> QDoubleSpinBox:
    widget = editor.findChild(QDoubleSpinBox, name)
    assert widget is not None
    return widget


def _integer(editor: PlotEditor, name: str) -> QSpinBox:
    widget = editor.findChild(QSpinBox, name)
    assert widget is not None
    return widget


def _label(editor: PlotEditor, name: str) -> QLabel:
    widget = editor.findChild(QLabel, name)
    assert widget is not None
    return widget


def _wait(qapp: QApplication, milliseconds: int) -> None:
    QTest.qWait(milliseconds)
    qapp.processEvents()


def _wait_until(qapp: QApplication, predicate, timeout_ms: int = 2_000) -> None:
    elapsed = 0
    while not predicate() and elapsed < timeout_ms:
        _wait(qapp, 20)
        elapsed += 20
    assert predicate()


def _dispose(editor: PlotEditor, qapp: QApplication) -> None:
    editor.close()
    editor.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
