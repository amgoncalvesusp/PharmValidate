from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTableView

from pharmvalidate.datasets import DatasetTemplateKind, generate_dataset_template, preview_dataset
from pharmvalidate.domain import ColumnMapping, DatasetClass
from pharmvalidate.gui.app import ensure_application
from pharmvalidate.gui.help_panels import MODULE_HELP, HelpPanel
from pharmvalidate.gui.spreadsheet_mapper import SpreadsheetMapper


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    return ensure_application([])


@pytest.fixture
def spreadsheet(tmp_path: Path) -> Path:
    source = tmp_path / "screening.csv"
    source.write_text(
        "Compound,Known active,Fit value\nCMP-1,yes,8.2\nCMP-2,no,1.4\n",
        encoding="utf-8",
    )
    return source


@pytest.fixture
def mapper(qapp: QApplication) -> Iterator[SpreadsheetMapper]:
    widget = SpreadsheetMapper()
    widget.show()
    qapp.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def _label(widget: SpreadsheetMapper, object_name: str) -> QLabel:
    label = widget.findChild(QLabel, object_name)
    assert label is not None
    return label


def test_maps_fixture_to_canonical_immutable_mapping_without_modifying_source(
    qapp: QApplication,
    spreadsheet: Path,
) -> None:
    received: list[ColumnMapping] = []
    widget = SpreadsheetMapper(mapping_receiver=received.append)
    before_bytes = spreadsheet.read_bytes()
    before_hash = hashlib.sha256(before_bytes).hexdigest()
    before_mtime = spreadsheet.stat().st_mtime_ns

    assert widget.load_source(spreadsheet)
    assert widget.set_mapping("molecule_id", "Compound")
    assert widget.set_mapping("experimental_class", "Known active")
    assert widget.set_mapping("score", "Fit value")
    widget.set_class_aliases({"yes": DatasetClass.ACTIVE, "no": DatasetClass.DECOY})
    widget.set_class_mapping_confirmed(True)

    assert widget.confirm_mapping()
    assert received == [
        ColumnMapping(
            molecule_id="Compound",
            experimental_class="Known active",
            score="Fit value",
            class_aliases={"yes": DatasetClass.ACTIVE, "no": DatasetClass.DECOY},
            class_mapping_confirmed=True,
        )
    ]
    assert spreadsheet.read_bytes() == before_bytes
    assert hashlib.sha256(spreadsheet.read_bytes()).hexdigest() == before_hash
    assert spreadsheet.stat().st_mtime_ns == before_mtime
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def test_preview_shows_all_required_audit_summaries_and_is_read_only(
    mapper: SpreadsheetMapper,
    spreadsheet: Path,
) -> None:
    assert mapper.load_source(spreadsheet)

    assert _label(mapper, "spreadsheetRowCount").text() == "Rows: 2"
    assert "Compound: string" in _label(mapper, "spreadsheetInferredTypes").text()
    assert "Known active: 0" in _label(mapper, "spreadsheetMissingValues").text()
    assert "None" in _label(mapper, "spreadsheetDuplicateCandidates").text()
    assert "yes" in _label(mapper, "spreadsheetClasses").text()
    assert _label(mapper, "spreadsheetImportWarnings").text()

    table = mapper.findChild(QTableView, "spreadsheetPreviewTable")
    assert table is not None and table.model() is not None
    model = table.model()
    index = model.index(0, 0)
    assert model.rowCount() == 2
    assert model.columnCount() == 3
    assert model.data(index, Qt.ItemDataRole.DisplayRole) == "CMP-1"
    assert not model.setData(index, "changed")
    assert not bool(model.flags(index) & Qt.ItemFlag.ItemIsEditable)


