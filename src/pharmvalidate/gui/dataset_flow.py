"""Desktop controls for dataset audit, active selection, and decoy audit."""

from concurrent.futures import Future, ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class DatasetFlow(QObject):
    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._panels: dict[QWidget, DatasetToolPanel] = {}

    def attach(self, page: QWidget, tool_id: str) -> "DatasetToolPanel":
        if page not in self._panels:
            panel = DatasetToolPanel(page, tool_id)
            layout = page.layout()
            assert isinstance(layout, QVBoxLayout)
            layout.insertWidget(0, panel)
            self._panels[page] = panel
        panel = self._panels[page]
        panel.choose_tool(tool_id)
        return panel

    def shutdown(self) -> None:
        for panel in self._panels.values():
            panel.shutdown()


class DatasetToolPanel(QGroupBox):
    completed = Signal(object)

    def __init__(self, page: QWidget, tool_id: str) -> None:
        super().__init__("Import and execute", page)
        self.setObjectName("datasetToolControls")
        self._page: Any = page
        self._dataset: Any = None
        self._mapping: Any = None
        self._action = "audit"
        self._closed = False
        self.busy = False
        self._snapshot: Any = None
        self._pending_command: Any = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dataset-tool")
        pool = self._pool
        self.destroyed.connect(lambda: pool.shutdown(wait=False, cancel_futures=True))
        self.completed.connect(self._complete)
        self._status = QLabel(
            "Use this module independently: import SDF/MOL2 or CSV/XLSX, then confirm "
            "ID, structure and experimental classes. Add experimental data if needed.",
            self,
        )
        self._status.setObjectName("datasetToolStatus")
        self._status.setWordWrap(True)
        self._import = QPushButton("1. Import SDF / MOL2 / CSV / XLSX…", self)
        self._import.setObjectName("datasetImportButton")
        self._import.clicked.connect(self._choose_source)
        self._run = QPushButton(self)
        self._run.setObjectName("datasetExecuteButton")
        self._run.setEnabled(False)
        self._run.clicked.connect(self.run)
        layout = QVBoxLayout(self)
        layout.addWidget(self._import)
        self._policies = QTabWidget(self)
        layout.addWidget(self._policies)
        self._build_audit_policy()
        self._build_selection_policy()
        self._build_decoy_policy()
        self._export = QPushButton("Export complete results…", self)
        self._export.setObjectName("datasetExportButton")
        self._export.setEnabled(False)
        self._export.clicked.connect(self._choose_export)
        layout.addWidget(self._run)
        layout.addWidget(self._export)
        layout.addWidget(self._status)
        for combo in self._policies.findChildren(QComboBox):
            combo.currentIndexChanged.connect(self._invalidate_export)
        for check in self._policies.findChildren(QCheckBox):
            check.toggled.connect(self._invalidate_export)
        for spin in self._policies.findChildren(QDoubleSpinBox):
            spin.valueChanged.connect(self._invalidate_export)
        self._diversity_count.valueChanged.connect(self._invalidate_export)
        self.choose_tool(tool_id)

    def choose_tool(self, tool_id: str) -> None:
        choices = {
            "dataset": ("audit", "Audit dataset", 0),
            "active_selection": ("select_actives", "Select actives", 1),
            "decoy_audit": ("decoys", "Audit decoys", 2),
        }
        action, text, index = choices[tool_id]
        if action != self._action:
            self._invalidate_export()
        self._action = action
        self._run.setText(text)
        self._policies.setCurrentIndex(index)
        for tab in range(3):
            self._policies.setTabVisible(tab, tab == index)
        tabs = self._page.findChild(QTabWidget, "datasetValidationTabs")
        if tabs is not None:
            tabs.setCurrentIndex(min(index, 1))

    def accept_dataset(self, dataset: Any, mapping: Any) -> None:
        if self.busy or self._closed:
            raise RuntimeError("Wait for the current dataset operation to finish.")
        module = import_module("pharmvalidate.application.dataset_tools")
        command = module.DatasetToolCommand(dataset=dataset, mapping=mapping, action="audit")
        self._clear_results()
        self._dataset, self._mapping = command.dataset, command.mapping
        names = [column.name for column in dataset.columns]
        for field, combo in self._activity_columns.items():
            combo.clear()
            combo.addItem("Not mapped", None)
            for name in names:
                combo.addItem(name, name)
            index = combo.findData(field)
            if index >= 0:
                combo.setCurrentIndex(index)
        self._status.setText(
            f"{dataset.row_count} rows loaded with confirmed experimental classes."
        )
        self._run.setEnabled(True)

    def run(self) -> None:
        if self.busy or self._closed or self._dataset is None:
            return
        try:
            command = self._command()
        except Exception as error:
            self._status.setText(str(error))
            return
        self.busy = True
        self._invalidate_export()
        self._pending_command = command
        self._run.setEnabled(False)
        self._import.setEnabled(False)
        self._policies.setEnabled(False)
        self._status.setText("Calculating dataset evidence…")
        self._pool.submit(_execute, command).add_done_callback(self._finished)

    def _command(self) -> Any:
        module = import_module("pharmvalidate.application.dataset_tools")
        fields = {
            field: combo.currentData() or self._unmapped_field(field)
            for field, combo in self._activity_columns.items()
        }
        if self._action == "select_actives" and any(
            self._activity_columns[field].currentData() is None
            for field in ("activity_value", "assay_type")
        ):
            raise ValueError("Select source columns for activity value and assay type.")
        return module.DatasetToolCommand(
            dataset=self._dataset,
            mapping=self._mapping,
            action=self._action,
            expected_active_to_decoy_ratio=(self._ratio_min.value(), self._ratio_max.value()),
            active_policy={
                "assay_type_filter": self._assay.currentData(),
                "potency_cutoff": self._cutoff.value() if self._use_cutoff.isChecked() else None,
                "top_fraction": self._fraction.value() if self._use_fraction.isChecked() else None,
                "activity_value_field": fields["activity_value"],
                "activity_unit_field": fields["activity_unit"],
                "assay_type_field": fields["assay_type"],
                "activity_scale_field": fields["activity_scale"],
                "descriptor_subset": [
                    name for name, check in self._descriptor_checks.items() if check.isChecked()
                ],
                "diversity_count": (
                    self._diversity_count.value() if self._use_diversity.isChecked() else None
                ),
                "standard_scale": self._standard_scale.isChecked(),
                "unique_experimental_activity": self._unique_activity.isChecked(),
            },
            decoy_policy={name: spin.value() for name, spin in self._decoy_controls.items()},
        )

    def _finished(self, future: Future[Any]) -> None:
        try:
            result = future.result()
        except Exception as error:
            result = error
        try:
            self.completed.emit(result)
        except RuntimeError:
            pass  # The page was destroyed while its worker finished.

    def _complete(self, result: Any) -> None:
        if self._closed:
            return
        self.busy = False
        self._run.setEnabled(True)
        self._import.setEnabled(True)
        self._policies.setEnabled(True)
        if isinstance(result, Exception):
            self._status.setText(f"Dataset operation failed: {result}")
            return
        try:
            current_command = self._command()
        except ValueError:
            current_command = None
        if self._pending_command is None or self._pending_command != current_command:
            self._status.setText("Configuration changed; run again to obtain current results.")
            return
        if result.decoys is not None:
            accepted = self._page.show_results(result.decoys)
        else:
            accepted = self._page.show_dataset_audit(result.audit)
            if result.selection is not None:
                accepted = self._page.show_active_selection(result.selection) and accepted
        self._status.setText(
            "Dataset operation completed. Review the evidence and any warnings below."
            if accepted
            else "Dataset evidence could not be displayed."
        )
        if accepted:
            module = import_module("pharmvalidate.application.dataset_tools")
            self._snapshot = module.dataset_result_snapshot(self._pending_command, result)
            self._export.setEnabled(True)

    def _invalidate_export(self, *_args: Any) -> None:
        if self._snapshot is not None:
            self._status.setText("Input or configuration changed. Run again before exporting.")
        self._snapshot = None
        self._export.setEnabled(False)

    def _choose_export(self) -> None:
        if self._snapshot is None or self.busy or self._closed:
            return
        filename, selected = QFileDialog.getSaveFileName(
            self,
            "Export complete results",
            "dataset-results.json",
            "Complete JSON (*.json);;Excel workbook (*.xlsx);;CSV tables bundle (*.zip)",
        )
        if not filename:
            return
        destination = Path(filename)
        if not destination.suffix:
            suffix = ".xlsx" if "xlsx" in selected else ".zip" if "zip" in selected else ".json"
            destination = destination.with_suffix(suffix)
        try:
            module = import_module("pharmvalidate.application.result_exports")
            module.export_result(self._snapshot, destination)
            self._status.setText(f"Complete results exported to {destination}")
        except Exception as error:
            self._status.setText(f"Export failed: {error}")

    def shutdown(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _choose_source(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(
            self, "Import dataset", filter="Molecules / datasets (*.sdf *.mol2 *.csv *.xlsx)"
        )
        if not filename:
            return
        self._dataset = self._mapping = None
        self._run.setEnabled(False)
        self._clear_results()
        self._status.setText("Awaiting a confirmed mapping for the new dataset.")
        module = import_module("pharmvalidate.gui.spreadsheet_mapper")
        dialog = QDialog(self)
        dialog.setWindowTitle("Map dataset columns and confirm experimental classes")
        layout = QVBoxLayout(dialog)
        mapper = module.SpreadsheetMapper(
            parent=dialog, required_roles=("molecule_id", "structure", "experimental_class")
        )
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setWidget(mapper)
        layout.addWidget(scroll)
        mapper.validation_failed.connect(self._status.setText)
        mapper.mapping_confirmed.connect(lambda mapping: self._mapped(mapper, mapping, dialog))
        if mapper.load_source(filename):
            dialog.resize(850, 650)
            dialog.exec()
        dialog.deleteLater()

    def _unmapped_field(self, field: str) -> str:
        unavailable = "__unmapped_" + field
        names = {column.name for column in self._dataset.columns}
        while unavailable in names:
            unavailable = "_" + unavailable
        return unavailable

    def _clear_results(self) -> None:
        self._invalidate_export()
        for table in self._page.findChildren(QTableWidget):
            table.setRowCount(0)
        for name in (
            "datasetActiveCount",
            "datasetDecoyCount",
            "datasetClassRatio",
            "datasetDuplicateCount",
            "datasetConflictCount",
            "datasetMissingCount",
            "datasetIssueCount",
            "activeSelectionFunnel",
            "activeSelectionStages",
            "activeSelectionWarnings",
            "decoyAuditCounts",
            "decoyAuditStatus",
        ):
            label = self._page.findChild(QLabel, name)
            if label is not None:
                label.setText("No result for the current input.")

    def _mapped(self, mapper: Any, mapping: Any, dialog: QDialog) -> None:
        try:
            self.accept_dataset(mapper.preview, mapping)
        except Exception as error:
            self._status.setText(str(error))
            return
        dialog.accept()

    def _build_audit_policy(self) -> None:
        page = QWidget(self)
        form = QFormLayout(page)
        self._ratio_min = _spin(page, "datasetRatioMinimum", 0, 1000, 0.01)
        self._ratio_max = _spin(page, "datasetRatioMaximum", 0.01, 1000, 1.0)
        form.addRow("Minimum expected active/decoy ratio", self._ratio_min)
        form.addRow("Maximum expected active/decoy ratio", self._ratio_max)
        form.addRow(
            QLabel("Missing scores remain audit errors; no ranking scores are inferred.", page)
        )
        self._policies.addTab(page, "Dataset audit policy")

    def _build_selection_policy(self) -> None:
        page = QWidget(self)
        form = QFormLayout(page)
        self._activity_columns: dict[str, QComboBox] = {}
        for field, label in (
            ("activity_value", "Activity value column"),
            ("activity_unit", "Concentration unit column"),
            ("assay_type", "Assay type column"),
            ("activity_scale", "Scale column (optional)"),
        ):
            combo = QComboBox(page)
            combo.setObjectName(f"dataset_{field}Column")
            self._activity_columns[field] = combo
            form.addRow(label, combo)
        self._assay = QComboBox(page)
        self._assay.setObjectName("datasetAssayFilter")
        self._assay.addItem("Require a single source assay; reject mixed assays", None)
        for assay in ("Ki", "IC50", "EC50"):
            self._assay.addItem(assay, assay)
        form.addRow("Assay filter", self._assay)
        self._use_cutoff = QCheckBox("Apply minimum pActivity", page)
        self._cutoff = _spin(page, "datasetPotencyCutoff", -20, 30, 6)
        self._use_fraction = QCheckBox("Retain top fraction by potency", page)
        self._fraction = _spin(page, "datasetTopFraction", 0.01, 1, 1)
        form.addRow(self._use_cutoff, self._cutoff)
        form.addRow(self._use_fraction, self._fraction)
        self._use_cutoff.toggled.connect(
            lambda enabled: self._use_fraction.setChecked(False) if enabled else None
        )
        self._use_fraction.toggled.connect(
            lambda enabled: self._use_cutoff.setChecked(False) if enabled else None
        )
        self._build_diversity_policy(form, page)
        note = QLabel(
            "Uses experimental active labels. Concentrations require source units; an absent scale "
            "column means concentration. Explicit negative_log_molar values require no unit. "
            "Diversity uses the selected descriptors, not fingerprint similarity. "
            "No descriptor range filters are applied.",
            page,
        )
        note.setWordWrap(True)
        form.addRow(note)
        self._policies.addTab(page, "Active selection policy")

    def _build_diversity_policy(self, form: QFormLayout, page: QWidget) -> None:
        self._unique_activity = QCheckBox("Require unique experimental activity", page)
        self._unique_activity.setObjectName("datasetUniqueActivity")
        form.addRow(self._unique_activity)
        self._use_diversity = QCheckBox("Select a diverse subset (farthest-first)", page)
        self._use_diversity.setObjectName("datasetUseDiversity")
        self._diversity_count = QSpinBox(page)
        self._diversity_count.setObjectName("datasetDiversityCount")
        self._diversity_count.setRange(1, 1_000_000)
        self._diversity_count.setValue(100)
        form.addRow(self._use_diversity, self._diversity_count)
        self._standard_scale = QCheckBox("Standardize descriptor scales before diversity", page)
        self._standard_scale.setObjectName("datasetStandardScale")
        form.addRow(self._standard_scale)
        descriptors = import_module("pharmvalidate.chemistry.descriptors")
        self._descriptor_checks: dict[str, QCheckBox] = {}
        group = QGroupBox("Diversity descriptors (choose at least one)", page)
        layout = QGridLayout(group)
        for index, descriptor in enumerate(descriptors.DescriptorName):
            check = QCheckBox(descriptor.value.replace("_", " "), group)
            check.setObjectName("datasetDescriptor_" + descriptor.value)
            check.setToolTip(descriptors.DESCRIPTOR_DEFINITIONS[descriptor.value])
            layout.addWidget(check, index // 3, index % 3)
            self._descriptor_checks[descriptor.value] = check
        form.addRow(group)

    def _build_decoy_policy(self) -> None:
        page = QWidget(self)
        form = QFormLayout(page)
        self._decoy_controls = {}
        for name, label, maximum, default in (
            ("asmd_warning_threshold", "ASMD warning threshold", 100, 0.5),
            ("ks_warning_threshold", "KS warning threshold", 1, 0.3),
            ("high_similarity_warning_threshold", "Similarity warning threshold", 1, 0.9),
        ):
            spin = _spin(page, f"dataset_{name}", 0, maximum, default)
            self._decoy_controls[name] = spin
            form.addRow(label, spin)
        form.addRow(QLabel("Morgan fingerprints: radius 2, 2048 bits, chirality enabled.", page))
        self._policies.addTab(page, "Decoy audit policy")


def _spin(
    parent: QWidget, name: str, minimum: float, maximum: float, default: float
) -> QDoubleSpinBox:
    spin = QDoubleSpinBox(parent)
    spin.setObjectName(name)
    spin.setDecimals(3)
    spin.setRange(minimum, maximum)
    spin.setValue(default)
    return spin


def _execute(command: Any) -> Any:
    module = import_module("pharmvalidate.application.dataset_tools")
    return module.execute_dataset_tool(command)
