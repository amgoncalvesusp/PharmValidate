"""Standalone scaffold audit using confirmed mapping and a background worker."""

from concurrent.futures import Future, ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class ScaffoldAuditModule(QWidget):
    completed = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("scaffoldAuditModule")
        self.setAccessibleName("Parent-level scaffold audit")
        self._command: Any = None
        self._result: Any = None
        self.busy = False
        self._closed = False
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scaffold-audit")
        pool = self._pool
        self.destroyed.connect(lambda: pool.shutdown(wait=False, cancel_futures=True))
        self.completed.connect(self._complete)
        layout = QVBoxLayout(self)
        guidance = QLabel(
            "Use this module independently: import SDF/MOL2 or CSV/XLSX. "
            "Audit molecular families with Bemis-Murcko scaffolds. Map parent molecule ID, "
            "SMILES and confirmed active/decoy classes. Acyclic molecules remain separate; "
            "shared scaffolds alone do not prove data leakage or generalization. "
            "Table limit: 10,000 rows / 5 MB; molecular imports have additional safety limits. "
            "Repeated parent IDs are excluded for review.",
            self,
        )
        guidance.setWordWrap(True)
        layout.addWidget(guidance)
        self._import = QPushButton("1. Import SDF / MOL2 / CSV / XLSX…", self)
        self._import.setObjectName("scaffoldImportButton")
        self._import.clicked.connect(self._choose_source)
        layout.addWidget(self._import)
        self._run = QPushButton("Audit scaffolds", self)
        self._run.setObjectName("scaffoldRunButton")
        self._run.setEnabled(False)
        self._run.clicked.connect(self.run)
        layout.addWidget(self._run)
        self._status = QLabel("No mapped dataset loaded.", self)
        self._status.setObjectName("scaffoldStatus")
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        tabs = QTabWidget(self)
        self._parents = _table(
            self,
            "scaffoldParentsTable",
            ("Row", "Parent ID", "Class", "Status", "Scaffold SMILES", "Reason"),
        )
        self._groups = _table(
            self,
            "scaffoldGroupsTable",
            (
                "Scaffold SMILES",
                "Active parents",
                "Decoy parents",
                "Parents",
                "Fraction of cyclic parents",
                "Shared",
            ),
        )
        tabs.addTab(self._parents, "Every parent / exclusions")
        tabs.addTab(self._groups, "Scaffold composition")
        layout.addWidget(tabs)
        self._export = QPushButton("Export complete audit…", self)
        self._export.setObjectName("scaffoldExportButton")
        self._export.setEnabled(False)
        self._export.clicked.connect(self._choose_export)
        layout.addWidget(self._export)

    def accept_dataset(self, dataset: Any, mapping: Any) -> None:
        if self.busy or self._closed:
            raise RuntimeError("Wait for the current scaffold audit to finish.")
        module = import_module("pharmvalidate.application.scaffold_audit")
        command = module.ScaffoldAuditCommand(dataset=dataset, mapping=mapping)
        self._clear()
        self._command = command
        self._run.setEnabled(True)
        self._status.setText(f"{dataset.row_count} rows mapped. Ready to audit scaffolds.")

    def run(self) -> None:
        if self.busy or self._closed or self._command is None:
            return
        self._clear()
        self.busy = True
        self._run.setEnabled(False)
        self._import.setEnabled(False)
        self._status.setText("Calculating scaffold evidence…")
        self._pool.submit(_execute, self._command).add_done_callback(self._finished)

    def _finished(self, future: Future[Any]) -> None:
        try:
            result = future.result()
        except Exception as error:
            result = error
        try:
            self.completed.emit(result)
        except RuntimeError:
            pass  # The owning page was destroyed while calculation finished.

    def _complete(self, result: Any) -> None:
        if self._closed:
            return
        self.busy = False
        self._run.setEnabled(True)
        self._import.setEnabled(True)
        if isinstance(result, Exception):
            self._status.setText(f"Scaffold audit failed: {result}")
            return
        self._result = result
        _fill(
            self._parents,
            tuple(
                (
                    row.source_row_number,
                    row.molecule_id,
                    row.experimental_class,
                    row.status,
                    row.scaffold_smiles,
                    row.reason,
                )
                for row in result.rows
            ),
        )
        _fill(
            self._groups,
            tuple(
                (
                    group.scaffold_smiles,
                    len(group.active_ids),
                    len(group.decoy_ids),
                    group.parent_count,
                    group.fraction_of_cyclic_parents,
                    group.shared_between_classes,
                )
                for group in result.scaffolds
            ),
        )
        self._status.setText(
            f"{result.cyclic_count} cyclic parents; {result.acyclic_count} acyclic; "
            f"{result.excluded_count} excluded; {result.shared_scaffold_count} shared scaffolds. "
            "Review every parent and export the complete evidence."
        )
        self._export.setEnabled(True)

    def export_result(self, destination: Path) -> Path | None:
        try:
            if self._result is None or self.busy or self._closed:
                raise ValueError("Complete an audit before exporting.")
            module = import_module("pharmvalidate.application.result_exports")
            result = module.export_result(self._result.export_snapshot(), destination)
        except Exception as error:
            self._status.setText(f"Audit could not be exported: {error}")
            return None
        self._status.setText(f"Complete audit exported: {result}")
        return result

    def _choose_export(self) -> None:
        selected, _ = QFileDialog.getSaveFileName(
            self,
            "Export complete scaffold audit",
            "scaffold-audit.json",
            "JSON evidence (*.json);;Excel workbook (*.xlsx);;CSV bundle + JSON (*.zip)",
        )
        if selected:
            self.export_result(Path(selected))

    def _choose_source(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self, "Import molecules", filter="Molecules / datasets (*.sdf *.mol2 *.csv *.xlsx)"
        )
        if not selected:
            return
        self._clear()
        self._command = None
        self._run.setEnabled(False)
        self._status.setText("Awaiting confirmed parent ID, SMILES and class mapping.")
        module = import_module("pharmvalidate.gui.spreadsheet_mapper")
        dialog = QDialog(self)
        dialog.setWindowTitle("Confirm molecule mapping for scaffold audit")
        layout = QVBoxLayout(dialog)
        mapper = module.SpreadsheetMapper(
            parent=dialog,
            required_roles=("molecule_id", "structure", "experimental_class"),
            limits=module.PreviewLimits(max_rows=10_000, max_file_size_bytes=5_000_000),
        )
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setWidget(mapper)
        layout.addWidget(scroll)
        mapper.validation_failed.connect(self._status.setText)
        mapper.mapping_confirmed.connect(
            lambda mapping: self._mapped(mapper.preview, mapping, dialog)
        )
        if mapper.load_source(selected):
            dialog.resize(850, 650)
            dialog.exec()
        else:
            self._status.setText("Cannot import this dataset. Check format and input limits.")
        dialog.deleteLater()

    def _mapped(self, dataset: Any, mapping: Any, dialog: QDialog) -> None:
        try:
            self.accept_dataset(dataset, mapping)
        except Exception as error:
            self._status.setText(f"Mapping rejected: {error}")
            return
        dialog.accept()

    def _clear(self) -> None:
        self._result = None
        self._export.setEnabled(False)
        self._parents.setRowCount(0)
        self._groups.setRowCount(0)

    def shutdown(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False, cancel_futures=True)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self.shutdown()
        super().closeEvent(event)


def _execute(command: Any) -> Any:
    module = import_module("pharmvalidate.application.scaffold_audit")
    return module.execute_scaffold_audit(command)


def _table(parent: QWidget, name: str, headers: tuple[str, ...]) -> QTableWidget:
    table = QTableWidget(0, len(headers), parent)
    table.setObjectName(name)
    table.setAccessibleName("Scaffold audit " + name)
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    return table


def _fill(table: QTableWidget, rows: tuple[tuple[Any, ...], ...]) -> None:
    table.setRowCount(len(rows))
    for row_index, row in enumerate(rows):
        for column_index, value in enumerate(row):
            table.setItem(
                row_index, column_index, QTableWidgetItem("—" if value is None else str(value))
            )
