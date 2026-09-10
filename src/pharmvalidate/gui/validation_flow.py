"""Desktop orchestration of imported validation evidence and persisted runs."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
)


@dataclass(frozen=True, slots=True)
class _Request:
    generation: int
    project: tuple[Path, str]
    selected_run: str | None
    source_generation: int
    operation: str


class ValidationFlow(QObject):
    finished = Signal(object, object)
    readiness_changed = Signal(bool)

    def __init__(self, window: Any) -> None:
        super().__init__(window)
        self.window = window
        self.executor: Callable[[Path, Any], Any] = _execute
        self.restorer: Callable[[Path, str], Any] = _restore
        self.threshold_reviser: Callable[..., Any] = _revise_threshold
        self.scoring_policy: Any = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="validation")
        self._restore_pool = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="restore-validation"
        )
        self._imported = None
        self._source_project = None
        self._page: Any = None
        self._button: QPushButton | None = None
        self._closed = False
        self._busy = False
        self._restoring = False
        self._generation = 0
        self._source_generation = 0
        self._execution: _Request | None = None
        self._restoration: _Request | None = None
        self._restore_futures: dict[int, Future[Any]] = {}
        self._ready_binding = None
        self._ready_context = None
        self._context = None
        self.finished.connect(self._complete)

    def attach(self, page: Any) -> None:
        if self._page is page:
            return
        self._page = page
        page.crossminer_source_requested.connect(self._crossminer)
        page.generic_source_requested.connect(self._generic)
        page.import_completed.connect(self._import_complete)
        button = QPushButton("Validate imported results (one sample per parent)", page)
        button.setObjectName("runImportedValidationButton")
        button.setEnabled(False)
        button.clicked.connect(self.run)
        page.layout().addWidget(button)
        self._button = button

    def _import_complete(self, outcome: Any) -> None:
        self._invalidate()
        self._source_generation += 1
        self._imported = outcome.result
        session = self.window.project_manager.session
        self._source_project = None if session is None else _identity(session)
        self._sync_button()

    def run(self) -> None:
        manager = self.window.project_manager
        if self._busy or self._closed or not manager.flush_autosave():
            return
        session = manager.session
        if session is None or self._imported is None:
            self.window.set_status("Create or open a project, then import result evidence.")
            return
        if _identity(session) != self._source_project:
            self.window.set_status("Import results again for the current project.")
            return
        self._invalidate()
        request = self._request("execute", session)
        self._execution = request
        self._busy = True
        self.clear_views()
        self._sync_button()
        self.window.set_status("Calculating and saving validation results…")
        options = {"scoring_policy": self.scoring_policy} if self.executor is _execute else {}
        future = self._pool.submit(self.executor, session.root, self._imported, **options)
        future.add_done_callback(lambda result: self._finished(request, result))

    def revise_threshold(self, threshold: Any) -> None:
        manager = self.window.project_manager
        if self._busy or self._restoring or self._closed or not manager.flush_autosave():
            raise RuntimeError("Wait for the current operation before changing the threshold.")
        session = manager.session
        context = manager.active_context()
        if session is None or context is None:
            raise RuntimeError("No saved validation run is selected.")
        self.report_evidence(session, context[1])
        self._invalidate()
        request = self._request("threshold", session)
        self._execution = request
        self._busy = True
        self.readiness_changed.emit(False)
        self._sync_button()
        self.window.set_status("Saving classification threshold as a new analysis revision…")
        future = self._pool.submit(self.threshold_reviser, session, context[1], threshold)
        future.add_done_callback(lambda result: self._finished(request, result))

    def _finished(self, identity: object, future: Future[Any]) -> None:
        try:
            result = future.result()
        except Exception as error:
            result = error
        try:
            self.finished.emit(identity, result)
        except RuntimeError:
            return

    def _complete(self, request: _Request, result: Any) -> None:
        self._restore_futures = {
            key: future
            for key, future in self._restore_futures.items()
            if key != request.generation
        }
        if self._closed:
            return
        if request.operation in ("execute", "threshold"):
            if request != self._execution:
                return
            self._execution = None
            self._busy = False
        else:
            if request != self._restoration:
                return
            self._restoration = None
            self._restoring = False
        self._sync_button()
        if not self._matches(request):
            return
        if isinstance(result, Exception):
            self.window.set_status(f"Validation could not be completed: {result}")
            self.readiness_changed.emit(self._ready_binding is not None)
            return
        if result is None:
            return
        if _identity(result.session) != request.project:
            return
        if request.operation == "restore":
            if result.run_id == request.selected_run:
                self.present(result)
        elif self.window.project_manager.open_project(result.session.root) is not None:
            self.present(result)

    def restore(self, session: Any) -> None:
        current = self.window.project_manager.session
        if session is None or current is None or _identity(session) != _identity(current):
            return
        active = self.window.project_manager.active_context()
        if active is not None:
            self.select_run(active[1])

    def present(self, result: Any) -> None:
        current = self.window.project_manager.session
        if current is None or _identity(result.session) != _identity(current):
            return
        workspace = self.window.workspace
        self.window.project_manager.select_run(result.run_id)
        self.clear_views()
        self._context = self._current_context(result.session)
        self._ready_context = (_identity(result.session), result.run_id)
        self._ready_binding = result.report_binding
        workspace.open_tool_page("validation")
        validation = workspace.tool_widget("validation")
        validation.set_export_context(
            project_id=str(result.session.manifest.metadata.project_id), run_id=result.run_id
        )
        validation.set_threshold_publisher(self.revise_threshold)
        validation.show_validation(result.workspace_command)
        self.window.report_exporter.bind_evidence(result.report_binding)
        if result.plot_source is not None:
            workspace.open_tool_page("plot_editor")
            workspace.tool_widget("plot_editor").load_plot(
                result.plot_source, result.plot_specification
            )
            workspace.open_tool_page("validation")
        self.window.set_status(f"Validation run {result.run_id} saved. Reports are ready.")
        self.readiness_changed.emit(True)

    def clear_views(self) -> None:
        self._ready_binding = None
        self._ready_context = None
        self.readiness_changed.emit(False)
        self.window.report_exporter.clear_evidence()
        for tool_id in ("validation", "plot_editor"):
            self.window.workspace.discard_tool_page(tool_id)

    def project_changed(self, session: Any) -> None:
        context = self._current_context(session)
        if context != self._context:
            self._invalidate()
            self.clear_views()
        self._context = context
        self._sync_button()

    def _current_context(self, session: Any) -> Any:
        active = self.window.project_manager.active_context()
        return _identity(session), None if active is None else active[1]

    def select_run(self, run_id: str) -> None:
        if self._closed:
            return
        self._invalidate()
        self.clear_views()
        self._sync_button()
        session = self.window.project_manager.session
        if session is None or run_id not in session.manifest.settings.get("validation_runs", {}):
            return
        self.window.project_manager.select_run(run_id)
        self._context = self._current_context(session)
        request = self._request("restore", session)
        self._restoration = request
        self._restoring = True
        self._sync_button()
        self.window.set_status(f"Restoring saved validation run {run_id}…")
        future = self._restore_pool.submit(self.restorer, session.root, run_id)
        self._restore_futures = {**self._restore_futures, request.generation: future}
        future.add_done_callback(lambda result: self._finished(request, result))

    def _request(self, operation: str, session: Any) -> _Request:
        project, selected = self._current_context(session)
        return _Request(self._generation, project, selected, self._source_generation, operation)

    def _matches(self, request: _Request) -> bool:
        current = self.window.project_manager.session
        return (
            current is not None
            and request.generation == self._generation
            and request.source_generation == self._source_generation
            and (request.project, request.selected_run) == self._current_context(current)
        )

    def _invalidate(self) -> None:
        self._generation += 1
        self._restoration = None
        self._restoring = False
        for future in self._restore_futures.values():
            future.cancel()

    def _sync_button(self) -> None:
        if self._button is not None:
            current = self.window.project_manager.session
            self._button.setEnabled(
                not self._closed
                and not self._busy
                and not self._restoring
                and self._imported is not None
                and current is not None
                and _identity(current) == self._source_project
            )
        self.readiness_changed.emit(
            self._ready_binding is not None and not self._busy and not self._restoring
        )

    def report_evidence(self, session: Any, run_id: str) -> Any:
        if run_id not in session.manifest.settings.get("validation_runs", {}):
            return None
        if (
            self._closed
            or self._busy
            or self._restoring
            or self._ready_context != (_identity(session), run_id)
            or self._ready_binding is None
        ):
            raise RuntimeError(
                "Saved validation evidence is not ready. Select the run and wait for restoration."
            )
        return self._ready_binding

    def shutdown(self) -> None:
        self._closed = True
        self._invalidate()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._restore_pool.shutdown(wait=False, cancel_futures=True)

    def _source_path(self, *, molecular: bool = False) -> Path | None:
        filename, _ = QFileDialog.getOpenFileName(
            self.window,
            "Import pharmacophore results",
            filter=(
                "Results / structures (*.csv *.xlsx *.sdf *.mol2)"
                if molecular
                else "CrossMiner results (*.csv *.xlsx *.xls)"
            ),
        )
        return Path(filename) if filename else None

    def _crossminer(self) -> None:
        source = self._source_path()
        if source is None:
            return
        score, accepted = QInputDialog.getItem(
            self.window, "CrossMiner score", "Score column", ("Fit", "RMSD"), editable=False
        )
        if accepted:
            self._page.import_crossminer(source, score)

    def _generic(self) -> None:
        source = self._source_path(molecular=True)
        if source is None:
            return
        module = import_module("pharmvalidate.gui.spreadsheet_mapper")
        dialog = QDialog(self.window)
        dialog.setWindowTitle("Map result columns and confirm experimental classes")
        layout = QVBoxLayout(dialog)
        mapper = module.SpreadsheetMapper(
            parent=dialog, required_roles=("molecule_id", "experimental_class", "score")
        )
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setWidget(mapper)
        layout.addWidget(scroll)
        mapper.validation_failed.connect(self.window.set_status)
        lower = QCheckBox("Lower scores indicate better matches", dialog)
        layout.addWidget(lower)
        mapper.mapping_confirmed.connect(
            lambda mapping: self._mapped(
                source, mapping, lower.isChecked(), dialog, dataset=mapper.preview
            )
        )
        if mapper.load_source(source):
            dialog.resize(850, 650)
            dialog.exec()

    def _mapped(
        self, source: Path, mapping: Any, lower: bool, dialog: QDialog, *, dataset: Any = None
    ) -> None:
        direction = "lower_is_better" if lower else "higher_is_better"
        if self._page.import_generic(source, mapping, direction, dataset=dataset):
            dialog.accept()


def _execute(root: Path, imported: Any, *, scoring_policy: Any = None) -> Any:
    module = import_module("pharmvalidate.application.validation_run")
    collapse = import_module("pharmvalidate.validation.collapse")
    return module.execute_validation_run(
        root,
        imported,
        aggregation_policy=collapse.AggregationPolicy(),
        scoring_policy=scoring_policy,
    )


def _identity(session: Any) -> tuple[Path, str]:
    return Path(session.root).resolve(), str(session.manifest.metadata.project_id)


def _restore(root: Path, run_id: str) -> Any:
    module = import_module("pharmvalidate.application.validation_run")
    return module.reopen_validation_run(root, run_id)


def _revise_threshold(session: Any, run_id: str, threshold: Any) -> Any:
    module = import_module("pharmvalidate.application.validation_run")
    return module.revise_validation_threshold(session, run_id, threshold)


def stored_report_evidence(session: Any, run_id: str) -> Any:
    if run_id not in session.manifest.settings.get("validation_runs", {}):
        return None
    module = import_module("pharmvalidate.application.validation_run")
    return module.reopen_validation_run(session.root, run_id).report_binding
