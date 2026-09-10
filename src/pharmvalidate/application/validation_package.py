"""One run's reports, lossless evidence and editable ROC in a no-clobber ZIP."""

import json
from datetime import UTC, datetime
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from pharmvalidate.domain.plots import ExportFormat, PlotPresetId, PlotType
from pharmvalidate.plotting.export import _publish, _sync_file, _validated_destination
from pharmvalidate.plotting.specs import get_plot_preset
from pharmvalidate.reports import WorkbookAnalysis
from pharmvalidate.version import __version__

from .plot_documents import PlotDocument, save_plot_document
from .plot_editor import (
    PlotApplicationService,
    PlotDataExportCommand,
    PlotExportCommand,
    PlotSource,
)
from .project_lifecycle import ReportExportCommand, ReportExportKind, ReportExportService
from .report_session import ReportEvidenceBinding


def export_validation_package(
    binding: ReportEvidenceBinding,
    destination: Path,
    plot_document: PlotDocument | None = None,
) -> Path:
    if not isinstance(binding, ReportEvidenceBinding):
        raise TypeError("A provenance-bound validation result is required.")
    inputs = binding.export_inputs()
    if inputs.report is inputs.workbook is inputs.methods is None:
        raise ValueError("No validated evidence is available for packaging.")
    path = _validated_destination(destination, frozenset({".zip"}))
    if path.exists():
        raise FileExistsError(f"Export destination already exists: {path}")
    document = _checked_plot(binding, plot_document)
    metadata = {
        "schema_version": 1,
        "software_version": __version__,
        "project_id": str(binding.project_id),
        "run_id": binding.run_id,
        "exported_at": datetime.now(UTC).isoformat(),
    }
    with TemporaryDirectory(prefix=".validation-package-", dir=path.parent) as directory:
        staging = Path(directory)
        files, unavailable = _reports(binding, staging)
        evidence = {
            **metadata,
            **{
                name: None if payload is None else payload.model_dump(mode="json")
                for name, payload in (
                    ("report", inputs.report),
                    ("workbook", inputs.workbook),
                    ("methods", inputs.methods),
                )
            },
        }
        files += (_write_json(staging / "evidence.json", evidence),)
        if document is None:
            unavailable = {**unavailable, "roc": "No validated ROC evidence is available."}
        else:
            files += _plot_files(document, staging)
        manifest = {
            **metadata,
            "files": {file.name: _file_metadata(file) for file in files},
            "unavailable": unavailable,
            "roc_style": (
                "unavailable"
                if document is None
                else "current_edited_document"
                if plot_document is not None
                else "publication_single_column_default"
            ),
            "scope": "Selected validation run only; standalone tool results export separately.",
            "report_style": "PDF/HTML retain their saved report style; ROC files use roc_style.",
        }
        files += (_write_json(staging / "manifest.json", manifest),)
        temporary = staging / "package.zip"
        with ZipFile(temporary, "w", compression=ZIP_DEFLATED) as archive:
            for file in files:
                archive.write(file, arcname=file.name)
        _sync_file(temporary)
        _validated_destination(path, frozenset({".zip"}))
        _publish(temporary, path, overwrite=False)
    return path


def _checked_plot(
    binding: ReportEvidenceBinding,
    supplied: PlotDocument | None,
) -> PlotDocument | None:
    workbook = None if binding.workbook is None else binding.workbook.payload
    roc = workbook.roc if isinstance(workbook, WorkbookAnalysis) else None
    if supplied is not None:
        if not isinstance(supplied, PlotDocument):
            raise TypeError("An editable PlotDocument is required.")
        if (
            supplied.source.plot_type is not PlotType.ROC
            or roc is None
            or supplied.source.payload != roc
        ):
            raise ValueError("Edited ROC evidence does not match the selected validation run.")
        return supplied
    if roc is None:
        return None
    return PlotDocument(
        PlotSource.roc(roc),
        get_plot_preset(PlotPresetId.PUBLICATION_SINGLE_COLUMN, PlotType.ROC),
    )


def _reports(
    binding: ReportEvidenceBinding, staging: Path
) -> tuple[tuple[Path, ...], dict[str, str]]:
    inputs = binding.export_inputs()
    service = ReportExportService(inputs)
    requested: tuple[tuple[ReportExportKind, str, object], ...] = (
        ("pdf", "report.pdf", inputs.report),
        ("html", "report.html", inputs.report),
        ("workbook", "validation.xlsx", inputs.workbook),
        ("methods", "methods.md", inputs.methods),
    )
    files: tuple[Path, ...] = ()
    unavailable: dict[str, str] = {}
    for kind, name, payload in requested:
        if payload is None:
            unavailable = {**unavailable, kind: "No validated payload is available."}
            continue
        files += (
            service.export(
                ReportExportCommand(
                    kind=kind,
                    destination=staging / name,
                    project_id=binding.project_id,
                    run_id=binding.run_id,
                )
            ),
        )
    return files, unavailable


def _plot_files(document: PlotDocument, staging: Path) -> tuple[Path, ...]:
    service = PlotApplicationService()
    files: tuple[Path, ...] = ()
    for format_ in (ExportFormat.PNG, ExportFormat.SVG):
        specification = document.specification.model_copy(update={"export_format": format_})
        files += (
            service.export_plot(
                PlotExportCommand(
                    document.source,
                    specification,
                    staging / f"roc.{format_.value}",
                )
            ).path,
        )
    return files + (
        service.export_plot_data(PlotDataExportCommand(document.source, staging / "roc.csv")).path,
        save_plot_document(document, staging / "roc.plot.json"),
    )


def _write_json(path: Path, payload: object) -> Path:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, allow_nan=False, indent=2)
    return path


def _file_metadata(path: Path) -> dict[str, str | int]:
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return {"bytes": path.stat().st_size, "sha256": digest}
