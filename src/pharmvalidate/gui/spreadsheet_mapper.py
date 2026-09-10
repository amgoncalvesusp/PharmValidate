from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QPersistentModelIndex,
    QSignalBlocker,
    Qt,
    Signal,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from pharmvalidate.domain import ColumnMapping, DatasetClass, DatasetRecord

from .dataset_enrichment import DatasetEnrichment
from .help_panels import HelpPanel, TemplateGenerator, module_help, write_template_no_replace


class DatasetPreviewLoader(Protocol):
    def __call__(self, path: Path, **options: object) -> DatasetRecord: ...


@dataclass(frozen=True, slots=True)
class PreviewLimits:
    sample_size: int = 5
    max_rows: int = 100_000
    max_file_size_bytes: int = 25_000_000
    max_source_rows_scanned: int = 250_000

    def __post_init__(self) -> None:
        values = (
            self.sample_size,
            self.max_rows,
            self.max_file_size_bytes,
            self.max_source_rows_scanned,
        )
        if any(isinstance(value, bool) or value < 1 for value in values):
            raise ValueError("Spreadsheet preview limits must be positive integers.")


@dataclass(frozen=True, slots=True)
class _SourceFingerprint:
    path: Path
    sha256: str
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int


@dataclass(frozen=True, slots=True)
class _RoleSpec:
    role: str
    label: str
    object_name: str


_ROLE_SPECS = (
    _RoleSpec("molecule_id", "Molecule ID", "spreadsheetMoleculeIdColumn"),
    _RoleSpec("microspecies_id", "Microspecies ID", "spreadsheetMicrospeciesIdColumn"),
    _RoleSpec("stereoisomer_id", "Stereoisomer ID", "spreadsheetStereoisomerIdColumn"),
    _RoleSpec("conformer_id", "Conformer ID", "spreadsheetConformerIdColumn"),
    _RoleSpec("experimental_class", "Experimental Class", "spreadsheetClassColumn"),
    _RoleSpec("score", "Score", "spreadsheetScoreColumn"),
    _RoleSpec("structure", "Structure", "spreadsheetStructureColumn"),
    _RoleSpec("hit_status", "Hit Status", "spreadsheetHitStatusColumn"),
    _RoleSpec("result_state", "Result State", "spreadsheetResultStateColumn"),
    _RoleSpec("score_direction", "Score Direction", "spreadsheetScoreDirectionColumn"),
)
_ROLE_NAMES = frozenset(spec.role for spec in _ROLE_SPECS)
_DEFAULT_REQUIRED_ROLES = ("molecule_id", "experimental_class", "score")
_INFERRED_ALIASES = MappingProxyType(
    {
        "molecule_id": ("moleculeid", "compound", "molecule", "identifier", "id"),
        "experimental_class": (
            "class",
            "knownactive",
            "experimentalclass",
            "activityclass",
            "label",
        ),
        "score": ("score", "fitvalue", "fitness", "rankingscore"),
        "structure": ("smiles", "structure"),
        "conformer_id": ("conformerid",),
        "result_state": ("resultstate",),
        "hit_status": ("hitstatus", "hit"),
        "score_direction": ("scoredirection",),
        "microspecies_id": ("microspeciesid",),
        "stereoisomer_id": ("stereoisomerid",),
    }
)


class SpreadsheetMapperError(ValueError):
    """A safe, user-actionable spreadsheet mapping error."""


