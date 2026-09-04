from __future__ import annotations

import os
import stat
import tempfile
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, cast

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QGroupBox, QLabel, QPushButton, QVBoxLayout, QWidget

_RESERVED_WINDOWS_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


class TemplateGenerator(Protocol):
    def __call__(self, kind: object, output_path: Path) -> Path: ...


@dataclass(frozen=True, slots=True)
class ModuleHelpContent:
    module_id: str
    what_it_does: str
    required_input: tuple[str, ...]
    optional_input: tuple[str, ...]
    example: str
    download_template: str | None
    expected_output: tuple[str, ...]
    common_problems: tuple[str, ...]

    def __post_init__(self) -> None:
        text_fields = (self.module_id, self.what_it_does, self.example)
        sequence_fields = (
            self.required_input,
            self.optional_input,
            self.expected_output,
            self.common_problems,
        )
        if any(not value.strip() for value in text_fields):
            raise ValueError("Help text fields must not be blank.")
        if any(
            not values or any(not item.strip() for item in values) for values in sequence_fields
        ):
            raise ValueError("Every help section must contain nonblank guidance.")


def _help(
    module_id: str,
    what: str,
    required: tuple[str, ...],
    optional: tuple[str, ...],
    example: str,
    template: str | None,
    output: tuple[str, ...],
    problems: tuple[str, ...],
) -> ModuleHelpContent:
    return ModuleHelpContent(
        module_id=module_id,
        what_it_does=what,
        required_input=required,
        optional_input=optional,
        example=example,
        download_template=template,
        expected_output=output,
        common_problems=problems,
    )


MODULE_HELP = MappingProxyType(
    {
        "chemistry.convert": _help(
            "chemistry.convert",
            "Converts supported molecular files into auditable molecular records.",
            ("A supported molecular structure file",),
            ("A curated bond-order template for ambiguous PDB inputs",),
            "Select an SDF file and review every per-molecule conversion outcome.",
            None,
            ("Prepared molecular records with provenance",),
            ("Unsupported format", "Ambiguous or missing bond orders"),
        ),
        "chemistry.conformers": _help(
            "chemistry.conformers",
            "Generates reproducible three-dimensional conformer ensembles.",
            ("Prepared molecular records",),
            ("Seed and conformer-generation settings",),
            "Generate a seeded ensemble and inspect failures before continuing.",
            None,
            ("Conformer ensembles and generation provenance",),
            ("Embedding failure", "No valid conformer for a molecule"),
        ),
        "datasets.import": _help(
            "datasets.import",
            "Previews a spreadsheet and maps its columns to canonical validation roles.",
            ("Molecule ID", "Experimental Class", "Score"),
            ("Class aliases and worksheet/header selection",),
            "Map Compound, Known active, and Fit value to ID, Class, and Score.",
            "roc_input",
            ("A confirmed immutable ColumnMapping", "A read-only dataset preview"),
            ("Missing Class column", "Reused columns", "Unconfirmed class meanings"),
        ),
        "datasets.active_selection": _help(
            "datasets.active_selection",
            "Selects actives from experimental measurements using an explicit rule.",
            ("Molecule ID", "Activity value", "Activity unit"),
            ("Structure and assay metadata",),
            "Select compounds at or beyond a documented activity threshold.",
            "activity_dataset",
            ("Selected active set and threshold provenance",),
            ("Unknown activity unit", "Ambiguous threshold direction"),
        ),
        "datasets.audit": _help(
            "datasets.audit",
            "Audits active/decoy datasets for identity, structure, and class problems.",
            ("Molecule ID", "Structure", "Class"),
            ("Source-active relationship",),
            "Import actives and decoys, then resolve every blocking audit issue.",
            "actives_decoys",
            ("Audited rows and structured issues",),
            ("Duplicate structure", "Conflicting class", "Invalid structure"),
        ),
        "pharmacophore.import": _help(
            "pharmacophore.import",
            "Imports pharmacophore search results without inventing missing scores.",
            ("Molecule ID", "Score", "Result State"),
            ("Conformer ID and result evidence",),
            "Use no_hit only for an explicit completed no-hit result.",
            "pharmacophore_results",
            ("Canonical pharmacophore observations with provenance",),
            ("Missing result state", "Score inconsistent with result state"),
        ),
        "validation.roc": _help(
            "validation.roc",
            "Computes validation metrics from ranked, binary-class observations.",
            ("Molecule ID", "Experimental Class", "Score"),
            ("Score direction and confidence settings",),
            "Validate a ranked active/decoy table after confirming class meanings.",
            "roc_input",
            ("ROC and precision-recall metrics with uncertainty",),
            ("Only one class present", "Unknown score direction"),
        ),
        "reporting.figures": _help(
            "reporting.figures",
            "Builds publication-ready figures from completed validation results.",
            ("Completed validation result",),
            ("Labels, size, and export format",),
            "Preview a ROC figure before exporting it.",
            None,
            ("Versioned figure artifacts",),
            ("Incomplete validation", "Unreadable labels at export size"),
        ),
        "reporting.report": _help(
            "reporting.report",
            "Assembles an evidence-linked scientific validation report.",
            ("Validation results and provenance",),
            ("Selected figures and interpretation notes",),
            "Generate HTML first, review it, then create the PDF artifact.",
            None,
            ("HTML and PDF report artifacts",),
            ("Missing evidence", "Unavailable PDF renderer"),
        ),
    }
)


