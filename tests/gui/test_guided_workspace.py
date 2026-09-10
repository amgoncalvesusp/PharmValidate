import os
from pathlib import Path
from types import SimpleNamespace
from typing import cast

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDockWidget, QPushButton, QTabBar, QTextBrowser

from pharmvalidate.gui.app import create_main_window
from pharmvalidate.gui.main_window import LifecycleDialogProvider


def test_about_tab_describes_real_capabilities_and_author():
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        tabs = window.findChild(QTabBar, "workspaceNavigationTabs")
        assert tabs is not None
        tabs.setCurrentIndex(3)
        app.processEvents()
        text = window.findChild(QTextBrowser, "aboutCapabilitiesText")
        assert text is not None and text.isVisibleTo(window)
        for expected in ("Adriano Marques Gonçalves - UNIARA", "ROC", "conformadores", "scaffolds"):
            assert expected in text.toPlainText()
        assert "certificação clínica" in text.toPlainText()
    finally:
        window.close()


def test_guided_navigation_preserves_pages_and_waits_for_actual_input(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        dock = window.findChild(QDockWidget, "projectManagerDock")
        assert dock is not None and dock.isHidden()
        guide = window.workspace.guide
        assert not guide.next_button.isEnabled()
        window._dialog_provider = cast(
            LifecycleDialogProvider, SimpleNamespace(create_project=lambda: None)
        )
        window.workspace.begin_guided()
        assert window.project_manager.session is None
        assert not guide.next_button.isEnabled()
        window.project_manager.create_project(tmp_path / "project", name="Guided")
        window.workspace.begin_guided()
        first = window.workspace.tool_widget("result_import")
        window.workspace.show_tool_launcher()
        window.workspace.begin_guided()
        assert window.workspace.tool_widget("result_import") is first
        assert not guide.next_button.isEnabled()
        assert window.findChild(QPushButton, "guidedConfigureButton") is not None
        app.processEvents()
    finally:
        window.close()


def test_demo_is_explicit_synthetic_input_in_new_project(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        window._dialog_provider = cast(
            LifecycleDialogProvider,
            SimpleNamespace(create_project=lambda: (tmp_path / "demo", "Example", None)),
        )
        window._start_demo()
        app.processEvents()
        page = window.workspace.tool_widget("result_import")
        assert page.import_outcome is not None
        assert window.workspace.guide.next_button.isEnabled()
        assert "sintético" in window.workspace.guide.status.text()
        session = window.project_manager.session
        assert session is not None and session.manifest.run_ids == ()
    finally:
        window.close()


def test_application_icon_is_packaged_and_not_null():
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        assert not window.windowIcon().isNull()
        assert not window.windowIcon().pixmap(32, 32).isNull()
        app.processEvents()
    finally:
        window.close()


def test_guided_demo_to_edited_roc_package(tmp_path: Path):
    import json
    from time import monotonic, sleep
    from zipfile import ZipFile

    from PySide6.QtWidgets import QDoubleSpinBox

    from pharmvalidate.application.validation_run import ValidationRunPolicy

    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    destination = tmp_path / "analysis.zip"
    try:
        window._dialog_provider = cast(
            LifecycleDialogProvider,
            SimpleNamespace(
                create_project=lambda: (tmp_path / "project", "Guided evidence", None),
                report_destination=lambda kind: destination,
            ),
        )
        window.validation_flow.scoring_policy = ValidationRunPolicy(bootstrap_replicates=20)
        window._start_demo()
        window.workspace.guide.next_button.click()
        deadline = monotonic() + 30
        while window.validation_flow._busy and monotonic() < deadline:
            app.processEvents()
            sleep(0.01)
        assert not window.validation_flow._busy
        assert window.validation_flow._ready_binding is not None
        window.workspace.tabs.setCurrentIndex(3)
        window.workspace.begin_guided()
        assert window.workspace.tool_widget("validation").isVisibleTo(window.workspace)
        editor = window.workspace.tool_widget("plot_editor")
        control = editor.findChild(QDoubleSpinBox, "plotTitleFontSize")
        assert control is not None
        control.setValue(19)
        button = window.findChild(QPushButton, "exportValidationPackageButton")
        assert button is not None
        button.click()
        assert destination.is_file()
        with ZipFile(destination) as archive:
            document = json.loads(archive.read("roc.plot.json"))
            assert document["specification"]["title_font_size"] == 19
            assert b"<text" in archive.read("roc.svg")
            manifest = json.loads(archive.read("manifest.json"))
            context = window.project_manager.active_context()
            assert context is not None and manifest["run_id"] == context[1]
        window.project_manager.create_project(tmp_path / "other", name="Other")
        assert window.export_validation_package(tmp_path / "stale.zip") is None
        assert not (tmp_path / "stale.zip").exists()
    finally:
        window.close()


def test_saved_results_without_roc_remain_exportable():
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        window.workspace.guide.update_state(
            project=True, can_validate=False, ready=True, has_roc=False
        )
        assert not window.workspace.guide.buttons["guidedPlotButton"].isEnabled()
        assert window.workspace.guide.buttons["guidedExportButton"].isEnabled()
        app.processEvents()
    finally:
        window.close()
