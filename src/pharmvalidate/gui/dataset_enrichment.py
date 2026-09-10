"""Optional metadata and explicit class controls shared by standalone modules."""

from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pharmvalidate.domain import DatasetClass, DatasetRecord

if TYPE_CHECKING:
    from .spreadsheet_mapper import SpreadsheetMapper, _SourceFingerprint


class DatasetEnrichment:
    def __init__(self, mapper: "SpreadsheetMapper") -> None:
        self.mapper = mapper
        self.fingerprints: tuple[_SourceFingerprint, ...] = ()
        self.group = QGroupBox("Optional: experimental metadata / dataset class", mapper)
        outer = QVBoxLayout(self.group)
        expand = QPushButton("Show metadata / class options", self.group)
        expand.setObjectName("datasetEnrichmentExpand")
        expand.setCheckable(True)
        outer.addWidget(expand)
        details = QWidget(self.group)
        details.setObjectName("datasetEnrichmentDetails")
        outer.addWidget(details)
        details.hide()
        expand.toggled.connect(details.setVisible)
        layout = QVBoxLayout(details)
        guidance = QLabel(
            "SDF/MOL2 provide structures, not measured activity or screening scores. "
            "Attach a CSV/XLSX table using exact molecule IDs when properties are missing. "
            "All rows must match; original values are preserved. For ROC, provide measured "
            "class and score plus result state (valid_score / no_hit / missing_failed) "
            "or hit status. Never infer these from molecular structure.",
            self.group,
        )
        guidance.setWordWrap(True)
        layout.addWidget(guidance)
        attach = QPushButton("Attach experimental metadata (CSV / XLSX)…", self.group)
        attach.setObjectName("datasetAttachMetadata")
        attach.clicked.connect(self.choose_metadata)
        layout.addWidget(attach)
        self.class_choice = QComboBox(self.group)
        self.class_choice.setObjectName("datasetWholeClass")
        self.class_choice.addItem("No whole-dataset class assignment", None)
        self.class_choice.addItem("All molecules are known actives", "active")
        self.class_choice.addItem("All molecules are decoys", "decoy")
        layout.addWidget(self.class_choice)
        self.class_confirmation = QCheckBox(
            "I confirm that EVERY molecule has this class, based on my study design", self.group
        )
        self.class_confirmation.setObjectName("datasetWholeClassConfirmed")
        self.class_choice.currentIndexChanged.connect(
            lambda _index: self.class_confirmation.setChecked(False)
        )
        layout.addWidget(self.class_confirmation)
        assign = QPushButton("Apply confirmed class to this dataset", self.group)
        assign.setObjectName("datasetApplyWholeClass")
        assign.clicked.connect(self._apply_class)
        layout.addWidget(assign)

    def reset(self) -> None:
        self.fingerprints = ()
        self.class_choice.setCurrentIndex(0)
        self.class_confirmation.setChecked(False)

    def sources_current(self) -> bool:
        from .spreadsheet_mapper import SpreadsheetMapperError, _fingerprint

        try:
            return all(
                _fingerprint(item.path, self.mapper._limits.max_file_size_bytes) == item
                for item in self.fingerprints
            )
        except SpreadsheetMapperError:
            return False

    def _load_metadata(self, path: Path) -> tuple[DatasetRecord, "_SourceFingerprint"]:
        from .spreadsheet_mapper import _fingerprint, _validate_loaded_preview

        before = _fingerprint(path, self.mapper._limits.max_file_size_bytes)
        data = self.mapper._preview_loader(
            path,
            sample_size=self.mapper._limits.sample_size,
            max_rows=self.mapper._limits.max_rows,
            max_file_size_bytes=self.mapper._limits.max_file_size_bytes,
            max_source_rows_scanned=self.mapper._limits.max_source_rows_scanned,
        )
        after = _fingerprint(path, self.mapper._limits.max_file_size_bytes)
        _validate_loaded_preview(data, before, after)
        return data, after

    def load_metadata(
        self,
        path: Path | str,
        *,
        source_id_column: str,
        metadata_id_column: str,
        expected_fingerprint: "_SourceFingerprint | None" = None,
    ) -> bool:
        from pharmvalidate.application.dataset_enrichment import join_metadata

        if self.mapper.preview is None:
            return self.mapper._reject("Load the molecular dataset before attaching metadata.")
        try:
            if not self.mapper._source_is_current():
                raise ValueError("The source file changed; reload it before attaching metadata.")
            metadata, fingerprint = self._load_metadata(Path(path))
            if expected_fingerprint is not None and fingerprint != expected_fingerprint:
                raise ValueError("Metadata changed while choosing IDs; select the file again.")
            enriched = join_metadata(
                self.mapper.preview,
                metadata,
                source_id_column=source_id_column,
                metadata_id_column=metadata_id_column,
            )
        except (OSError, ValueError) as error:
            return self.mapper._reject(str(error)[:300])
        self.fingerprints = (*self.fingerprints, fingerprint)
        self._replace(enriched)
        return True

    def assign_class(self, value: DatasetClass | str, *, confirmed: bool = False) -> bool:
        from pharmvalidate.application.dataset_enrichment import assign_dataset_class

        if self.mapper.preview is None:
            return self.mapper._reject("Load a dataset before assigning its class.")
        try:
            if not self.mapper._source_is_current():
                raise ValueError("A source file changed; reload before assigning a class.")
            enriched = assign_dataset_class(self.mapper.preview, value, confirmed=confirmed)
        except ValueError as error:
            return self.mapper._reject(str(error))
        self._replace(enriched)
        self.mapper.set_mapping("experimental_class", "pv_assigned_class")
        self.mapper.set_class_mapping_confirmed(True)
        return True

    def _replace(self, dataset: DatasetRecord) -> None:
        assert self.mapper._fingerprint is not None
        previous_columns = self.mapper._mapped_columns
        previous_aliases = self.mapper._class_aliases
        self.mapper._mapping = None
        self.mapper.set_class_mapping_confirmed(False)
        self.mapper._accept_preview(dataset, self.mapper._fingerprint)
        retained = {role: column for role, column in previous_columns.items() if column is not None}
        occupied = set(retained.values())
        self.mapper._mapped_columns = MappingProxyType(
            {
                role: retained.get(role, column if column not in occupied else None)
                for role, column in self.mapper._mapped_columns.items()
            }
        )
        self.mapper._class_aliases = (
            previous_aliases
            if self.mapper._mapped_columns["experimental_class"]
            == previous_columns["experimental_class"]
            else MappingProxyType({})
        )
        self.mapper._render_mapping_controls()

    def _apply_class(self) -> None:
        selected = self.class_choice.currentData()
        if selected is None:
            self.mapper._reject("Choose active or decoy explicitly before applying a class.")
            return
        self.assign_class(selected, confirmed=self.class_confirmation.isChecked())

    def choose_metadata(self) -> None:
        if self.mapper.preview is None:
            self.mapper._reject("Load the molecular dataset before attaching metadata.")
            return
        path, _filter = QFileDialog.getOpenFileName(
            self.mapper, "Select experimental metadata", "", "Metadata (*.csv *.xlsx)"
        )
        if not path:
            return
        try:
            metadata, preview_fingerprint = self._load_metadata(Path(path))
        except (OSError, ValueError) as error:
            self.mapper._reject(str(error)[:300])
            return
        dialog = QDialog(self.mapper)
        dialog.setWindowTitle("Match molecule IDs — no records will be dropped")
        form = QFormLayout(dialog)
        source_id, metadata_id = QComboBox(dialog), QComboBox(dialog)
        source_id.addItems([column.name for column in self.mapper.preview.columns])
        metadata_id.addItems([column.name for column in metadata.columns])
        form.addRow("Molecular dataset ID column", source_id)
        form.addRow("Metadata ID column", metadata_id)
        help_text = QLabel(
            "IDs must match exactly, uniquely and in both directions. Colliding metadata "
            "column names receive a metadata_ prefix. Select these columns in the mapper.",
            dialog,
        )
        help_text.setWordWrap(True)
        form.addRow(help_text)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, dialog
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        from .spreadsheet_mapper import _fingerprint

        try:
            if (
                _fingerprint(Path(path), self.mapper._limits.max_file_size_bytes)
                != preview_fingerprint
            ):
                self.mapper._reject("Metadata changed while choosing IDs; select the file again.")
                return
        except ValueError as error:
            self.mapper._reject(str(error))
            return
        self.load_metadata(
            path,
            source_id_column=source_id.currentText(),
            metadata_id_column=metadata_id.currentText(),
            expected_fingerprint=preview_fingerprint,
        )