def test_missing_class_has_actionable_role_and_template_guidance(
    mapper: SpreadsheetMapper,
    tmp_path: Path,
) -> None:
    source = tmp_path / "classless.csv"
    source.write_text("Compound,Fit value\nCMP-1,8.2\n", encoding="utf-8")

    assert mapper.load_source(source)
    assert mapper.set_mapping("molecule_id", "Compound")
    assert mapper.set_mapping("score", "Fit value")
    assert not mapper.confirm_mapping()

    message = _label(mapper, "spreadsheetValidationMessage")
    assert "Class" in message.text()
    assert "active or decoy" in message.text()
    assert "template" in message.text().lower()
    button = mapper.findChild(QPushButton, "spreadsheetDownloadTemplateButton")
    assert button is not None and button.isEnabled()


def test_rejects_missing_reused_and_unconfirmed_class_mapping(
    mapper: SpreadsheetMapper,
    spreadsheet: Path,
) -> None:
    failures: list[str] = []
    mapper.validation_failed.connect(failures.append)
    assert mapper.load_source(spreadsheet)

    assert not mapper.set_mapping("score", "Absent column")
    assert mapper.set_mapping("molecule_id", "Compound")
    assert not mapper.set_mapping("score", "Compound")
    assert mapper.set_mapping("experimental_class", "Known active")
    assert mapper.set_mapping("score", "Fit value")
    assert not mapper.confirm_mapping()

    assert any("not found" in message for message in failures)
    assert any("multiple roles" in message for message in failures)
    assert "confirm" in failures[-1].lower()


def test_changed_source_invalidates_preview_before_callback(
    qapp: QApplication,
    spreadsheet: Path,
) -> None:
    received: list[ColumnMapping] = []
    widget = SpreadsheetMapper(mapping_receiver=received.append)
    assert widget.load_source(spreadsheet)
    widget.set_class_mapping_confirmed(True)
    spreadsheet.write_text(
        "Compound,Known active,Fit value\nCMP-9,yes,9.9\n",
        encoding="utf-8",
    )

    assert not widget.confirm_mapping()
    assert received == []
    assert widget.preview is None
    assert "changed" in _label(widget, "spreadsheetValidationMessage").text().lower()
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def test_preview_boundary_receives_existing_safety_limits(
    qapp: QApplication,
    spreadsheet: Path,
) -> None:
    calls: list[tuple[Path, dict[str, object]]] = []

    def recording_preview(path: Path, **options: object):
        calls.append((path, options))
        return preview_dataset(path, **options)  # pyright: ignore[reportArgumentType]

    widget = SpreadsheetMapper(preview_loader=recording_preview)
    assert widget.load_source(spreadsheet)

    assert calls == [
        (
            spreadsheet,
            {
                "sheet_name": None,
                "header_row": 1,
                "sample_size": 5,
                "max_rows": 100_000,
                "max_file_size_bytes": 25_000_000,
                "max_source_rows_scanned": 250_000,
            },
        )
    ]
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def test_real_template_download_is_exclusive_and_does_not_overwrite(
    mapper: SpreadsheetMapper,
    tmp_path: Path,
) -> None:
    destination = tmp_path / "roc_template.xlsx"

    assert mapper.download_template(destination) == destination
    generated = destination.read_bytes()
    assert generated.startswith(b"PK")

    with pytest.raises(FileExistsError, match="already exists"):
        mapper.download_template(destination)
    assert destination.read_bytes() == generated


