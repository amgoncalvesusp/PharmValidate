"""Conformer generation presentation over typed application and job services."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from importlib import import_module
from typing import Any, Protocol

from PySide6.QtCore import Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class ConformerApplicationService(Protocol):
    def configure_conformers(self, command: Any) -> Any: ...

    def estimate_conformer_workload(self, command: Any) -> Any: ...


class ConformerJobProtocol(Protocol):
    def submit(self, command: Any) -> str: ...

    def resume(self, command: Any) -> str: ...

    def cancel(self, job_id: str) -> Any: ...

    def status(self, job_id: str) -> Any: ...


ConfirmationCallback = Callable[[Any], bool]


class ConformerGenerationModule(QWidget):
    job_submitted = Signal(str)
    job_updated = Signal(object)
    confirmation_required = Signal(object)
    operation_failed = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        application_service: ConformerApplicationService | None = None,
        job_service: ConformerJobProtocol | None = None,
        confirmation_callback: ConfirmationCallback | None = None,
        large_job_threshold: int = 100_000,
    ) -> None:
        super().__init__(parent)
        if isinstance(large_job_threshold, bool) or large_job_threshold <= 0:
            raise ValueError("large_job_threshold must be a positive integer.")
        self.setObjectName("conformerGenerationModule")
        self.setAccessibleName("Conformer generation")
        self._application = application_service
        self._job_service = job_service
        self._owns_job_service = False
        self._job_worker_policy: int | str | None = None
        self._confirmation = confirmation_callback
        self._submission_preparer: Callable[[Any], Any | None] | None = None
        self._context_is_current: Callable[[], bool] | None = None
        self._large_job_threshold = large_job_threshold
        self._batch_context: dict[str, Any] | None = None
        self._workload_inputs = (1, 1, 1, None)
        self._active_job_id: str | None = None
        self._job_terminal = True
        self._last_command: Any | None = None
        self._qc_records: tuple[Any, ...] = ()
        self._qc_index = 0
        self._controls: dict[str, Any] = {}
        self._status = _label("conformerStatusMessage", "Conformer job status", self)
        self._progress = _label("conformerProgressMessage", "Conformer progress", self)
        self._partials = _label("conformerPartialResults", "Conformer partial results", self)
        self._estimate = _label("conformerWorkloadEstimate", "Conformer workload estimate", self)
        self._qc_position = _label("conformerQcPosition", "Conformer QC position", self)
        self._qc_table = _qc_table(self)
        self._qc_preview = _qc_preview(self)
        self._build_ui()
        self.refresh_estimate()

    @property
    def active_job_id(self) -> str | None:
        return self._active_job_id

    def set_host_callbacks(
        self,
        *,
        prepare_submission: Callable[[Any], Any | None],
        confirm_large: ConfirmationCallback,
        context_is_current: Callable[[], bool] | None = None,
    ) -> None:
        """Let the desktop register an approved command before job dispatch."""
        self._submission_preparer = prepare_submission
        self._confirmation = confirm_large
        self._context_is_current = context_is_current

    def set_batch_context(
        self,
        *,
        records: Sequence[Any],
        project_root: str,
        output_locator: str,
        checkpoint_locator: str,
        run_id: str,
    ) -> None:
        self._batch_context = {
            "records": tuple(records),
            "project_root": project_root,
            "output_locator": output_locator,
            "checkpoint_locator": checkpoint_locator,
            "run_id": run_id,
        }

    def set_workload_inputs(
        self,
        *,
        molecule_count: int,
        microspecies_per_molecule: int,
        stereoisomers_per_microspecies: int,
        sampled_bytes_per_structure: int | None = None,
    ) -> None:
        self._workload_inputs = (
            molecule_count,
            microspecies_per_molecule,
            stereoisomers_per_microspecies,
            sampled_bytes_per_structure,
        )
        self.refresh_estimate()

    def current_setup(self) -> Any:
        molecular = import_module("pharmvalidate.application.molecular")
        command = molecular.ConformerSetupCommand(
            max_conformers=self._controls["max_conformers"].value(),
            master_seed=self._controls["master_seed"].value(),
            prune_rms_threshold=_optional_float(self._controls["prune"]),
            minimization=self._controls["minimization"].currentData(),
            energy_window_kcal=_optional_float(self._controls["energy_window"]),
            worker_policy=_worker_policy(self._controls["workers"]),
            allow_multifragment=self._controls["allow_multifragment"].isChecked(),
            retain_unminimized_if_force_field_fails=self._controls["retain"].isChecked(),
        )
        return self._application_service().configure_conformers(command)

    def refresh_estimate(self) -> Any | None:
        molecular = import_module("pharmvalidate.application.molecular")
        molecules, microspecies, stereoisomers, sampled_bytes = self._workload_inputs
        try:
            command = molecular.ConformerWorkloadCommand(
                molecule_count=molecules,
                microspecies_per_molecule=microspecies,
                stereoisomers_per_microspecies=stereoisomers,
                max_conformers=self._controls["max_conformers"].value(),
                sampled_bytes_per_structure=sampled_bytes,
            )
            estimate = self._application_service().estimate_conformer_workload(command)
        except Exception as error:
            self._reject(error, "The conformer workload could not be estimated.")
            return None
        self._estimate.setText(_estimate_text(estimate))
        return estimate

    def submit(self) -> str | None:
        if self._active_job_id is not None and not self._job_terminal:
            self._reject(ValueError(), "A conformer job is already active.")
            return None
        prepared = self._prepare_submission()
        if prepared is None:
            return None
        command, setup, estimate = prepared
        if not self._confirm_if_large(estimate):
            return None
        try:
            if self._submission_preparer is not None:
                command = self._submission_preparer(command)
                if command is None:
                    return None
                application = import_module("pharmvalidate.application")
                if not isinstance(command, application.ConformerBatchCommand):
                    raise TypeError("The desktop returned an invalid conformer command.")
            service = self._jobs(setup.worker_policy)
            job_id = service.submit(command)
        except Exception as error:
            self._reject(error, "The conformer job could not be submitted.")
            return None
        self._track_job(
            job_id,
            command,
            "Conformer job submitted.",
            worker_policy=setup.worker_policy,
        )
        return job_id

    def cancel(self) -> Any | None:
        if self._active_job_id is None or self._job_terminal:
            self._reject(ValueError(), "There is no active conformer job to cancel.")
            return None
        try:
            snapshot = self._jobs(self._tracked_worker_policy()).cancel(self._active_job_id)
        except Exception as error:
            self._reject(error, "The conformer job could not be cancelled.")
            return None
        if not self._accept_snapshot(snapshot):
            return None
        return snapshot

    def resume(self) -> str | None:
        if self._context_is_current is not None and not self._context_is_current():
            self._reject(ValueError(), "The conformer checkpoint belongs to another project.")
            return None
        if self._last_command is None or not self._job_terminal:
            self._reject(ValueError(), "No cancelled or completed conformer checkpoint is ready.")
            return None
        try:
            policy = self._tracked_worker_policy()
            job_id = self._jobs(policy).resume(self._last_command)
        except Exception as error:
            self._reject(error, "The conformer checkpoint could not be resumed.")
            return None
        self._track_job(
            job_id,
            self._last_command,
            "Conformer checkpoint resumed.",
            worker_policy=policy,
        )
        return job_id

    def refresh_status(self) -> Any | None:
        if self._active_job_id is None:
            self._reject(ValueError(), "There is no conformer job to refresh.")
            return None
        try:
            snapshot = self._jobs(self._tracked_worker_policy()).status(self._active_job_id)
        except Exception as error:
            self._reject(error, "The conformer job status is unavailable.")
            return None
        if not self._accept_snapshot(snapshot):
            return None
        return snapshot

    def set_qc_records(self, records: Sequence[Any], *, job_id: str) -> bool:
        molecular = import_module("pharmvalidate.application.molecular")
        if job_id != self._active_job_id:
            return self._reject(ValueError(), "Stale conformer QC results were rejected.")
        normalized = tuple(records)
        if not normalized or not all(
            isinstance(item, molecular.ConformerQcRecord) for item in normalized
        ):
            return self._reject(ValueError(), "Conformer QC requires typed, non-empty records.")
        self._qc_records = normalized
        self._qc_index = 0
        self._render_qc()
        return True

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._owns_job_service and self._job_service is not None:
            shutdown = getattr(self._job_service, "shutdown", None)
            if callable(shutdown):
                shutdown(wait=False)
        super().closeEvent(event)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        title = _label("conformerGenerationTitle", "Conformer generation title", self)
        title.setText("Conformer generation")
        layout.addWidget(title)
        layout.addWidget(self._configuration_tabs())
        layout.addWidget(self._workload_group())
        layout.addLayout(self._job_controls())
        layout.addWidget(self._status)
        layout.addWidget(self._progress)
        layout.addWidget(self._partials)
        layout.addWidget(self._qc_group(), 1)

    def _configuration_tabs(self) -> QTabWidget:
        tabs = QTabWidget(self)
        tabs.setObjectName("conformerConfigurationTabs")
        tabs.setAccessibleName("Standard and advanced conformer settings")
        tabs.addTab(self._standard_tab(), "Standard")
        tabs.addTab(self._advanced_tab(), "Advanced")
        return tabs

    def _standard_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        maximum = QSpinBox(tab)
        maximum.setObjectName("conformerMaxCount")
        maximum.setAccessibleName("Maximum conformers per molecule")
        maximum.setRange(1, 100_000)
        maximum.setValue(500)
        maximum.valueChanged.connect(self.refresh_estimate)
        self._controls["max_conformers"] = maximum
        defaults = QLabel(
            "Safe defaults: ETKDGv3, enforced chirality, deterministic seed, "
            "and MMFF94s → MMFF94 → UFF fallback.",
            tab,
        )
        defaults.setObjectName("conformerStandardDefaults")
        defaults.setWordWrap(True)
        form.addRow("Maximum conformers", maximum)
        form.addRow(defaults)
        return tab

    def _advanced_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        self._add_numeric_advanced_controls(form, tab)
        self._add_policy_advanced_controls(form, tab)
        policy = QLabel(
            "Embedding: ETKDGv3; chirality enforced; ring behavior uses RDKit ETKDGv3 defaults. "
            "Intra-molecule threads remain 1 for deterministic generation.",
            tab,
        )
        policy.setObjectName("conformerEmbeddingPolicy")
        policy.setAccessibleName("Read-only conformer embedding policy")
        policy.setWordWrap(True)
        form.addRow(policy)
        return tab

    def _add_numeric_advanced_controls(self, form: QFormLayout, parent: QWidget) -> None:
        seed = _integer_control("conformerSeed", "Master random seed", 1, 2**31 - 1, parent)
        seed.setValue(20_240_517)
        prune = _optional_float_control("conformerPruneRms", "Pruning RMS threshold", parent)
        energy = _optional_float_control("conformerEnergyWindow", "Energy window kcal/mol", parent)
        workers = _integer_control("conformerWorkers", "Worker policy", 0, 256, parent)
        workers.setSpecialValueText("Auto (CPU - 1)")
        workers.setValue(0)
        self._controls.update(
            master_seed=seed,
            prune=prune,
            energy_window=energy,
            workers=workers,
        )
        form.addRow("Master seed", seed)
        form.addRow("Prune RMS threshold", prune)
        form.addRow("Energy window (kcal/mol)", energy)
        form.addRow("Workers", workers)

    def _add_policy_advanced_controls(self, form: QFormLayout, parent: QWidget) -> None:
        minimization = QComboBox(parent)
        minimization.setObjectName("conformerMinimization")
        minimization.setAccessibleName("Conformer minimization policy")
        for label, value in (
            ("Auto: MMFF94s → MMFF94 → UFF", "auto"),
            ("MMFF94s", "mmff94s"),
            ("MMFF94", "mmff94"),
            ("UFF", "uff"),
            ("No minimization", "none"),
        ):
            minimization.addItem(label, value)
        allow = _check_box("conformerAllowMultifragment", "Allow multifragment molecules", parent)
        retain = _check_box(
            "conformerRetainUnminimized",
            "Retain embedded conformers if every supported force field fails",
            parent,
        )
        self._controls.update(
            minimization=minimization,
            allow_multifragment=allow,
            retain=retain,
        )
        form.addRow("Minimization", minimization)
        form.addRow(allow)
        form.addRow(retain)

    def _workload_group(self) -> QGroupBox:
        group = QGroupBox("Workload estimate", self)
        group.setObjectName("conformerWorkloadGroup")
        layout = QVBoxLayout(group)
        layout.addWidget(self._estimate)
        return group

    def _job_controls(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        for text, name, handler in (
            ("Run", "conformerRunButton", self.submit),
            ("Cancel", "conformerCancelButton", self.cancel),
            ("Resume checkpoint", "conformerResumeButton", self.resume),
            ("Refresh", "conformerRefreshButton", self.refresh_status),
        ):
            button = QPushButton(text, self)
            button.setObjectName(name)
            button.setAccessibleName(text)
            button.clicked.connect(handler)
            layout.addWidget(button)
        return layout

    def _qc_group(self) -> QGroupBox:
        group = QGroupBox("Ensemble QC", self)
        group.setObjectName("conformerQcGroup")
        layout = QVBoxLayout(group)
        nav = QHBoxLayout()
        previous = QPushButton("Previous", group)
        previous.setObjectName("conformerQcPreviousButton")
        previous.setAccessibleName("Previous conformer")
        previous.clicked.connect(self._previous_qc)
        following = QPushButton("Next", group)
        following.setObjectName("conformerQcNextButton")
        following.setAccessibleName("Next conformer")
        following.clicked.connect(self._next_qc)
        nav.addWidget(previous)
        nav.addWidget(self._qc_position)
        nav.addWidget(following)
        layout.addLayout(nav)
        layout.addWidget(self._qc_table)
        layout.addWidget(self._qc_preview)
        return group

    def _prepare_submission(self) -> tuple[Any, Any, Any] | None:
        if self._batch_context is None:
            self._reject(ValueError(), "Set conformer batch inputs before submission.")
            return None
        try:
            setup = self.current_setup()
            estimate = self.refresh_estimate()
            if estimate is None:
                return None
            application = import_module("pharmvalidate.application")
            command = application.ConformerBatchCommand(
                config=setup.batch_config,
                **self._batch_context,
            )
        except Exception as error:
            self._reject(error, "The conformer command is invalid.")
            return None
        return command, setup, estimate

    def _confirm_if_large(self, estimate: Any) -> bool:
        if estimate.structure_count <= self._large_job_threshold:
            return True
        self.confirmation_required.emit(estimate)
        if self._confirmation is None or not self._confirmation(estimate):
            self._reject(
                ValueError(),
                "Explicit confirmation is required before submitting this large conformer job.",
            )
            return False
        return True

    def _track_job(
        self,
        job_id: str,
        command: Any,
        message: str,
        *,
        worker_policy: int | str,
    ) -> None:
        self._clear_job_display()
        self._active_job_id = job_id
        self._job_terminal = False
        self._last_command = command
        self._job_worker_policy = worker_policy
        self._status.setText(message)
        self.job_submitted.emit(job_id)

    def _clear_job_display(self) -> None:
        self._progress.clear()
        self._partials.clear()
        self._qc_records = ()
        self._qc_index = 0
        self._qc_position.setText("0 / 0")
        self._qc_preview.clear()
        for row in range(self._qc_table.rowCount()):
            self._qc_table.takeItem(row, 1)

    def _accept_snapshot(self, snapshot: Any) -> bool:
        if snapshot.job_id != self._active_job_id:
            return self._reject(ValueError(), "Stale conformer job status was rejected.")
        status = snapshot.status.value
        self._job_terminal = status in {"completed", "failed", "cancelled"}
        self._status.setText(f"Conformer job: {status}")
        entity = f" — {snapshot.current_entity_id}" if snapshot.current_entity_id else ""
        self._progress.setText(f"{snapshot.message or 'No progress message.'}{entity}")
        total = snapshot.total_units if snapshot.total_units is not None else "unknown"
        self._partials.setText(f"Completed parents: {snapshot.completed_units} / {total}")
        self.job_updated.emit(snapshot)
        return True

    def _render_qc(self) -> None:
        if not self._qc_records:
            return
        record = self._qc_records[self._qc_index]
        values = (
            record.conformer_id,
            record.parent_id,
            record.microspecies_id,
            record.stereoisomer_id,
            _energy_text(record.energy_kcal_mol),
            _energy_text(record.delta_energy_kcal_mol),
            record.minimizer or "Unavailable",
            record.preview_kind.replace("_", " "),
        )
        for row, value in enumerate(values):
            self._qc_table.setItem(row, 1, QTableWidgetItem(value))
        self._qc_preview.setPlainText(record.preview_text)
        self._qc_position.setText(f"{self._qc_index + 1} / {len(self._qc_records)}")

    def _previous_qc(self) -> None:
        if self._qc_records:
            self._qc_index = max(0, self._qc_index - 1)
            self._render_qc()

    def _next_qc(self) -> None:
        if self._qc_records:
            self._qc_index = min(len(self._qc_records) - 1, self._qc_index + 1)
            self._render_qc()

    def _application_service(self) -> ConformerApplicationService:
        if self._application is None:
            services = import_module("pharmvalidate.application.services")
            self._application = services.WorkflowService()
        return self._application

    def _jobs(self, worker_policy: int | str = "auto") -> ConformerJobProtocol:
        if self._owns_job_service and self._job_worker_policy != worker_policy:
            self._shutdown_owned_jobs()
        if self._job_service is None:
            services = import_module("pharmvalidate.application.services")
            self._job_service = services.ConformerJobService(max_workers=worker_policy)
            self._owns_job_service = True
            self._job_worker_policy = worker_policy
        return self._job_service

    def _shutdown_owned_jobs(self) -> None:
        if self._job_service is None:
            return
        shutdown = getattr(self._job_service, "shutdown", None)
        if callable(shutdown):
            shutdown(wait=False)
        self._job_service = None
        self._owns_job_service = False

    def _tracked_worker_policy(self) -> int | str:
        return self._job_worker_policy if self._job_worker_policy is not None else "auto"

    def _reject(self, error: Exception, fallback: str) -> bool:
        if type(error).__name__ == "ValidationError":
            message = fallback
        elif isinstance(error, ValueError | FileExistsError):
            normalized = " ".join(str(error).split())
            message = normalized[:300] or fallback
        else:
            message = fallback
        self._status.setText(message)
        self.operation_failed.emit(message)
        return False


def _label(object_name: str, accessible_name: str, parent: QWidget) -> QLabel:
    label = QLabel(parent)
    label.setObjectName(object_name)
    label.setAccessibleName(accessible_name)
    label.setWordWrap(True)
    return label


def _integer_control(
    object_name: str,
    accessible_name: str,
    minimum: int,
    maximum: int,
    parent: QWidget,
) -> QSpinBox:
    control = QSpinBox(parent)
    control.setObjectName(object_name)
    control.setAccessibleName(accessible_name)
    control.setRange(minimum, maximum)
    return control


def _optional_float_control(
    object_name: str,
    accessible_name: str,
    parent: QWidget,
) -> QDoubleSpinBox:
    control = QDoubleSpinBox(parent)
    control.setObjectName(object_name)
    control.setAccessibleName(accessible_name)
    control.setRange(0.0, 1_000_000.0)
    control.setDecimals(3)
    control.setSpecialValueText("Disabled")
    control.setValue(0.0)
    return control


def _check_box(object_name: str, text: str, parent: QWidget) -> QCheckBox:
    control = QCheckBox(text, parent)
    control.setObjectName(object_name)
    control.setAccessibleName(text)
    return control


def _qc_table(parent: QWidget) -> QTableWidget:
    table = QTableWidget(8, 2, parent)
    table.setObjectName("conformerQcMetadata")
    table.setAccessibleName("Conformer QC metadata")
    table.setHorizontalHeaderLabels(["Field", "Value"])
    fields = (
        "Conformer ID",
        "Parent ID",
        "Microspecies ID",
        "Stereoisomer ID",
        "Energy",
        "Delta energy",
        "Minimizer",
        "Preview",
    )
    for row, field in enumerate(fields):
        table.setItem(row, 0, QTableWidgetItem(field))
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    return table


def _qc_preview(parent: QWidget) -> QPlainTextEdit:
    preview = QPlainTextEdit(parent)
    preview.setObjectName("conformerQcPreview")
    preview.setAccessibleName("Conformer two-dimensional or basic three-dimensional preview")
    preview.setReadOnly(True)
    preview.setPlaceholderText("Select typed conformer QC records to inspect their preview.")
    return preview


def _optional_float(control: QDoubleSpinBox) -> float | None:
    return None if control.value() == control.minimum() else control.value()


def _worker_policy(control: QSpinBox) -> int | str:
    return "auto" if control.value() == control.minimum() else control.value()


def _estimate_text(estimate: Any) -> str:
    basis = "sample" if estimate.storage_basis == "sample" else "4 KiB heuristic"
    return (
        f"{estimate.structure_count:,} structures = {estimate.molecule_count} molecules × "
        f"{estimate.microspecies_per_molecule} microspecies × "
        f"{estimate.stereoisomers_per_microspecies} stereoisomers × "
        f"{estimate.max_conformers} conformers; estimated storage "
        f"{estimate.estimated_storage_mib:,.2f} MiB ({basis}, "
        f"{estimate.bytes_per_structure:,} bytes/structure)."
    )


def _energy_text(value: float | None) -> str:
    return "Unavailable" if value is None else f"{value:.3f} kcal/mol"


__all__ = [
    "ConformerApplicationService",
    "ConformerGenerationModule",
    "ConformerJobProtocol",
]
