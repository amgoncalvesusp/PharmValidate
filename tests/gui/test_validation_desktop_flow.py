import os
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton, QTableWidget, QWidget

from pharmvalidate.gui.app import create_main_window


def _wait(app, predicate, timeout=10):
    deadline = monotonic() + timeout
    while not predicate() and monotonic() < deadline:
        app.processEvents()
        sleep(0.01)
    assert predicate()


def test_project_change_discards_cached_scientific_views(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        window.project_manager.create_project(tmp_path / "first", name="First")
        window.workspace.open_tool_page("validation")
        previous = window.workspace.tool_widget("validation")
        window.workspace.open_tool_page("plot_editor")
        window.project_manager.create_project(tmp_path / "second", name="Second")
        window.workspace.open_tool_page("validation")
        assert window.workspace.tool_widget("validation") is not previous
        assert "plot_editor" not in window.workspace._tool_pages
        app.processEvents()
    finally:
        window.close()


def test_run_history_refresh_selects_current_run_and_emits_user_selection(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        manager = window.project_manager
        session = manager.create_project(tmp_path / "history", name="History")
        assert session is not None
        first = session.manifest.model_copy(update={"run_ids": ("one",)})
        manager.save_project(first)
        history = manager.findChild(QTableWidget, "runHistoryTable")
        assert history is not None
        history.selectRow(0)
        second = first.model_copy(
            update={"run_ids": ("one", "two"), "settings": {"selected_run_id": "two"}}
        )
        manager.save_project(second)
        context = manager.active_context()
        assert context is not None and context[1] == "two"
        changes = []
        manager.run_selection_changed.connect(changes.append)
        history.selectRow(0)
        app.processEvents()
        assert changes == ["one"]
    finally:
        window.close()


def test_import_page_exposes_run_and_uses_active_project_after_flush(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        window.project_manager.create_project(tmp_path / "project", name="Flow")
        window.workspace.launch_tool("result_import")
        page = window.findChild(QWidget, "pharmacophoreResultsModule")
        button = window.findChild(QPushButton, "runImportedValidationButton")
        assert button is not None and page is not None
        assert not button.isEnabled()
        getattr(page, "import_completed").emit(SimpleNamespace(result="test evidence"))
        assert button.isEnabled()
        calls = []
        window.validation_flow.executor = lambda root, result, **kwargs: calls.append(
            (root, result)
        )
        button.click()
        app.processEvents()
        assert calls == [(tmp_path / "project", "test evidence")]
    finally:
        window.close()


def test_desktop_import_validate_export_and_restore(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    source = tmp_path / "results.csv"
    source.write_text(
        "Molecule_ID,Microspecies_ID,Stereoisomer_ID,Conformer_ID,Class,Fit,Result_State\n"
        "A1,A1-m,A1-s,A1-c,active,4,valid_score\nA2,A2-m,A2-s,A2-c,active,2,valid_score\n"
        "D1,D1-m,D1-s,D1-c,decoy,3,valid_score\nD2,D2-m,D2-s,D2-c,decoy,1,valid_score\n",
        encoding="utf-8",
    )
    root = tmp_path / "project"
    try:
        from pharmvalidate.application.validation_run import (
            ValidationRunPolicy,
            execute_validation_run,
        )
        from pharmvalidate.validation.collapse import AggregationPolicy

        window.validation_flow.executor = lambda root, data: execute_validation_run(
            root,
            data,
            aggregation_policy=AggregationPolicy(),
            scoring_policy=ValidationRunPolicy(bootstrap_replicates=20),
        )
        window.project_manager.create_project(root, name="Desktop evidence")
        window.workspace.launch_tool("result_import")
        page = window.workspace.tool_widget("result_import")
        assert page.import_crossminer(source, "Fit")
        button = window.findChild(QPushButton, "runImportedValidationButton")
        assert button is not None
        button.click()
        deadline = monotonic() + 25
        while window.validation_flow._busy and monotonic() < deadline:
            app.processEvents()
            sleep(0.01)
        assert not window.validation_flow._busy
        session = window.project_manager.session
        assert session is not None and session.manifest.run_ids
        output = tmp_path / "report.html"
        assert window.report_exporter.export_report("html", output) == output
        assert "0.75" in output.read_text(encoding="utf-8")
        first_run = session.manifest.run_ids[-1]
        source.write_text(
            source.read_text(encoding="utf-8")
            .replace("active,2", "active,3")
            .replace("decoy,3", "decoy,2"),
            encoding="utf-8",
        )
        assert page.import_crossminer(source, "Fit")
        button.click()
        _wait(app, lambda: not window.validation_flow._busy, timeout=25)
        second_session = window.project_manager.session
        assert second_session is not None
        second_run = second_session.manifest.run_ids[-1]
        assert first_run != second_run
        for run_id, expected_auc in ((first_run, 0.75), (second_run, 1.0)):
            window.validation_flow.select_run(run_id)
            _wait(app, lambda: not window.validation_flow._restoring, timeout=25)
            binding = window.validation_flow.report_evidence(window.project_manager.session, run_id)
            assert binding.run_id == run_id
            assert binding.report.payload.roc_auc_ci.point_estimate == expected_auc
            context = window.project_manager.active_context()
            assert context is not None and context[1] == run_id
            exported = tmp_path / f"selected-{run_id}.html"
            assert window.report_exporter.export_report("html", exported) == exported
    finally:
        window.close()
    reopened = create_main_window()
    try:
        session = reopened.project_manager.open_project(root)
        reopened.validation_flow.restore(session)
        _wait(app, lambda: not reopened.validation_flow._restoring)
        workbook = tmp_path / "reopened.xlsx"
        assert reopened.report_exporter.export_report("workbook", workbook) == workbook
        assert workbook.is_file()
    finally:
        reopened.close()


def _history_project(window, root):
    session = window.project_manager.create_project(root, name="History")
    assert session is not None
    manifest = session.manifest.model_copy(
        update={
            "run_ids": ("one", "two"),
            "settings": {"selected_run_id": "one", "validation_runs": {"one": {}, "two": {}}},
        }
    )
    return window.project_manager.save_project(manifest)


def test_restore_is_nonblocking_and_latest_run_wins_out_of_order(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    release = Event()
    started = Event()
    try:
        session = _history_project(window, tmp_path / "history")
        presented = []

        def restore(root, run_id):
            if run_id == "one" and not started.is_set():
                started.set()
                release.wait(5)
            return SimpleNamespace(session=session, run_id=run_id)

        window.validation_flow.restorer = restore
        monkeypatch.setattr(
            window.validation_flow, "present", lambda result: presented.append(result.run_id)
        )
        before = monotonic()
        window.validation_flow.restore(session)
        assert monotonic() - before < 0.5
        _wait(app, started.is_set)
        export_start = monotonic()
        assert window.report_exporter.export_report("workbook", tmp_path / "pending.xlsx") is None
        assert monotonic() - export_start < 0.5
        assert not (tmp_path / "pending.xlsx").exists()
        window.validation_flow.select_run("two")
        _wait(app, lambda: presented == ["two"])
        assert not window.validation_flow._restoring
        window.validation_flow.select_run("one")
        _wait(app, lambda: presented == ["two", "one"])
        release.set()
        _wait(app, lambda: not window.validation_flow._restore_futures)
        assert presented == ["two", "one"]
    finally:
        release.set()
        window.close()


def test_restore_result_from_prior_copy_cannot_rebind_reports_after_root_switch(
    tmp_path, monkeypatch
):
    from pharmvalidate.projects import ProjectStore

    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    started, release = Event(), Event()
    try:
        original = _history_project(window, tmp_path / "original")
        assert original is not None
        ProjectStore.create(tmp_path / "copy", original.manifest)
        presented = []
        monkeypatch.setattr(window.validation_flow, "present", presented.append)

        def restore(root, run_id):
            started.set()
            release.wait(5)
            return SimpleNamespace(session=original, run_id=run_id)

        window.validation_flow.restorer = restore
        window.validation_flow.restore(original)
        _wait(app, started.is_set)
        window.project_manager.open_project(tmp_path / "copy")
        release.set()
        _wait(app, lambda: not window.validation_flow._restore_futures)
        assert presented == []
        assert window.validation_flow._ready_binding is None
        current = window.project_manager.session
        assert current is not None and current.root == (tmp_path / "copy").resolve()
    finally:
        release.set()
        window.close()


def test_replacing_import_while_execute_runs_rejects_its_old_presentation(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    started, release = Event(), Event()
    try:
        session = _history_project(window, tmp_path / "project")
        window.validation_flow._import_complete(SimpleNamespace(result="first import"))
        presented = []
        monkeypatch.setattr(window.validation_flow, "present", presented.append)

        def execute(root, imported):
            started.set()
            release.wait(5)
            return SimpleNamespace(session=session, run_id="one")

        window.validation_flow.executor = execute
        window.validation_flow.run()
        _wait(app, started.is_set)
        window.validation_flow._import_complete(SimpleNamespace(result="replacement import"))
        release.set()
        _wait(app, lambda: not window.validation_flow._busy)
        assert presented == []
        assert window.validation_flow._imported == "replacement import"
    finally:
        release.set()
        window.close()


def test_import_cannot_cross_to_portable_copy_with_same_project_uuid(tmp_path):
    from pharmvalidate.projects import ProjectStore

    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    try:
        first = window.project_manager.create_project(tmp_path / "first", name="Original")
        assert first is not None
        ProjectStore.create(tmp_path / "copy", first.manifest)
        window.validation_flow._import_complete(SimpleNamespace(result="original input"))
        calls = []
        window.validation_flow.executor = lambda root, data: calls.append((root, data))
        window.project_manager.open_project(tmp_path / "copy")
        window.validation_flow.run()
        app.processEvents()
        assert calls == []
    finally:
        window.close()


def test_old_execute_completion_cannot_reopen_original_after_switching_portable_copy(
    tmp_path, monkeypatch
):
    from pharmvalidate.projects import ProjectStore

    app = QApplication.instance() or QApplication([])
    window = create_main_window()
    release, started = Event(), Event()
    try:
        original = _history_project(window, tmp_path / "original")
        assert original is not None
        ProjectStore.create(tmp_path / "copy", original.manifest)
        window.validation_flow._import_complete(SimpleNamespace(result="original input"))
        presented = []
        monkeypatch.setattr(window.validation_flow, "present", presented.append)

        def execute(root, imported):
            started.set()
            release.wait(5)
            return SimpleNamespace(session=original, run_id="one")

        window.validation_flow.executor = execute
        window.validation_flow.run()
        _wait(app, started.is_set)
        window.project_manager.open_project(tmp_path / "copy")
        release.set()
        _wait(app, lambda: not window.validation_flow._busy)
        current = window.project_manager.session
        assert current is not None and current.root == (tmp_path / "copy").resolve()
        assert presented == []
    finally:
        release.set()
        window.close()