@pytest.mark.parametrize(
    "button_name",
    ("spreadsheetDownloadTemplateButton", "moduleHelpDownloadTemplateButton"),
)
def test_download_buttons_use_injected_destination_and_real_generator(
    qapp: QApplication,
    tmp_path: Path,
    button_name: str,
) -> None:
    destination = tmp_path / "downloaded_template.xlsx"
    calls: list[tuple[object, Path]] = []

    def recording_generator(kind: object, output_path: Path) -> Path:
        calls.append((kind, output_path))
        return generate_dataset_template(
            kind,  # pyright: ignore[reportArgumentType]
            output_path,
        )

    widget = SpreadsheetMapper(
        template_generator=recording_generator,
        template_destination_provider=lambda: destination,
    )
    downloads: list[Path] = []
    widget.template_downloaded.connect(downloads.append)
    button = widget.findChild(QPushButton, button_name)
    assert button is not None

    button.click()

    assert calls and calls[0][0] == DatasetTemplateKind.ROC_INPUT
    assert calls[0][1].parent == tmp_path
    assert downloads == [destination]
    assert destination.read_bytes().startswith(b"PK")
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def test_load_source_rejects_ancestor_symlink_before_preview_call(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nested = tmp_path / "unsafe-parent" / "inner"
    nested.mkdir(parents=True)
    source = nested / "screening.csv"
    source.write_text("Compound,Known active,Fit value\nCMP-1,yes,8.2\n", encoding="utf-8")
    calls: list[Path] = []
    original = Path.is_symlink

    def report_ancestor_as_symlink(path: Path) -> bool:
        return path == (tmp_path / "unsafe-parent") or original(path)

    def recording_preview(path: Path, **options: object):
        del options
        calls.append(path)
        return preview_dataset(path)

    monkeypatch.setattr(Path, "is_symlink", report_ancestor_as_symlink)
    widget = SpreadsheetMapper(preview_loader=recording_preview)

    assert not widget.load_source(source)
    assert calls == []
    assert "symlink or reparse point" in _label(widget, "spreadsheetValidationMessage").text()
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def test_download_template_rejects_ancestor_symlink_before_generator_call(
    qapp: QApplication,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nested = tmp_path / "unsafe-parent" / "inner"
    nested.mkdir(parents=True)
    destination = nested / "downloaded_template.xlsx"
    original = Path.is_symlink
    calls: list[tuple[object, Path]] = []

    def report_ancestor_as_symlink(path: Path) -> bool:
        return path == (tmp_path / "unsafe-parent") or original(path)

    def recording_generator(kind: object, output_path: Path) -> Path:
        calls.append((kind, output_path))
        return generate_dataset_template(
            kind,  # pyright: ignore[reportArgumentType]
            output_path,
        )

    monkeypatch.setattr(Path, "is_symlink", report_ancestor_as_symlink)
    widget = SpreadsheetMapper(template_generator=recording_generator)

    with pytest.raises(ValueError, match="symlink or reparse point"):
        widget.download_template(destination)

    assert calls == []
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def test_all_modules_expose_complete_help_schema(qapp: QApplication) -> None:
    assert MODULE_HELP
    for module_id, content in MODULE_HELP.items():
        assert content.module_id == module_id
        assert content.what_it_does
        assert content.required_input
        assert content.optional_input
        assert content.example
        assert hasattr(content, "download_template")
        assert content.expected_output
        assert content.common_problems

    content = MODULE_HELP["datasets.import"]
    panel = HelpPanel(content)
    requests: list[DatasetTemplateKind] = []
    panel.template_download_requested.connect(requests.append)
    button = panel.findChild(QPushButton, "moduleHelpDownloadTemplateButton")
    assert button is not None
    button.click()
    assert requests == [DatasetTemplateKind.ROC_INPUT]
    panel.close()
    panel.deleteLater()
    qapp.processEvents()


def test_import_errors_are_sanitized_and_never_call_application(
    qapp: QApplication,
    spreadsheet: Path,
) -> None:
    received: list[ColumnMapping] = []

    def failing_preview(path: Path, **options: object):
        del path, options
        raise RuntimeError("secret backend traceback\nC:/private/research.csv")

    widget = SpreadsheetMapper(
        preview_loader=failing_preview,
        mapping_receiver=received.append,
    )

    assert not widget.load_source(spreadsheet)
    message = _label(widget, "spreadsheetValidationMessage").text()
    assert message == "The selected spreadsheet could not be previewed."
    assert received == []
    widget.close()
    widget.deleteLater()
    qapp.processEvents()