class HelpPanel(QGroupBox):
    template_download_requested = Signal(object)

    def __init__(self, content: ModuleHelpContent, parent: QWidget | None = None) -> None:
        super().__init__("Help", parent)
        self.setObjectName("moduleHelpPanel")
        self.setAccessibleName(f"Help for {content.module_id}")
        self._content = content
        layout = QVBoxLayout(self)
        _add_section(layout, "What it does", content.what_it_does, "moduleHelpWhatItDoes")
        _add_section(
            layout,
            "Required input",
            _items(content.required_input),
            "moduleHelpRequiredInput",
        )
        _add_section(
            layout,
            "Optional input",
            _items(content.optional_input),
            "moduleHelpOptionalInput",
        )
        _add_section(layout, "Example", content.example, "moduleHelpExample")
        self._download = QPushButton("Download template", self)
        self._download.setObjectName("moduleHelpDownloadTemplateButton")
        self._download.setAccessibleName("Download module input template")
        self._download.setEnabled(content.download_template is not None)
        self._download.clicked.connect(self._request_template)
        layout.addWidget(self._download)
        _add_section(
            layout,
            "Expected output",
            _items(content.expected_output),
            "moduleHelpExpectedOutput",
        )
        _add_section(
            layout,
            "Common problems",
            _items(content.common_problems),
            "moduleHelpCommonProblems",
        )

    @property
    def content(self) -> ModuleHelpContent:
        return self._content

    def _request_template(self) -> None:
        if self._content.download_template is None:
            return
        templates = import_module("pharmvalidate.datasets.templates")
        template_kind = templates.DatasetTemplateKind(self._content.download_template)
        self.template_download_requested.emit(template_kind)


def _add_section(layout: QVBoxLayout, title: str, text: str, object_name: str) -> None:
    label = QLabel(f"{title}:\n{text}")
    label.setObjectName(object_name)
    label.setAccessibleName(title)
    label.setWordWrap(True)
    layout.addWidget(label)


def _items(values: tuple[str, ...]) -> str:
    return "\n".join(f"• {value}" for value in values)


def module_help(module_id: str) -> ModuleHelpContent:
    try:
        return cast(ModuleHelpContent, MODULE_HELP[module_id])
    except KeyError as exc:
        raise ValueError(f"Unknown help module {module_id!r}.") from exc


def write_template_no_replace(
    kind: object,
    output_path: Path | str,
    generator: TemplateGenerator,
) -> Path:
    destination = _validated_template_destination(Path(output_path))
    temporary, identity = _owned_temporary_file(destination.parent)
    try:
        generated = Path(generator(kind, temporary))
        _validate_generated_template(generated, temporary, identity)
        os.link(temporary, destination)
    except FileExistsError as exc:
        raise FileExistsError(f"Template destination already exists: {destination}") from exc
    finally:
        _remove_owned_file(temporary, identity)
    return destination


def _validated_template_destination(path: Path) -> Path:
    if path.suffix.casefold() != ".xlsx":
        raise ValueError("Template destination must use the .xlsx suffix.")
    unsafe = not path.name or path.name != path.name.strip()
    if unsafe or any(ord(character) < 32 for character in path.name):
        raise ValueError("Template destination has an unsafe filename.")
    stem = path.stem.rstrip(". ").upper()
    if stem in _RESERVED_WINDOWS_NAMES or path.name.endswith((".", " ")):
        raise ValueError("Template destination has a reserved filename.")
    parent = _require_safe_directory_chain(path.parent)
    destination = parent / path.name
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Template destination already exists: {destination}")
    return destination


def _require_safe_directory_chain(directory: Path) -> Path:
    parent = directory if directory.is_absolute() else directory.absolute()
    try:
        for candidate in (parent, *parent.parents):
            metadata = candidate.stat(follow_symlinks=False)
            attributes = getattr(metadata, "st_file_attributes", 0)
            reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            if candidate.is_symlink() or (reparse and attributes & reparse):
                raise ValueError("Template destination path contains a symlink or reparse point.")
            if not stat.S_ISDIR(metadata.st_mode):
                raise ValueError("Template destination path contains a non-directory parent.")
    except OSError as exc:
        raise ValueError("Template destination parent is unavailable.") from exc
    return parent


def _owned_temporary_file(parent: Path) -> tuple[Path, tuple[int, int]]:
    descriptor, raw_path = tempfile.mkstemp(
        prefix=".pharmvalidate-template-",
        suffix=".xlsx",
        dir=parent,
    )
    try:
        metadata = os.fstat(descriptor)
        return Path(raw_path), (metadata.st_dev, metadata.st_ino)
    finally:
        os.close(descriptor)


def _validate_generated_template(
    generated: Path,
    expected: Path,
    identity: tuple[int, int],
) -> None:
    if generated.resolve(strict=True) != expected.resolve(strict=True):
        raise ValueError("The template service returned an unexpected output path.")
    metadata = expected.stat(follow_symlinks=False)
    if (metadata.st_dev, metadata.st_ino) != identity or not stat.S_ISREG(metadata.st_mode):
        raise ValueError("The generated template output changed unexpectedly.")


def _remove_owned_file(path: Path, identity: tuple[int, int]) -> None:
    try:
        metadata = path.stat(follow_symlinks=False)
        if (metadata.st_dev, metadata.st_ino) == identity and not path.is_symlink():
            path.unlink()
    except OSError:
        pass


__all__ = [
    "HelpPanel",
    "MODULE_HELP",
    "ModuleHelpContent",
    "TemplateGenerator",
    "module_help",
    "write_template_no_replace",
]
