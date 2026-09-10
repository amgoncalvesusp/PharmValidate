"""Project lifecycle presentation with guarded debounced autosave."""

from __future__ import annotations

from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from PySide6.QtCore import QSignalBlocker, QTimer, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class ProjectLifecycleProtocol(Protocol):
    @property
    def session(self) -> Any | None: ...

    def create_project(self, root: Path, *, name: str, description: str | None = None) -> Any: ...

    def open_project(self, root: Path) -> Any: ...

    def save_project(self, command: Any) -> Any: ...

    def save_portable_copy(
        self, destination: Path, *, input_artifact_ids: tuple[str, ...]
    ) -> Any: ...

    def duplicate_analysis(self, source_run_id: str) -> Any: ...

    def resume_interrupted_job(self, run_id: str) -> str: ...


class ProjectManagerModule(QWidget):
    project_changed = Signal(object)
    run_selection_changed = Signal(str)
    operation_failed = Signal(str)
    job_resumed = Signal(str)
    create_destination_requested = Signal()
    open_destination_requested = Signal()
    portable_copy_destination_requested = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        application_service: ProjectLifecycleProtocol | None = None,
        autosave_delay_ms: int = 500,
    ) -> None:
        super().__init__(parent)
        if isinstance(autosave_delay_ms, bool) or autosave_delay_ms <= 0:
            raise ValueError("autosave_delay_ms must be a positive integer.")
        self.setObjectName("projectManagerModule")
        self.setAccessibleName("Project manager")
        self._application = application_service
        self._pending: tuple[tuple[str, str], Any] | None = None
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(autosave_delay_ms)
        self._timer.timeout.connect(self.flush_autosave)
        self._status = _label("projectStatusMessage", "Project status", self)
        self._history = _history_table(self)
        self._history.itemSelectionChanged.connect(self._selection_changed)
        self._build_ui()
        self._render_session(None if application_service is None else application_service.session)

    def create_project(
        self,
        root: Path,
        *,
        name: str,
        description: str | None = None,
    ) -> Any | None:
        if not self._prepare_switch():
            return None
        return self._perform(
            "Project could not be created.",
            lambda: self._service().create_project(root, name=name, description=description),
        )

    @property
    def session(self) -> Any | None:
        return self._service().session

    def open_project(self, root: Path) -> Any | None:
        if not self._prepare_switch():
            return None
        return self._perform(
            "Project could not be opened.", lambda: self._service().open_project(root)
        )

    def save_project(self, manifest: Any | None = None) -> Any | None:
        session = self._service().session
        if session is None:
            return self._reject(ValueError(), "No active project is open.")
        command = _save_command(session, session.manifest if manifest is None else manifest)
        return self._perform(
            "Project could not be saved.", lambda: self._service().save_project(command)
        )

    def save_portable_copy(
        self,
        destination: Path,
        *,
        input_artifact_ids: Sequence[str] = (),
    ) -> Any | None:
        if not self.flush_autosave():
            return None
        return self._perform(
            "Portable copy could not be saved.",
            lambda: self._service().save_portable_copy(
                destination, input_artifact_ids=tuple(input_artifact_ids)
            ),
            render=False,
        )

    def duplicate_analysis(self, source_run_id: str | None = None) -> Any | None:
        selected = source_run_id or self._selected_run_id()
        if selected is None:
            return self._reject(ValueError(), "Select a run to duplicate.")
        if not self.flush_autosave():
            return None
        if not self._session_has_run(selected):
            return self._reject(ValueError(), "The selected run is no longer in the project.")
        return self._perform(
            "Analysis could not be duplicated.",
            lambda: self._service().duplicate_analysis(selected),
        )

    def resume_interrupted_job(self, run_id: str | None = None) -> str | None:
        selected = run_id or self._selected_run_id()
        if selected is None:
            return self._reject(ValueError(), "Select a run to resume.")
        if not self.flush_autosave():
            return None
        if not self._session_has_run(selected):
            return self._reject(ValueError(), "The selected run is no longer in the project.")
        result = self._perform(
            "Interrupted job could not be resumed.",
            lambda: self._service().resume_interrupted_job(selected),
            render=False,
        )
        if isinstance(result, str):
            self.job_resumed.emit(result)
            return result
        return None

    def schedule_autosave(self, manifest: Any) -> None:
        if self._closed:
            return
        session = self._service().session
        if session is None:
            self._reject(ValueError(), "No active project is open for autosave.")
            return
        self._pending = (_session_token(session), manifest)
        self._timer.start()
        self._status.setText("Project changes pending autosave.")

    def active_context(self) -> tuple[object, str] | None:
        session = self._service().session
        if session is None or not session.manifest.run_ids:
            return None
        selected = self._selected_run_id()
        if selected is None:
            configured = session.manifest.settings.get("selected_run_id")
            selected = configured if configured in session.manifest.run_ids else None
        return session.manifest.metadata.project_id, selected or session.manifest.run_ids[-1]

    def flush_autosave(self) -> bool:
        pending = self._pending
        self._timer.stop()
        if pending is None:
            return True
        session = self._service().session
        if session is None or pending[0] != _session_token(session):
            self._pending = None
            return self._reject_bool("Stale autosave was discarded after the project changed.")
        try:
            result = self._service().save_project(_save_command(session, pending[1]))
        except Exception as error:
            return self._reject_bool(_safe_message(error, "Project could not be saved."))
        self._pending = None
        self._render_session(result)
        self._status.setText("Project autosaved.")
        return True

    def shutdown(self) -> bool:
        if self._closed:
            return True
        if not self.flush_autosave():
            self._status.setText(
                "Project could not be closed because pending changes were not saved."
            )
            return False
        self._timer.stop()
        self._pending = None
        shutdown = getattr(self._application, "shutdown", None)
        if shutdown is not None:
            shutdown()
        self._closed = True
        return True

    def _prepare_switch(self) -> bool:
        return not self._closed and self.flush_autosave()

    def _perform(self, fallback: str, operation, *, render: bool = True) -> Any | None:
        if self._closed:
            return self._reject(ValueError(), "The project manager is closed.")
        try:
            result = operation()
        except Exception as error:
            return self._reject(error, fallback)
        if render:
            self._render_session(result)
        self._status.setText(fallback.replace("could not be", "was").rstrip(".") + ".")
        return result

    def _reject(self, error: Exception, fallback: str) -> None:
        message = _safe_message(error, fallback)
        self._status.setText(message)
        self.operation_failed.emit(message)
        return None

    def _reject_bool(self, message: str) -> bool:
        self._status.setText(message)
        self.operation_failed.emit(message)
        return False

    def _render_session(self, session: Any | None) -> None:
        run_ids = () if session is None else tuple(session.manifest.run_ids)
        with QSignalBlocker(self._history):
            self._history.setRowCount(len(run_ids))
            for row, run_id in enumerate(run_ids):
                self._history.setItem(row, 0, QTableWidgetItem(str(run_id)))
            if run_ids and session is not None:
                configured = session.manifest.settings.get("selected_run_id")
                self.select_run(configured if configured in run_ids else run_ids[-1])
        if session is not None:
            self.project_changed.emit(session)

    def select_run(self, run_id: str) -> None:
        """Synchronize presented evidence without recursively restoring it."""
        with QSignalBlocker(self._history):
            for row in range(self._history.rowCount()):
                item = self._history.item(row, 0)
                if item is not None and item.text() == run_id:
                    self._history.selectRow(row)
                    return
        raise ValueError("The requested run is not in the project history.")

    def _selection_changed(self) -> None:
        selected = self._selected_run_id()
        if selected is not None:
            self.run_selection_changed.emit(selected)

    def _selected_run_id(self) -> str | None:
        row = self._history.currentRow()
        item = self._history.item(row, 0) if row >= 0 else None
        return None if item is None else item.text()

    def _session_has_run(self, run_id: str) -> bool:
        session = self._service().session
        return session is not None and run_id in session.manifest.run_ids

    def _service(self) -> ProjectLifecycleProtocol:
        if self._application is None:
            module = import_module("pharmvalidate.application.project_lifecycle")
            self._application = module.ProjectLifecycleService()
        return self._application

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(self._status)
        history = QGroupBox("Run history", self)
        history_layout = QVBoxLayout(history)
        history_layout.addWidget(self._history)
        buttons = QGridLayout()
        for index, (text, name, callback) in enumerate(
            (
                ("Create", "projectCreateButton", self.create_destination_requested.emit),
                ("Open", "projectOpenButton", self.open_destination_requested.emit),
                ("Save", "projectSaveButton", self.save_project),
                (
                    "Save Portable Copy/Bundle",
                    "savePortableCopyButton",
                    self.portable_copy_destination_requested.emit,
                ),
                ("Duplicate analysis", "duplicateAnalysisButton", self.duplicate_analysis),
                (
                    "Resume interrupted job",
                    "resumeInterruptedJobButton",
                    self.resume_interrupted_job,
                ),
            )
        ):
            button = QPushButton(text, history)
            button.setObjectName(name)
            button.clicked.connect(lambda checked=False, operation=callback: operation())
            buttons.addWidget(button, index // 2, index % 2)
        history_layout.addLayout(buttons)
        layout.addWidget(history)


def _save_command(session: Any, manifest: Any) -> Any:
    module = import_module("pharmvalidate.application.project_lifecycle")
    return module.SaveProjectStateCommand(
        project_root=session.root,
        project_id=session.manifest.metadata.project_id,
        manifest=manifest,
    )


def _session_token(session: Any) -> tuple[str, str]:
    return str(Path(session.root).resolve()), str(session.manifest.metadata.project_id)


def _safe_message(error: Exception, fallback: str) -> str:
    detail = " ".join(str(error).split())
    if not detail:
        return fallback
    return f"{fallback.rstrip('.')} {detail[:240]}"


def _label(object_name: str, accessible_name: str, parent: QWidget) -> QLabel:
    label = QLabel("No project is open.", parent)
    label.setObjectName(object_name)
    label.setAccessibleName(accessible_name)
    label.setWordWrap(True)
    return label


def _history_table(parent: QWidget) -> QTableWidget:
    table = QTableWidget(0, 1, parent)
    table.setObjectName("runHistoryTable")
    table.setAccessibleName("Separate analysis run history")
    table.setHorizontalHeaderLabels(("Run ID",))
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    return table


__all__ = ["ProjectLifecycleProtocol", "ProjectManagerModule"]