class DatasetPreviewTableModel(QAbstractTableModel):
    def __init__(self, dataset: DatasetRecord | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._headers: tuple[str, ...] = ()
        self._rows: tuple[Mapping[str, object], ...] = ()
        self.replace(dataset)

    def replace(self, dataset: DatasetRecord | None) -> None:
        self.beginResetModel()
        self._headers = () if dataset is None else tuple(column.name for column in dataset.columns)
        self._rows = () if dataset is None else dataset.sample_rows
        self.endResetModel()

    def rowCount(  # noqa: N802
        self,
        parent: QModelIndex | QPersistentModelIndex = QModelIndex(),
    ) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(  # noqa: N802
        self,
        parent: QModelIndex | QPersistentModelIndex = QModelIndex(),
    ) -> int:
        return 0 if parent.isValid() else len(self._headers)

    def data(
        self,
        index: QModelIndex | QPersistentModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if not index.isValid() or role not in {
            Qt.ItemDataRole.DisplayRole,
            Qt.ItemDataRole.ToolTipRole,
        }:
            return None
        value = self._rows[index.row()][self._headers[index.column()]]
        return "" if value is None else str(value)

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation is Qt.Orientation.Horizontal and 0 <= section < len(self._headers):
            return self._headers[section]
        if orientation is Qt.Orientation.Vertical and 0 <= section < len(self._rows):
            return section + 1
        return None

    def flags(self, index: QModelIndex | QPersistentModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable


class SpreadsheetMapper(QWidget):
    preview_loaded = Signal(object)
    mapping_confirmed = Signal(object)
    validation_failed = Signal(str)
    template_download_requested = Signal(object)
    template_downloaded = Signal(object)

    def __init__(
        self,
        *,
        preview_loader: DatasetPreviewLoader | None = None,
        mapping_receiver: Callable[[ColumnMapping], None] | None = None,
        template_generator: TemplateGenerator | None = None,
        template_destination_provider: Callable[[], Path | str | None] | None = None,
        required_roles: tuple[str, ...] = _DEFAULT_REQUIRED_ROLES,
        limits: PreviewLimits | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("spreadsheetMapper")
        self.setAccessibleName("Spreadsheet column mapper")
        self._preview_loader = preview_loader or _default_preview_loader
        self._mapping_receiver = mapping_receiver
        self._template_generator = template_generator or _default_template_generator
        self._template_destination_provider = template_destination_provider
        self._required_roles = _validate_required_roles(required_roles)
        self._limits = limits or PreviewLimits()
        self._preview: DatasetRecord | None = None
        self._fingerprint: _SourceFingerprint | None = None
        self._mapping: ColumnMapping | None = None
        self._mapped_columns: Mapping[str, str | None] = _empty_mapping()
        self._class_aliases: Mapping[str, DatasetClass] = MappingProxyType({})
        self._combos: dict[str, QComboBox] = {}
        self._table_model = DatasetPreviewTableModel(parent=self)
        self._message = _message_label(self)
        self._class_confirmation = QCheckBox(
            "I confirm the meanings of the experimental classes",
            self,
        )
        self._enrichment = DatasetEnrichment(self)
        self._build_ui()

    @property
    def preview(self) -> DatasetRecord | None:
        return self._preview

    @property
    def mapping(self) -> ColumnMapping | None:
        return self._mapping

    def load_source(
        self,
        path: Path | str,
        *,
        sheet_name: str | None = None,
        header_row: int = 1,
    ) -> bool:
        source = Path(path)
        self._reset_preview()
        try:
            before = _fingerprint(source, self._limits.max_file_size_bytes)
            dataset = self._preview_loader(
                source,
                sheet_name=sheet_name,
                header_row=header_row,
                sample_size=self._limits.sample_size,
                max_rows=self._limits.max_rows,
                max_file_size_bytes=self._limits.max_file_size_bytes,
                max_source_rows_scanned=self._limits.max_source_rows_scanned,
            )
            after = _fingerprint(source, self._limits.max_file_size_bytes)
            _validate_loaded_preview(dataset, before, after)
        except Exception as error:
            return self._reject(_safe_import_message(error, source))
        self._accept_preview(dataset, after)
        return True

    def set_mapping(self, role: str, column: str | None) -> bool:
        try:
            normalized_role, normalized_column = self._validate_mapping_choice(role, column)
        except SpreadsheetMapperError as error:
            self._render_mapping_controls()
            return self._reject(str(error))
        updated = dict(self._mapped_columns)
        previous = updated[normalized_role]
        updated[normalized_role] = normalized_column
        self._mapped_columns = MappingProxyType(updated)
        self._mapping = None
        if normalized_role == "experimental_class" and previous != normalized_column:
            self._class_aliases = MappingProxyType({})
            self.set_class_mapping_confirmed(False)
        self._render_mapping_controls()
        self._clear_message()
        return True

    def load_metadata(
        self, path: Path | str, *, source_id_column: str, metadata_id_column: str
    ) -> bool:
        return self._enrichment.load_metadata(
            path, source_id_column=source_id_column, metadata_id_column=metadata_id_column
        )

    def assign_dataset_class(self, value: DatasetClass | str, *, confirmed: bool = False) -> bool:
        return self._enrichment.assign_class(value, confirmed=confirmed)

    def set_class_aliases(self, aliases: Mapping[str, DatasetClass | str]) -> None:
        if self._mapped_columns["experimental_class"] is None:
            raise SpreadsheetMapperError("Map the experimental Class column before its aliases.")
        normalized_aliases = {alias: DatasetClass(target) for alias, target in aliases.items()}
        candidate = ColumnMapping(
            molecule_id=self._mapped_columns["molecule_id"] or "__pending_molecule_id__",
            experimental_class=self._mapped_columns["experimental_class"],
            class_aliases=normalized_aliases,
            class_mapping_confirmed=False,
        )
        self._class_aliases = MappingProxyType(dict(candidate.class_aliases))
        self._mapping = None
        self.set_class_mapping_confirmed(False)

    def set_class_mapping_confirmed(self, confirmed: bool) -> None:
        if not isinstance(confirmed, bool):
            raise TypeError("Class mapping confirmation must be a boolean.")
        blocker = QSignalBlocker(self._class_confirmation)
        self._class_confirmation.setChecked(confirmed)
        del blocker
        self._mapping = None

    def confirm_mapping(self) -> bool:
        if self._preview is None or self._fingerprint is None:
            return self._reject("Preview a spreadsheet before confirming its column mapping.")
        if not self._source_is_current():
            self._reset_preview()
            return self._reject(
                "The source file changed after preview. Preview it again before confirming."
            )
        try:
            mapping = self._build_mapping()
        except (SpreadsheetMapperError, ValueError) as error:
            return self._reject(_safe_validation_message(error))
        if self._mapping_receiver is not None:
            try:
                self._mapping_receiver(mapping)
            except Exception:
                return self._reject("The application could not accept the confirmed mapping.")
        self._mapping = mapping
        self._clear_message()
        self.mapping_confirmed.emit(mapping)
        return True

    def download_template(self, output_path: Path | str) -> Path:
        destination = write_template_no_replace(
            _dataset_template_kind("roc_input"),
            output_path,
            self._template_generator,
        )
        self.template_downloaded.emit(destination)
        return destination

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        help_panel = HelpPanel(module_help("datasets.import"), self)
        help_panel.template_download_requested.connect(self._request_template_download)
        help_toggle = QPushButton("Show mapping help / example", self)
        help_toggle.setObjectName("spreadsheetToggleHelp")
        help_toggle.setCheckable(True)
        help_toggle.toggled.connect(help_panel.setVisible)
        help_panel.setVisible(False)
        layout.addWidget(help_toggle)
        layout.addWidget(help_panel)
        layout.addWidget(self._preview_group())
        layout.addWidget(self._enrichment.group)
        layout.addWidget(self._mapping_group())
        layout.addWidget(self._message)
        actions = QGridLayout()
        download = QPushButton("Download ROC input template", self)
        download.setObjectName("spreadsheetDownloadTemplateButton")
        download.setAccessibleName("Download spreadsheet mapping template")
        download.clicked.connect(self._request_template_download)
        confirm = QPushButton("Confirm mapping", self)
        confirm.setObjectName("spreadsheetConfirmMappingButton")
        confirm.setAccessibleName("Confirm spreadsheet column mapping")
        confirm.clicked.connect(self.confirm_mapping)
        actions.addWidget(download, 0, 0)
        actions.addWidget(confirm, 0, 1)
        layout.addLayout(actions)

    def _preview_group(self) -> QGroupBox:
        group = QGroupBox("Data preview", self)
        group.setObjectName("spreadsheetPreviewGroup")
        layout = QVBoxLayout(group)
        for object_name, accessible_name in (
            ("spreadsheetRowCount", "Spreadsheet row count"),
            ("spreadsheetInferredTypes", "Spreadsheet inferred types"),
            ("spreadsheetMissingValues", "Spreadsheet missing values"),
            ("spreadsheetDuplicateCandidates", "Spreadsheet duplicate candidates"),
            ("spreadsheetClasses", "Spreadsheet classes"),
            ("spreadsheetImportWarnings", "Spreadsheet import warnings"),
        ):
            label = QLabel(group)
            label.setObjectName(object_name)
            label.setAccessibleName(accessible_name)
            label.setWordWrap(True)
            layout.addWidget(label)
        table = QTableView(group)
        table.setObjectName("spreadsheetPreviewTable")
        table.setAccessibleName("Spreadsheet sample rows")
        table.setModel(self._table_model)
        table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        layout.addWidget(table)
        return group

    def _mapping_group(self) -> QGroupBox:
        group = QGroupBox("Column mapping", self)
        group.setObjectName("spreadsheetMappingGroup")
        layout = QGridLayout(group)
        for row, spec in enumerate(_ROLE_SPECS):
            label = QLabel(spec.label, group)
            combo = QComboBox(group)
            combo.setObjectName(spec.object_name)
            combo.setAccessibleName(f"Source column for {spec.label}")
            combo.addItem("Not mapped", None)
            combo.currentIndexChanged.connect(
                lambda _index=-1, role=spec.role, control=combo: self.set_mapping(
                    role, control.currentData()
                )
            )
            label.setBuddy(combo)
            self._combos[spec.role] = combo
            layout.addWidget(label, row, 0)
            layout.addWidget(combo, row, 1)
        self._class_confirmation.setObjectName("spreadsheetClassMappingConfirmed")
        self._class_confirmation.setAccessibleName("Confirm experimental class meanings")
        self._class_confirmation.toggled.connect(self.set_class_mapping_confirmed)
        layout.addWidget(self._class_confirmation, len(_ROLE_SPECS), 0, 1, 2)
        return group

    def _validate_mapping_choice(self, role: str, column: str | None) -> tuple[str, str | None]:
        if role not in _ROLE_NAMES:
            raise SpreadsheetMapperError(f"Unknown canonical column role {role!r}.")
        if self._preview is None:
            raise SpreadsheetMapperError("Preview a spreadsheet before mapping columns.")
        if column is not None:
            available = {item.name for item in self._preview.columns}
            if column not in available:
                raise SpreadsheetMapperError(f"Source column {column!r} was not found.")
            reused = next(
                (
                    existing_role
                    for existing_role, existing in self._mapped_columns.items()
                    if existing_role != role and existing == column
                ),
                None,
            )
            if reused is not None:
                raise SpreadsheetMapperError(
                    f"Source column {column!r} cannot be assigned to multiple roles."
                )
        return role, column

    def _build_mapping(self) -> ColumnMapping:
        missing = tuple(role for role in self._required_roles if self._mapped_columns[role] is None)
        if "experimental_class" in missing:
            raise SpreadsheetMapperError(
                "Class is the experimental active or decoy role. Map that column and confirm "
                "its meanings; attach experimental metadata or explicitly assign the whole "
                "dataset class. Download the ROC input template for an example."
            )
        if "score" in missing:
            raise SpreadsheetMapperError(
                "Map the measured Score column. SDF/MOL2 structures do not imply scores; "
                "attach CSV/XLSX metadata with score and result state or hit status."
            )
        if missing:
            labels = ", ".join(_role_label(role) for role in missing)
            raise SpreadsheetMapperError(f"Map the required columns before confirming: {labels}.")
        class_column = self._mapped_columns["experimental_class"]
        confirmed = self._class_confirmation.isChecked()
        if class_column is not None and not confirmed:
            raise SpreadsheetMapperError(
                "Confirm the experimental Class meanings before accepting this mapping."
            )
        values = {
            role: column
            for role, column in self._mapped_columns.items()
            if column is not None and role != "molecule_id"
        }
        return ColumnMapping(
            molecule_id=self._mapped_columns["molecule_id"] or "",
            **values,
            class_aliases=self._class_aliases,
            class_mapping_confirmed=confirmed,
        )

    def _source_is_current(self) -> bool:
        assert self._fingerprint is not None
        try:
            current = _fingerprint(
                self._fingerprint.path,
                self._limits.max_file_size_bytes,
            )
        except SpreadsheetMapperError:
            return False
        return current == self._fingerprint and self._enrichment.sources_current()

    def _accept_preview(self, dataset: DatasetRecord, fingerprint: _SourceFingerprint) -> None:
        self._preview = dataset
        self._fingerprint = fingerprint
        self._mapped_columns = _infer_mappings(dataset)
        self._table_model.replace(dataset)
        self._populate_combos(dataset)
        self._render_preview(dataset)
        self._render_mapping_controls()
        self._clear_message()
        self.preview_loaded.emit(dataset)

    def _reset_preview(self) -> None:
        self._enrichment.reset()
        self._preview = None
        self._fingerprint = None
        self._mapping = None
        self._mapped_columns = _empty_mapping()
        self._class_aliases = MappingProxyType({})
        self.set_class_mapping_confirmed(False)
        self._table_model.replace(None)
        self._populate_combos(None)
        self._render_preview(None)

    def _populate_combos(self, dataset: DatasetRecord | None) -> None:
        columns = () if dataset is None else tuple(item.name for item in dataset.columns)
        for combo in self._combos.values():
            blocker = QSignalBlocker(combo)
            combo.clear()
            combo.addItem("Not mapped", None)
            for column in columns:
                combo.addItem(column, column)
            del blocker

    def _render_mapping_controls(self) -> None:
        for role, combo in self._combos.items():
            value = self._mapped_columns[role]
            index = combo.findData(value)
            blocker = QSignalBlocker(combo)
            combo.setCurrentIndex(max(0, index))
            del blocker

    def _render_preview(self, dataset: DatasetRecord | None) -> None:
        labels = {
            name: self.findChild(QLabel, name)
            for name in (
                "spreadsheetRowCount",
                "spreadsheetInferredTypes",
                "spreadsheetMissingValues",
                "spreadsheetDuplicateCandidates",
                "spreadsheetClasses",
                "spreadsheetImportWarnings",
            )
        }
        values = _preview_text(dataset)
        for name, label in labels.items():
            assert label is not None
            label.setText(values[name])

    def _request_template_download(self, _requested_kind: object | None = None) -> None:
        kind = _dataset_template_kind("roc_input")
        if self._template_destination_provider is None:
            self.template_download_requested.emit(kind)
            return
        destination = self._template_destination_provider()
        if destination is None:
            return
        try:
            self.download_template(destination)
        except (OSError, ValueError) as error:
            self._reject(_safe_template_message(error))

    def _reject(self, message: str) -> bool:
        self._message.setText(message)
        self._message.show()
        self.validation_failed.emit(message)
        return False

    def _clear_message(self) -> None:
        self._message.clear()
        self._message.hide()


def _default_preview_loader(path: Path, **options: object) -> DatasetRecord:
    datasets = import_module("pharmvalidate.datasets")
    return datasets.preview_dataset(path, **options)


def _default_template_generator(kind: object, output_path: Path) -> Path:
    templates = import_module("pharmvalidate.datasets.templates")
    return templates.generate_dataset_template(kind, output_path)


def _dataset_template_kind(value: str) -> object:
    templates = import_module("pharmvalidate.datasets.templates")
    return templates.DatasetTemplateKind(value)


def _validate_required_roles(roles: tuple[str, ...]) -> tuple[str, ...]:
    if not roles or len(set(roles)) != len(roles):
        raise ValueError("Required spreadsheet roles must be unique and nonempty.")
    unknown = tuple(role for role in roles if role not in _ROLE_NAMES)
    if unknown:
        raise ValueError(f"Unknown required spreadsheet role: {unknown[0]!r}.")
    if "molecule_id" not in roles:
        raise ValueError("Molecule ID must be a required spreadsheet role.")
    return roles


def _empty_mapping() -> Mapping[str, str | None]:
    return MappingProxyType({spec.role: None for spec in _ROLE_SPECS})


def _normalized_header(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _infer_mappings(dataset: DatasetRecord) -> Mapping[str, str | None]:
    columns = tuple(item.name for item in dataset.columns)
    selected: dict[str, str | None] = {spec.role: None for spec in _ROLE_SPECS}
    used: set[str] = set()
    for spec in _ROLE_SPECS:
        aliases = _INFERRED_ALIASES[spec.role]
        matches = tuple(
            column
            for column in columns
            if _normalized_header(column) in aliases and column not in used
        )
        if len(matches) == 1:
            selected[spec.role] = matches[0]
            used.add(matches[0])
    return MappingProxyType(selected)


def _fingerprint(path: Path, max_bytes: int) -> _SourceFingerprint:
    requested = path if path.is_absolute() else path.absolute()
    safe_parent = _require_safe_directory_chain(requested.parent)
    safe_path = safe_parent / requested.name
    if safe_path.is_symlink():
        raise SpreadsheetMapperError("The selected spreadsheet must not be a symbolic link.")
    try:
        resolved = safe_path.resolve(strict=True)
        before = safe_path.stat(follow_symlinks=False)
        _require_regular_source(before, max_bytes)
        digest = hashlib.sha256()
        with safe_path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            _require_regular_source(opened, max_bytes)
            if not os.path.samestat(before, opened):
                raise SpreadsheetMapperError("The selected spreadsheet changed while opening.")
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
            after = os.fstat(handle.fileno())
        if _stat_signature(opened) != _stat_signature(after):
            raise SpreadsheetMapperError("The selected spreadsheet changed while reading.")
    except SpreadsheetMapperError:
        raise
    except OSError as exc:
        raise SpreadsheetMapperError("The selected spreadsheet is not a readable file.") from exc
    return _SourceFingerprint(
        path=resolved,
        sha256=digest.hexdigest(),
        device=after.st_dev,
        inode=after.st_ino,
        size=after.st_size,
        modified_ns=after.st_mtime_ns,
        changed_ns=after.st_ctime_ns,
    )


def _require_safe_directory_chain(directory: Path) -> Path:
    parent = directory if directory.is_absolute() else directory.absolute()
    try:
        for candidate in (parent, *parent.parents):
            metadata = candidate.stat(follow_symlinks=False)
            attributes = getattr(metadata, "st_file_attributes", 0)
            reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            if candidate.is_symlink() or (reparse and attributes & reparse):
                raise SpreadsheetMapperError(
                    "The selected spreadsheet path contains a symlink or reparse point."
                )
            if not stat.S_ISDIR(metadata.st_mode):
                raise SpreadsheetMapperError(
                    "The selected spreadsheet path contains a non-directory parent."
                )
    except SpreadsheetMapperError:
        raise
    except OSError as exc:
        raise SpreadsheetMapperError("The selected spreadsheet is not a readable file.") from exc
    return parent


def _require_regular_source(metadata: os.stat_result, max_bytes: int) -> None:
    attributes = getattr(metadata, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if attributes & reparse_flag:
        raise SpreadsheetMapperError("The selected spreadsheet must not be a reparse point.")
    if not stat.S_ISREG(metadata.st_mode):
        raise SpreadsheetMapperError("The selected spreadsheet must be a regular file.")
    if metadata.st_size > max_bytes:
        raise SpreadsheetMapperError(
            f"The selected spreadsheet exceeds the {max_bytes}-byte preview limit."
        )


def _stat_signature(metadata: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_size,
        metadata.st_mtime_ns,
        metadata.st_ctime_ns,
    )


def _validate_loaded_preview(
    dataset: object,
    before: _SourceFingerprint,
    after: _SourceFingerprint,
) -> None:
    if not isinstance(dataset, DatasetRecord):
        raise SpreadsheetMapperError("The preview service returned an invalid dataset record.")
    if before != after or dataset.source_sha256 != after.sha256:
        raise SpreadsheetMapperError("The selected spreadsheet changed during preview.")
    try:
        preview_path = Path(dataset.source_path).resolve(strict=True)
    except OSError as exc:
        raise SpreadsheetMapperError("The preview source is no longer available.") from exc
    if preview_path != after.path:
        raise SpreadsheetMapperError("The preview service returned a different source file.")


def _safe_import_message(error: Exception, source: Path) -> str:
    if isinstance(error, SpreadsheetMapperError):
        return str(error)
    datasets = import_module("pharmvalidate.datasets")
    if isinstance(error, datasets.DatasetImportError):
        text = " ".join(str(error).split())
        for candidate in {str(source), str(source.resolve(strict=False))}:
            text = text.replace(candidate, "the selected file")
        return text[:300] or "The selected spreadsheet could not be previewed."
    return "The selected spreadsheet could not be previewed."


def _safe_validation_message(error: Exception) -> str:
    if isinstance(error, SpreadsheetMapperError):
        return str(error)
    return "The selected column mapping is invalid. Review the assigned roles."


def _safe_template_message(error: Exception) -> str:
    if isinstance(error, FileExistsError | SpreadsheetMapperError):
        return " ".join(str(error).split())[:300]
    return "The template could not be written to the selected destination."


def _preview_text(dataset: DatasetRecord | None) -> dict[str, str]:
    if dataset is None:
        return {
            "spreadsheetRowCount": "Rows: not previewed",
            "spreadsheetInferredTypes": "Inferred types: not previewed",
            "spreadsheetMissingValues": "Missing values: not previewed",
            "spreadsheetDuplicateCandidates": "Duplicate candidates: not previewed",
            "spreadsheetClasses": "Classes: not previewed",
            "spreadsheetImportWarnings": "Import warnings: not previewed",
        }
    types = ", ".join(f"{column.name}: {column.inferred_type}" for column in dataset.columns)
    missing = ", ".join(f"{name}: {count}" for name, count in dataset.missing_counts.items())
    duplicates = ", ".join(dataset.duplicate_candidate_ids) or "None"
    classes = ", ".join(dataset.unique_class_values) or "None detected"
    warnings = _preview_warnings(dataset)
    return {
        "spreadsheetRowCount": f"Rows: {dataset.row_count}",
        "spreadsheetInferredTypes": f"Inferred types: {types}",
        "spreadsheetMissingValues": f"Missing values: {missing}",
        "spreadsheetDuplicateCandidates": f"Duplicate candidates: {duplicates}",
        "spreadsheetClasses": f"Classes: {classes}",
        "spreadsheetImportWarnings": "Import warnings: " + ("; ".join(warnings) or "None"),
    }


def _preview_warnings(dataset: DatasetRecord) -> tuple[str, ...]:
    warnings: list[str] = []
    missing_total = sum(dataset.missing_counts.values())
    if missing_total:
        warnings.append(f"{missing_total} missing cell(s)")
    if dataset.duplicate_candidate_ids:
        warnings.append(f"{len(dataset.duplicate_candidate_ids)} duplicate candidate ID(s)")
    if not dataset.unique_class_values:
        warnings.append("no experimental Class values were inferred")
    return tuple(warnings)


def _role_label(role: str) -> str:
    return next(spec.label for spec in _ROLE_SPECS if spec.role == role)


def _message_label(parent: QWidget) -> QLabel:
    label = QLabel(parent)
    label.setObjectName("spreadsheetValidationMessage")
    label.setAccessibleName("Spreadsheet mapping validation message")
    label.setWordWrap(True)
    label.hide()
    return label


__all__ = [
    "DatasetPreviewLoader",
    "DatasetPreviewTableModel",
    "PreviewLimits",
    "SpreadsheetMapper",
    "SpreadsheetMapperError",
    "TemplateGenerator",
]
