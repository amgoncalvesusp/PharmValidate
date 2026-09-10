import os
from threading import Event

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDoubleSpinBox

from pharmvalidate.gui.app import create_main_window
from tests.gui.test_validation_desktop_flow import _wait
from tests.integration.test_threshold_revisions import _run


def test_desktop_threshold_is_saved_before_display_and_export_binding(tmp_path):
    app = QApplication.instance() or QApplication([])
    original = _run(tmp_path)
    window = create_main_window()
    try:
        window.project_manager.open_project(original.session.root)
        window.validation_flow.present(original)
        page = window.workspace.tool_widget("validation")
        assert page.update_threshold("user_defined", 3.5)
        _wait(app, lambda: not window.validation_flow._busy)
        current = window.project_manager.active_context()
        assert current is not None
        assert current[1] != original.run_id
        binding = window.validation_flow.report_evidence(window.project_manager.session, current[1])
        assert binding.workbook.payload.thresholds[0].threshold == 3.5
        revised_page = window.workspace.tool_widget("validation")
        assert revised_page.threshold_result == binding.workbook.payload.thresholds[0]
        spin = revised_page.findChild(QDoubleSpinBox)
        assert spin is not None
        assert spin.value() == 3.5
    finally:
        window.close()


def test_failed_threshold_save_keeps_display_and_export_at_previous_revision(tmp_path):
    app = QApplication.instance() or QApplication([])
    original = _run(tmp_path)
    window = create_main_window()
    try:
        window.project_manager.open_project(original.session.root)
        window.validation_flow.present(original)

        def fail(*args):
            raise ValueError("Disk unavailable")

        window.validation_flow.threshold_reviser = fail
        page = window.workspace.tool_widget("validation")
        assert page.update_threshold("user_defined", 3.5)
        _wait(app, lambda: not window.validation_flow._busy)
        assert page.threshold_result is None
        current = window.project_manager.active_context()
        assert current is not None and current[1] == original.run_id
        assert (
            window.validation_flow.report_evidence(window.project_manager.session, original.run_id)
            == original.report_binding
        )
    finally:
        window.close()


def test_threshold_completion_cannot_replace_another_project(tmp_path):
    app = QApplication.instance() or QApplication([])
    original = _run(tmp_path)
    window = create_main_window()
    started, finish = Event(), Event()
    try:
        window.project_manager.open_project(original.session.root)
        window.validation_flow.present(original)

        def delayed(*args):
            started.set()
            assert finish.wait(5)
            return original

        window.validation_flow.threshold_reviser = delayed
        assert window.workspace.tool_widget("validation").update_threshold("user_defined", 3.5)
        _wait(app, started.is_set)
        other = window.project_manager.create_project(tmp_path / "other", name="Other")
        finish.set()
        _wait(app, lambda: not window.validation_flow._busy)
        assert window.project_manager.session == other
        assert window.project_manager.active_context() is None
    finally:
        finish.set()
        window.close()
