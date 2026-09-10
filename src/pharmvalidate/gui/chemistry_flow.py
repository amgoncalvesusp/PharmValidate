"""Desktop molecular file selection and project-owned conformer dispatch."""

from __future__ import annotations

import logging
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton

logger = logging.getLogger(__name__)


class ChemistryFlow(QObject):
    def __init__(self, window: Any) -> None:
        super().__init__(window)
        self.window = window
        self.smiles_loader = _load_smiles
        self.molecular_loader = _load_molecular
        self.conversion_loader = _from_conversion
        self._conversion: Any = None
        self._conformers: Any = None
        self._records: tuple[Any, ...] = ()
        self._source_token: Any = None
        self._job_token: Any = None
        self._token: Any = None
        self._closed = False
        self._export_job: Any = None
        self._registered_command: Any = None
        self._export_button: Any = None
        self._folder_button: Any = None
        self._conversion_export_button: Any = None
        self._input_qc_button: Any = None
        self._input_summary: Any = None
        self._input_outcome: Any = None
        self._load_button: Any = None
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(250)
        self.poll_timer.timeout.connect(self.poll)
        window.project_manager.project_changed.connect(self.project_changed)

    def attach(self, tool_id: str, page: Any) -> None:
        if tool_id in {"molecular_conversion", "conformers"}:
            self._token = self._current_token()
        if tool_id == "molecular_conversion" and self._conversion is not page:
            self._conversion = page
            page.source_selection_requested.connect(self.select_molecular_source)
            page.export_requested.connect(self.export_molecules)
            page.conversion_completed.connect(self.accept_conversion)
            button = QPushButton("Export complete conversion QC…", page)
            button.setObjectName("molecularExportQcButton")
            button.setEnabled(False)
            button.clicked.connect(self.export_conversion_qc)
            page.layout().addWidget(button)
            self._conversion_export_button = button
        elif tool_id == "conformers" and self._conformers is not page:
            self._conformers = page
            page.set_host_callbacks(
                prepare_submission=lambda command: self._register(command, page),
                confirm_large=lambda estimate: self.confirm_large(estimate),
                context_is_current=lambda: not self._closed
                and self._conformers is page
                and self._job_token == self._current_token(),
            )
            page.job_submitted.connect(self._submitted)
            page.job_updated.connect(self._updated)
            page.operation_failed.connect(self.window.set_status)
            button = QPushButton("Load SDF / MOL2 / SMILES for conformers…", page)
            button.setObjectName("conformerLoadSmilesButton")
            button.clicked.connect(self.select_smiles)
            button.setEnabled(self._current_token() is not None)
            button.setToolTip(
                "Create or open a project first to save generated structures, QC and checkpoints."
            )
            self._load_button = button
            page.layout().insertWidget(1, button)
            self._input_summary = QLabel(page)
            self._input_summary.setObjectName("conformerInputSummary")
            self._input_summary.setTextFormat(Qt.TextFormat.PlainText)
            self._input_summary.setWordWrap(True)
            self._input_summary.setText(
                "Use this module independently: create/open a project (Ctrl+N / Ctrl+O), "
                "load structures here, then Run. No conversion module is required. "
                "New conformers are generated; original coordinates are not preserved."
            )
            page.layout().insertWidget(2, self._input_summary)
            self._input_qc_button = QPushButton("Export input conversion QC…", page)
            self._input_qc_button.setObjectName("conformerExportInputQcButton")
            self._input_qc_button.setEnabled(self._input_outcome is not None)
            self._input_qc_button.clicked.connect(self.export_input_qc)
            page.layout().insertWidget(3, self._input_qc_button)
            project_buttons = QHBoxLayout()
            for action, signal in (
                ("New", self.window.project_manager.create_destination_requested),
                ("Open", self.window.project_manager.open_destination_requested),
            ):
                project_button = QPushButton(f"{action} project…", page)
                project_button.setObjectName(f"conformer{action}ProjectButton")
                project_button.clicked.connect(signal.emit)
                project_buttons.addWidget(project_button)
            page.layout().insertLayout(1, project_buttons)
            self._export_button = QPushButton("Export structures and QC (ZIP)…", page)
            self._export_button.setObjectName("conformerExportResultsButton")
            self._export_button.setEnabled(False)
            self._export_button.clicked.connect(self.export_conformers)
            page.layout().addWidget(self._export_button)
            self._folder_button = QPushButton("Open generated output folder", page)
            self._folder_button.setObjectName("conformerOpenOutputButton")
            self._folder_button.setEnabled(False)
            self._folder_button.clicked.connect(self.open_conformer_folder)
            page.layout().addWidget(self._folder_button)
            self._set_context()

    def select_molecular_source(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self.window, "Select molecular source", filter="Molecules (*.sdf *.mol2 *.pdb)"
        )
        if filename and self._conversion is not None:
            self._conversion_export_button.setEnabled(False)
            self._clear_records()
            self._conversion.load_source(Path(filename))

    def export_molecules(self, export_format: str) -> None:
        if export_format not in {"smi", "csv", "xlsx"} or self._conversion is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self.window,
            "Export converted molecules",
            f"molecules.{export_format}",
            f"{export_format.upper()} (*.{export_format})",
        )
        if filename:
            self._conversion.export_records(Path(filename), export_format)

    def accept_conversion(self, outcome: Any) -> None:
        self._clear_records()
        self._input_outcome = outcome
        if self._input_qc_button is not None:
            self._input_qc_button.setEnabled(True)
        if self._conversion_export_button is not None:
            self._conversion_export_button.setEnabled(True)
        try:
            self.set_records(self.conversion_loader(outcome))
        except Exception as error:
            self._failure("Converted molecules could not become conformer inputs", error)
            return
        self.window.set_status(
            f"Loaded {len(self._records)} conformer parent(s). "
            "Review the molecular conversion confidence and warnings before running."
        )
        self._show_input_summary(
            f"Converted input: {len(self._records)} parent(s). "
            "Review/export input conversion QC. New conformers are generated; "
            "original coordinates are not preserved."
        )

    def select_smiles(self) -> None:
        if self._current_token() is None:
            self.window.set_status("Create or open a project, then load conformer inputs here.")
            return
        filename, _ = QFileDialog.getOpenFileName(
            self.window,
            "Load conformer molecular inputs",
            filter="Molecular inputs (*.sdf *.mol2 *.smi *.smiles *.txt);;"
            "SDF (*.sdf);;MOL2 (*.mol2);;SMILES (*.smi *.smiles *.txt)",
        )
        if filename:
            source = Path(filename)
            if source.suffix.casefold() in {".sdf", ".mol2"}:
                self.load_molecular(source)
            else:
                self.load_smiles(source)

    def load_molecular(self, source: Path) -> bool:
        self._clear_records()
        try:
            outcome = self.molecular_loader(source)
            self._input_outcome = outcome
            if self._input_qc_button is not None:
                self._input_qc_button.setEnabled(True)
            results = outcome.result.results
            warnings = sum(item.confidence.value != "high" for item in results)
            self._show_input_summary(
                f"{source.name}: {len(results)} converted, "
                f"{len(outcome.result.failures)} failed, {warnings} require review. "
                "Export input conversion QC for full confidence and warning details. "
                "New conformers are generated; original coordinates are not preserved."
            )
            self.set_records(self.conversion_loader(outcome))
        except Exception as error:
            self._failure("Molecular inputs could not be prepared; generation is blocked", error)
            if self._input_summary is not None:
                detail = " ".join(str(error).split())[:200]
                self._show_input_summary(
                    f"{self._input_summary.text()}\nGeneration blocked: {detail}"
                )
            return False
        self.window.set_status(f"Loaded {len(self._records)} parent(s) directly for conformers.")
        return True

    def _show_input_summary(self, message: str) -> None:
        if self._input_summary is not None:
            self._input_summary.setText(message)

    def load_smiles(self, source: Path) -> bool:
        self._clear_records()
        try:
            self.set_records(self.smiles_loader(source))
        except Exception as error:
            self._failure("SMILES inputs could not be loaded", error)
            return False
        self.window.set_status(
            f"Loaded {len(self._records)} parent(s); one supplied structure per parent."
        )
        self._show_input_summary(
            f"{source.name}: {len(self._records)} parent(s) loaded. "
            "New conformers are generated; original coordinates are not preserved."
        )
        return True

    def set_records(self, records: tuple[Any, ...]) -> None:
        self._invalidate_conformer_exports()
        models = import_module("pharmvalidate.jobs.models")
        normalized = tuple(records)
        if not normalized or not all(
            isinstance(record, models.ConformerBatchParent) for record in normalized
        ):
            raise ValueError("Conformer inputs must be non-empty typed parent records.")
        self._records = normalized
        self._source_token = self._current_token()
        self._set_context()

    def _clear_records(self) -> None:
        self._invalidate_conformer_exports()
        self._records = ()
        self._source_token = None
        self._input_outcome = None
        if self._input_qc_button is not None:
            self._input_qc_button.setEnabled(False)
        self._show_input_summary("No valid conformer input loaded. Load SDF / MOL2 / SMILES.")

    def _invalidate_conformer_exports(self) -> None:
        self._export_job = None
        for button in (self._export_button, self._folder_button):
            if button is not None:
                button.setEnabled(False)

    def _set_context(self) -> None:
        session = self.window.project_manager.session
        if self._conformers is None or session is None or not self._records:
            return
        self._conformers.set_batch_context(
            records=self._records,
            project_root=str(session.root),
            output_locator="artifacts/conformers/pending",
            checkpoint_locator="checkpoints/pending.json",
            run_id="pending-conformers",
        )
        self._conformers.set_workload_inputs(
            molecule_count=len(self._records),
            microspecies_per_molecule=1,
            stereoisomers_per_microspecies=1,
        )

    def _register(self, command: Any, page: Any) -> Any:
        manager = self.window.project_manager
        if self._closed or page is not self._conformers:
            return None
        if not self._records or self._source_token != self._current_token():
            self.window.set_status("Load molecular inputs again for the current project.")
            return None
        if not manager.flush_autosave():
            return None
        session = manager.session
        if session is None:
            self.window.set_status("Create or open a project before generating conformers.")
            return None
        application = import_module("pharmvalidate.application")
        expected_token = self._current_token()
        run_id = f"conformers-{uuid4().hex}"
        payload = {
            **command.model_dump(mode="python"),
            "records": self._records,
            "run_id": run_id,
            "project_root": str(session.root),
            "output_locator": f"artifacts/conformers/{run_id}",
            "checkpoint_locator": f"checkpoints/{run_id}.json",
        }
        prepared = application.ConformerBatchCommand.model_validate(payload)
        configurations = dict(session.manifest.settings.get("run_configurations", {}))
        settings = {
            **session.manifest.settings,
            "selected_run_id": run_id,
            "run_configurations": {
                **configurations,
                run_id: {
                    "kind": "conformer_batch",
                    "config": prepared.config.model_dump(mode="json"),
                    "input_conversion": (
                        None
                        if self._input_outcome is None
                        else self._input_outcome.result.model_dump(mode="json")
                    ),
                    "source_geometry_preserved": False,
                },
            },
        }
        manifest = session.manifest.model_copy(
            update={
                "run_ids": (*session.manifest.run_ids, run_id),
                "settings": settings,
            }
        )
        if manager.save_project(manifest) is None:
            self.window.set_status("Conformer run could not be registered; job was not submitted.")
            return None
        if self._current_token() != expected_token or self._conformers is not page:
            self.window.set_status(
                "Project changed before dispatch; conformer job was not submitted."
            )
            return None
        manager.select_run(run_id)
        self._job_token = self._current_token()
        self._registered_command = prepared
        return prepared

    def confirm_large(self, estimate: Any) -> bool:
        answer = QMessageBox.question(
            self.window,
            "Confirm large conformer job",
            f"Generate up to {estimate.structure_count:,} structures? "
            "Review the workload and storage estimate before continuing.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _submitted(self, _job_id: str) -> None:
        if self._closed or self._job_token != self._current_token():
            return
        self._export_job = None
        self._export_button.setEnabled(False)
        self._folder_button.setEnabled(False)
        # Job services publish their resumable sidecar before returning from submit.
        session = self.window.project_manager.session
        if session is not None:
            self.window.project_manager.open_project(session.root)
        self.poll_timer.start()

    def poll(self) -> None:
        if self._closed or self._conformers is None:
            self.poll_timer.stop()
            return
        if self._job_token != self._current_token():
            self.project_changed(self.window.project_manager.session)
            return
        self._conformers.refresh_status()

    def _updated(self, snapshot: Any) -> None:
        if self._closed or self._job_token != self._current_token():
            return
        if snapshot.status.value in {"completed", "cancelled", "failed"}:
            self.poll_timer.stop()
            session = self.window.project_manager.session
            if session is not None:
                self.window.project_manager.open_project(session.root)
            if (
                snapshot.status.value in {"completed", "cancelled"}
                and snapshot.result_payload is not None
                and self._registered_command is not None
                and self._records == self._registered_command.records
            ):
                try:
                    application = import_module("pharmvalidate.application.commands")
                    result = application.ConformerBatchOutcome.model_validate(
                        snapshot.result_payload
                    )
                    self._export_job = (self._registered_command, result, snapshot)
                    self._export_button.setEnabled(True)
                    self._folder_button.setEnabled(True)
                except (ValueError, TypeError) as error:
                    self._failure("Conformer result is unavailable for export", error)

    def export_conformers(self) -> None:
        if self._export_job is None or self._job_token != self._current_token():
            return
        filename, _ = QFileDialog.getSaveFileName(
            self.window, "Export structures and complete QC", "conformers.zip", "ZIP (*.zip)"
        )
        if not filename:
            return
        try:
            module = import_module("pharmvalidate.application.chemistry_exports")
            path = module.export_conformer_results(*self._export_job, Path(filename))
            self.window.set_status(f"Conformer structures and QC exported to {path}")
        except Exception as error:
            self._failure("Conformer export failed", error)

    def open_conformer_folder(self) -> None:
        if self._export_job is None or self._job_token != self._current_token():
            return
        command, result, _snapshot = self._export_job
        root = Path(command.project_root).resolve()
        folder = (root / command.output_locator).resolve()
        if (
            folder.is_relative_to(root)
            and folder.is_dir()
            and str(folder) == result.result.output_dir
        ):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        else:
            self.window.set_status("The conformer output folder is no longer available.")

    def export_conversion_qc(self) -> None:
        if self._conversion is None or self._token != self._current_token():
            return
        outcome = self._conversion.conversion_outcome
        self._export_conversion_outcome(outcome)

    def export_input_qc(self) -> None:
        if self._token == self._current_token():
            self._export_conversion_outcome(self._input_outcome)

    def _export_conversion_outcome(self, outcome: Any) -> None:
        if outcome is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self.window,
            "Export complete conversion QC",
            "conversion-qc.json",
            "JSON (*.json);;Excel workbook (*.xlsx);;CSV bundle (*.zip)",
        )
        if not filename:
            return
        try:
            module = import_module("pharmvalidate.application.result_exports")
            snapshot = module.ResultExportSnapshot.from_payload(
                kind="molecular_conversion",
                payload=outcome.model_dump(mode="json"),
                metadata={"source_path": outcome.result.source_path},
                tables={
                    "converted": [item.model_dump(mode="json") for item in outcome.result.results],
                    "failures": [item.model_dump(mode="json") for item in outcome.result.failures],
                },
            )
            module.export_result(snapshot, Path(filename))
            self.window.set_status(f"Complete conversion QC exported to {filename}")
        except Exception as error:
            self._failure("Conversion QC export failed", error)

    def project_changed(self, _session: Any) -> None:
        token = self._current_token()
        if token == self._token:
            return
        if self._token is None and token is not None and not self._records:
            # Keep the empty standalone page when its New/Open project buttons
            # activate the first project; no imported input or job can be stale.
            self._token = token
            if self._load_button is not None:
                self._load_button.setEnabled(True)
            return
        self._token = token
        was_running = self.poll_timer.isActive()
        self.poll_timer.stop()
        self._job_token = None
        self._export_job = None
        self._registered_command = None
        if self._conformers is not None and was_running:
            self._conformers.cancel()
        self._conformers = None
        self._conversion = None
        self._clear_records()
        for tool_id in ("molecular_conversion", "conformers"):
            self.window.workspace.discard_tool_page(tool_id)

    def _current_token(self) -> Any:
        session = self.window.project_manager.session
        return (
            None
            if session is None
            else (str(Path(session.root).resolve()), session.manifest.metadata.project_id)
        )

    def shutdown(self) -> None:
        self._closed = True
        was_running = self.poll_timer.isActive()
        self.poll_timer.stop()
        if self._conformers is not None and was_running:
            self._conformers.cancel()

    def _failure(self, message: str, error: Exception) -> None:
        logger.warning("%s: %s", message, error, exc_info=True)
        detail = (
            " ".join(str(error).split())[:200] if isinstance(error, ValueError | OSError) else ""
        )
        self.window.set_status(f"{message}. {detail}".strip())


def _load_smiles(source: Path) -> tuple[Any, ...]:
    return import_module("pharmvalidate.application.molecular_inputs").load_conformer_smiles(source)


def _load_molecular(source: Path) -> Any:
    return import_module("pharmvalidate.application.molecular_inputs").load_conformer_molecular(
        source
    )


def _from_conversion(outcome: Any) -> tuple[Any, ...]:
    return import_module(
        "pharmvalidate.application.molecular_inputs"
    ).conformer_parents_from_conversion(outcome)
