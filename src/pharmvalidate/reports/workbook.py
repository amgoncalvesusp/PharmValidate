from __future__ import annotations

import json
import math
import os
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel, model_validator

from pharmvalidate.domain.datasets import DatasetAuditResult
from pharmvalidate.domain.provenance import ProvenanceRecord
from pharmvalidate.domain.validation import (
    RevalidatedFrozenModel,
    RocResult,
    ThresholdResult,
    ValidationInput,
    ValidationWarning,
)
from pharmvalidate.domain.warnings import ScientificWarning
from pharmvalidate.projects.audit_log import AuditEntry
from pharmvalidate.projects.bundle_io import fsync_directory
from pharmvalidate.projects.schema import ProjectManifest, validate_relative_locator
from pharmvalidate.validation.bootstrap import BootstrapMetricsResult
from pharmvalidate.validation.enrichment import EnrichmentResult
from pharmvalidate.validation.pr import PrResult

MAX_ROWS_PER_SHEET = 100_000
MAX_TOTAL_CELLS = 1_000_000
MAX_TEXT_LENGTH = 32_000
_HEADER_FILL = PatternFill(fill_type="solid", fgColor="1F4E78")
_HEADER_FONT = Font(color="FFFFFF", bold=True)
_FLOAT_FORMAT = "0.000000"
_INTEGER_FORMAT = "0"


class WorkbookExportError(RuntimeError):
    pass


class WorkbookAnalysis(RevalidatedFrozenModel):
    project: ProjectManifest
    validation_input: ValidationInput
    dataset_qc: DatasetAuditResult | None = None
    roc: RocResult | None = None
    pr: PrResult | None = None
    thresholds: tuple[ThresholdResult, ...] = ()
    enrichment: EnrichmentResult | None = None
    bootstrap: BootstrapMetricsResult | None = None
    scientific_warnings: tuple[ScientificWarning, ...] = ()
    validation_warnings: tuple[ValidationWarning, ...] = ()
    provenance_records: tuple[ProvenanceRecord, ...] = ()
    audit_entries: tuple[AuditEntry, ...] = ()

    @model_validator(mode="after")
    def _require_coherent_evidence(self) -> WorkbookAnalysis:
        expected_input = self.validation_input
        inputs = tuple(
            result.input_data
            for result in (self.roc, self.pr, self.enrichment, self.bootstrap)
            if result is not None
        )
        if any(item != expected_input for item in inputs):
            raise ValueError("All analysis results must reference validation_input exactly.")
        if self.thresholds and self.roc is None:
            raise ValueError("Threshold results require the exported ROC result.")
        if any(result.roc_result != self.roc for result in self.thresholds):
            raise ValueError("Threshold results must reference the exported ROC result.")
        modes = tuple(result.mode for result in self.thresholds)
        if len(set(modes)) != len(modes):
            raise ValueError("At most one threshold result per mode may be exported.")
        return self


@dataclass(frozen=True, slots=True)
class _SheetSpec:
    name: str
    headers: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]


def export_full_analysis_workbook(
    project_or_analysis: ProjectManifest | WorkbookAnalysis,
    path: str | os.PathLike[str],
) -> Path:
    requested, destination = _validated_destination(path)
    evidence = _validated_evidence(project_or_analysis)
    specs = _build_sheet_specs(evidence)
    _validate_sheet_limits(specs)
    workbook = _render_workbook(specs)
    try:
        _save_no_replace(workbook, destination)
    finally:
        workbook.close()
    return requested


def _validated_evidence(value: object) -> ProjectManifest | WorkbookAnalysis:
    try:
        if isinstance(value, WorkbookAnalysis):
            return WorkbookAnalysis.model_validate(value.model_dump(mode="python", round_trip=True))
        if isinstance(value, ProjectManifest):
            return ProjectManifest.model_validate(value.model_dump(mode="python", round_trip=True))
    except Exception as exc:
        raise WorkbookExportError("Workbook evidence is invalid.") from exc
    raise TypeError("project_or_analysis must be a ProjectManifest or WorkbookAnalysis instance.")


def _validated_destination(path: str | os.PathLike[str]) -> tuple[Path, Path]:
    try:
        requested = Path(path)
    except TypeError as exc:
        raise WorkbookExportError("Workbook path must be a filesystem path.") from exc
    if requested.suffix.casefold() != ".xlsx":
        raise WorkbookExportError("Workbook destination must use the .xlsx extension.")
    try:
        validate_relative_locator(requested.name)
        parent = requested.parent if requested.parent != Path("") else Path(".")
        _require_safe_parent(parent)
        resolved_parent = parent.resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise WorkbookExportError("Workbook destination parent is invalid or unsafe.") from exc
    destination = resolved_parent / requested.name
    if os.path.lexists(destination):
        raise WorkbookExportError(f"Workbook destination '{requested}' already exists.")
    return requested, destination


def _require_safe_parent(parent: Path) -> None:
    metadata = parent.stat(follow_symlinks=False)
    attributes = getattr(metadata, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if parent.is_symlink() or (reparse and attributes & reparse):
        raise ValueError("Workbook destination parent must not be a symlink or reparse point.")
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("Workbook destination parent must be a directory.")


def _build_sheet_specs(evidence: ProjectManifest | WorkbookAnalysis):
    project = evidence.project if isinstance(evidence, WorkbookAnalysis) else evidence
    specs = [_project_sheet(project)]
    if not isinstance(evidence, WorkbookAnalysis):
        if project.warnings:
            specs.append(_warnings_sheet(project, (), (), ()))
        if project.provenance_references:
            specs.append(_provenance_sheet(project, ()))
        return tuple(specs)
    specs.extend(_analysis_sheets(evidence))
    return tuple(specs)


def _analysis_sheets(analysis: WorkbookAnalysis) -> list[_SheetSpec]:
    specs = [_input_sheet(analysis.validation_input)]
    if analysis.dataset_qc is not None:
        specs.append(_dataset_qc_sheet(analysis.dataset_qc))
    if analysis.roc is not None:
        specs.append(_roc_sheet(analysis.roc))
    if analysis.pr is not None:
        specs.append(_pr_sheet(analysis.pr))
    metrics = _metrics_sheet(analysis)
    if metrics.rows:
        specs.append(metrics)
    if analysis.thresholds:
        specs.append(_thresholds_sheet(analysis.thresholds))
    if analysis.enrichment is not None:
        specs.append(_enrichment_sheet(analysis.enrichment))
    if analysis.bootstrap is not None:
        specs.append(_bootstrap_sheet(analysis.bootstrap))
    warnings = _all_validation_warnings(analysis)
    if (
        analysis.project.warnings
        or analysis.scientific_warnings
        or warnings
        or analysis.audit_entries
    ):
        specs.append(
            _warnings_sheet(
                analysis.project, analysis.scientific_warnings, warnings, analysis.audit_entries
            )
        )
    if analysis.project.provenance_references or analysis.provenance_records:
        specs.append(_provenance_sheet(analysis.project, analysis.provenance_records))
    return specs


def _project_sheet(project: ProjectManifest) -> _SheetSpec:
    metadata = project.metadata
    rows: list[tuple[object, ...]] = [
        ("Project ID", metadata.project_id, "UUID"),
        ("Project Name", metadata.name, "text"),
        ("Description", metadata.description, "text"),
        ("Inventor", metadata.inventor, "text"),
        ("Affiliation", metadata.affiliation, "text"),
        ("Project Schema Version", project.schema_version, "version"),
        ("Application Version", project.application_version, "version"),
    ]
    rows.extend((f"Setting: {key}", value, "JSON") for key, value in project.settings.items())
    rows.extend(("Run ID", run_id, "identifier") for run_id in project.run_ids)
    rows.extend(
        ("Artifact", artifact.model_dump(mode="json"), "JSON") for artifact in project.artifacts
    )
    return _SheetSpec("Project_Info", ("Field", "Value", "Unit / Type"), tuple(rows))


def _input_sheet(input_data: ValidationInput) -> _SheetSpec:
    rows = tuple(
        (
            sample.parent_molecule_id,
            sample.experimental_class,
            sample.result_state,
            sample.score,
            sample.score_direction,
            sample.source_result.input_evidence_sha256,
        )
        for sample in input_data.samples
    )
    headers = (
        "Parent Molecule ID",
        "Experimental Class",
        "Result State",
        "Score [source units]",
        "Score Direction",
        "Collapsed Evidence SHA-256",
    )
    return _SheetSpec("Input_Data", headers, rows)


def _dataset_qc_sheet(audit: DatasetAuditResult) -> _SheetSpec:
    rows: list[tuple[object, ...]] = [
        ("Summary", "Active Count", audit.active_count, "count", None, None, None, None),
        ("Summary", "Decoy Count", audit.decoy_count, "count", None, None, None, None),
        ("Summary", "Error Count", audit.error_count, "count", None, None, None, None),
        ("Summary", "Warning Count", audit.warning_count, "count", None, None, None, None),
        ("Summary", "Is Valid", audit.is_valid, "boolean", None, None, None, None),
    ]
    rows.extend(_dataset_row(row) for row in audit.rows)
    rows.extend(_dataset_issue_row(issue) for issue in audit.issues)
    headers = (
        "Record Type",
        "Item / Molecule ID",
        "Value / Score",
        "Unit / Class",
        "Severity / Row",
        "Structure",
        "Canonical Structure",
        "Details / Source Values",
    )
    return _SheetSpec("Dataset_QC", headers, tuple(rows))


def _dataset_row(row: Any) -> tuple[object, ...]:
    return (
        "Data Row",
        row.molecule_id,
        row.score,
        row.experimental_class,
        row.source_row_number,
        row.structure,
        row.canonical_structure,
        row.source_values,
    )


def _dataset_issue_row(issue: Any) -> tuple[object, ...]:
    details = {
        "message": issue.message,
        "source_rows": issue.source_row_numbers,
        "molecule_ids": issue.molecule_ids,
        "details": issue.details,
    }
    return ("Issue", issue.code, None, "n/a", issue.severity, None, None, details)


def _roc_sheet(result: RocResult) -> _SheetSpec:
    rows = tuple(
        (
            point.threshold,
            point.tp,
            point.fp,
            point.tn,
            point.fn,
            point.true_positive_rate,
            point.false_positive_rate,
            point.specificity,
            point.precision,
        )
        for point in result.points
    )
    headers = (
        "Threshold [score units]",
        "TP [count]",
        "FP [count]",
        "TN [count]",
        "FN [count]",
        "TPR [fraction]",
        "FPR [fraction]",
        "Specificity [fraction]",
        "Precision [fraction]",
    )
    return _SheetSpec("ROC_Points", headers, rows)


def _pr_sheet(result: PrResult) -> _SheetSpec:
    rows = tuple(
        (
            point.threshold,
            point.threshold_kind,
            point.group_parent_ids,
            point.tp,
            point.fp,
            point.fn,
            point.precision,
            point.recall,
        )
        for point in result.points
    )
    headers = (
        "Threshold [score units]",
        "Threshold Kind",
        "Group Parent IDs",
        "TP [count]",
        "FP [count]",
        "FN [count]",
        "Precision [fraction]",
        "Recall [fraction]",
    )
    return _SheetSpec("PR_Points", headers, rows)


def _metrics_sheet(analysis: WorkbookAnalysis) -> _SheetSpec:
    rows: list[tuple[object, ...]] = []
    if analysis.roc is not None:
        rows.extend(
            (
                (
                    "ROC-AUC",
                    analysis.roc.requested_direction_auc,
                    "fraction [0,1]",
                    analysis.roc.metric_ids[1],
                ),
                (
                    "Opposite-direction ROC-AUC",
                    analysis.roc.opposite_direction_auc,
                    "fraction [0,1]",
                    analysis.roc.metric_ids[1],
                ),
            )
        )
    if analysis.pr is not None:
        rows.extend(
            (
                (
                    analysis.pr.average_precision_label,
                    analysis.pr.average_precision,
                    "fraction [0,1]",
                    analysis.pr.metric_ids[1],
                ),
                (
                    analysis.pr.pr_auc_label,
                    analysis.pr.pr_auc,
                    "fraction [0,1]",
                    analysis.pr.metric_ids[2],
                ),
            )
        )
    return _SheetSpec("Metrics", ("Metric", "Value", "Unit", "Metric ID"), tuple(rows))


def _thresholds_sheet(results: Sequence[ThresholdResult]) -> _SheetSpec:
    rows = tuple(
        (
            result.mode,
            result.threshold,
            result.objective_name,
            result.objective_value,
            result.metrics.tp,
            result.metrics.fp,
            result.metrics.tn,
            result.metrics.fn,
            result.metrics.sensitivity,
            result.metrics.specificity,
            result.metrics.precision,
            result.tie_break_rule,
            result.metrics.negative_predictive_value,
            result.metrics.accuracy,
            result.metrics.balanced_accuracy,
            result.metrics.f1,
            result.metrics.matthews_correlation_coefficient,
            result.metrics.excluded_missing_failed_ids,
            result.metrics.false_positive_rate,
            result.metrics.false_negative_rate,
            result.metrics.youden_j,
            result.metrics.undefined_metrics,
        )
        for result in results
    )
    headers = (
        "Mode",
        "Threshold [score units]",
        "Objective",
        "Objective Value [dimensionless]",
        "TP [count]",
        "FP [count]",
        "TN [count]",
        "FN [count]",
        "Sensitivity [fraction]",
        "Specificity [fraction]",
        "Precision [fraction]",
        "Tie-break Rule",
        "Negative predictive value [fraction]",
        "Accuracy [fraction]",
        "Balanced accuracy [fraction]",
        "F1 [fraction]",
        "MCC [coefficient]",
        "Excluded missing/failed parent IDs",
        "False positive rate [fraction]",
        "False negative rate [fraction]",
        "Youden J [coefficient]",
        "Undefined metrics",
    )
    return _SheetSpec("Thresholds", headers, rows)


def _enrichment_sheet(result: EnrichmentResult) -> _SheetSpec:
    rows = tuple(
        (
            entry.fraction,
            entry.top_count,
            entry.active_count,
            entry.enrichment_factor,
            entry.metric_id,
            entry.formula_id,
        )
        for entry in result.entries
    )
    headers = (
        "Screened Fraction [fraction]",
        "Top Count [count]",
        "Active Count [count]",
        "Enrichment Factor [fold]",
        "Metric ID",
        "Formula ID",
    )
    return _SheetSpec("Enrichment", headers, rows)


def _bootstrap_sheet(result: BootstrapMetricsResult) -> _SheetSpec:
    rows: list[tuple[object, ...]] = [_bootstrap_metadata_row(result)]
    for summary in result.metric_summaries:
        rows.append(_bootstrap_summary_row(summary))
        rows.extend(
            (
                "Replicate",
                summary.display_label,
                summary.metric_id,
                value,
                None,
                None,
                None,
                index,
                None,
                None,
                None,
            )
            for index, value in enumerate(summary.values, 1)
        )
        rows.extend(_bootstrap_failure_row(summary, reason) for reason in summary.failure_reasons)
    headers = (
        "Record Type",
        "Metric",
        "Metric ID",
        "Value / Median [dimensionless]",
        "Lower CI [dimensionless]",
        "Upper CI [dimensionless]",
        "Confidence Level [fraction]",
        "Replicate Index",
        "Successful Replicates [count]",
        "Failed Replicates [count]",
        "Details",
    )
    return _SheetSpec("Bootstrap", headers, tuple(rows))


def _bootstrap_metadata_row(result: BootstrapMetricsResult) -> tuple[object, ...]:
    details = {
        "replicates": result.replicates,
        "seed": result.seed,
        "bedroc_alpha": result.bedroc_alpha,
        "sampling_method": result.sampling_method,
        "percentile_method": result.percentile_method,
        "algorithm_version": result.algorithm_version,
        "excluded_missing_failed_ids": result.excluded_missing_failed_ids,
    }
    return (
        "Metadata",
        None,
        None,
        None,
        None,
        None,
        result.confidence_level,
        None,
        None,
        None,
        details,
    )


def _bootstrap_summary_row(summary: Any) -> tuple[object, ...]:
    return (
        "Summary",
        summary.display_label,
        summary.metric_id,
        summary.median,
        summary.lower_ci,
        summary.upper_ci,
        summary.confidence_level,
        None,
        summary.successful_replicates,
        summary.failed_replicates,
        None,
    )


def _bootstrap_failure_row(summary: Any, reason: Any) -> tuple[object, ...]:
    details = {"code": reason.code, "message": reason.message, "count": reason.count}
    return (
        "Failure",
        summary.display_label,
        summary.metric_id,
        None,
        None,
        None,
        None,
        None,
        None,
        reason.count,
        details,
    )


def _all_validation_warnings(analysis: WorkbookAnalysis) -> tuple[ValidationWarning, ...]:
    warnings = list(analysis.validation_warnings)
    for result in (analysis.roc, analysis.pr, analysis.enrichment):
        if result is not None:
            warnings.extend(result.warnings)
    for threshold in analysis.thresholds:
        warnings.extend(threshold.metrics.warnings)
    unique: dict[str, ValidationWarning] = {}
    for warning in warnings:
        key = json.dumps(warning.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        unique.setdefault(key, warning)
    return tuple(unique.values())


def _warnings_sheet(
    project: ProjectManifest,
    scientific: Sequence[ScientificWarning],
    validation: Sequence[ValidationWarning],
    audit: Sequence[AuditEntry],
) -> _SheetSpec:
    rows: list[tuple[object, ...]] = [
        ("Project", item.code, item.message, item.subject_id, item.run_id, item.warning_id, None)
        for item in project.warnings
    ]
    rows.extend(
        ("Scientific", item.code, item.message, item.subject_id, None, None, item.details)
        for item in scientific
    )
    rows.extend(
        ("Validation", item.code, item.message, item.affected_parent_ids, None, None, item.details)
        for item in validation
    )
    for item in audit:
        warning_ids = item.warning_ids or ((item.warning_id,) if item.warning_id else ())
        details = {"input_digest": item.input_digest, "reviewed_by": item.reviewed_by}
        rows.extend(
            ("Audit", item.action_code, item.summary, None, item.run_id, warning_id, details)
            for warning_id in warning_ids
        )
    headers = ("Source", "Code", "Message", "Subject IDs", "Run ID", "Warning ID", "Details")
    return _SheetSpec("Warnings", headers, tuple(rows))


def _provenance_sheet(project: ProjectManifest, records: Sequence[ProvenanceRecord]) -> _SheetSpec:
    rows: list[tuple[object, ...]] = [
        (
            "Reference",
            item.provenance_id,
            item.run_id,
            item.locator,
            None,
            None,
            None,
            None,
            None,
            None,
        )
        for item in project.provenance_references
    ]
    rows.extend(_provenance_record_row(index, item) for index, item in enumerate(records, 1))
    headers = (
        "Record Type",
        "Provenance ID",
        "Run / Engine",
        "Locator / Algorithm",
        "Engine Version",
        "Algorithm Version",
        "Schema Version",
        "Created At [UTC]",
        "Random Seed",
        "Evidence JSON",
    )
    return _SheetSpec("Provenance", headers, tuple(rows))


def _provenance_record_row(index: int, record: ProvenanceRecord) -> tuple[object, ...]:
    evidence = {
        "parameters": record.parameters,
        "input_hashes": record.input_hashes,
        "dependency_versions": record.dependency_versions,
        "platform": record.platform,
    }
    return (
        "Record",
        f"embedded-{index}",
        record.engine_name,
        record.algorithm_name,
        record.engine_version,
        record.algorithm_version,
        record.schema_version,
        record.created_at,
        record.random_seed,
        evidence,
    )


def _validate_sheet_limits(specs: Sequence[_SheetSpec]) -> None:
    total_cells = 0
    for spec in specs:
        row_count = len(spec.rows) + 1
        if row_count > MAX_ROWS_PER_SHEET:
            raise WorkbookExportError(f"Worksheet '{spec.name}' exceeds the configured row limit.")
        if any(len(row) != len(spec.headers) for row in spec.rows):
            raise WorkbookExportError(f"Worksheet '{spec.name}' has an inconsistent row shape.")
        total_cells += row_count * len(spec.headers)
    if total_cells > MAX_TOTAL_CELLS:
        raise WorkbookExportError("Workbook exceeds the configured total cell limit.")


def _render_workbook(specs: Sequence[_SheetSpec]) -> Workbook:
    workbook = Workbook()
    active = workbook.active
    if active is None:
        raise WorkbookExportError("Workbook backend did not create a default worksheet.")
    workbook.remove(active)
    for spec in specs:
        sheet = workbook.create_sheet(spec.name)
        _append_safe_row(sheet, spec.headers)
        for raw_row in spec.rows:
            _append_safe_row(sheet, raw_row)
        _format_sheet(sheet, spec)
    workbook.calculation.fullCalcOnLoad = False
    workbook.calculation.forceFullCalc = False
    workbook.calculation.calcMode = "manual"
    return workbook


def _format_sheet(sheet: Worksheet, spec: _SheetSpec) -> None:
    for cell in sheet[1]:
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(spec.headers))}{max(1, sheet.max_row)}"
    _format_numeric_cells(sheet)
    _set_column_widths(sheet)


def _append_safe_row(sheet: Worksheet, values: Sequence[object]) -> None:
    normalized = tuple(_excel_value(value) for value in values)
    sheet.append(normalized)
    for cell, value in zip(sheet[sheet.max_row], normalized, strict=True):
        if isinstance(value, str):
            cell.data_type = "s"


def _format_numeric_cells(sheet: Worksheet) -> None:
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, float):
                cell.number_format = _FLOAT_FORMAT
            elif isinstance(cell.value, int) and not isinstance(cell.value, bool):
                cell.number_format = _INTEGER_FORMAT


def _set_column_widths(sheet: Worksheet) -> None:
    for column in range(1, sheet.max_column + 1):
        values = (sheet.cell(row=row, column=column).value for row in range(1, sheet.max_row + 1))
        longest = max((len(str(value)) for value in values if value is not None), default=0)
        sheet.column_dimensions[get_column_letter(column)].width = min(60, max(10, longest + 2))


def _excel_value(value: object) -> str | int | float | bool | None:
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise WorkbookExportError("Workbook cells cannot contain NaN or infinity.")
        return value
    if isinstance(value, Enum):
        return _safe_text(str(value.value))
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise WorkbookExportError("Workbook datetimes must be timezone-aware.")
        return _safe_text(value.isoformat().replace("+00:00", "Z"))
    if isinstance(value, str):
        return _safe_text(value)
    return _safe_text(_json_text(value))


def _safe_text(value: str) -> str:
    if len(value) > MAX_TEXT_LENGTH:
        raise WorkbookExportError("Workbook text exceeds the configured cell text limit.")
    return value


def _json_text(value: object) -> str:
    try:
        return json.dumps(
            _json_ready(value),
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise WorkbookExportError("Workbook evidence contains a non-serializable value.") from exc


def _json_ready(value: object) -> object:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return [_json_ready(item) for item in value]
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def _save_no_replace(workbook: Workbook, destination: Path) -> None:
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    temporary = Path(temp_name)
    identity = os.fstat(descriptor)
    try:
        with os.fdopen(descriptor, "w+b") as stream:
            workbook.save(stream)
            stream.flush()
            os.fsync(stream.fileno())
        observed = temporary.stat(follow_symlinks=False)
        if temporary.is_symlink() or not stat.S_ISREG(observed.st_mode):
            raise WorkbookExportError("Workbook temporary file type changed before publication.")
        if not os.path.samestat(identity, observed):
            raise WorkbookExportError(
                "Workbook temporary file identity changed before publication."
            )
        _publish_file_no_replace(temporary, destination)
        fsync_directory(destination.parent)
    except WorkbookExportError:
        raise
    except Exception as exc:
        raise WorkbookExportError("Workbook could not be written atomically.") from exc
    finally:
        _remove_owned_file(temporary, identity)


def _publish_file_no_replace(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination, follow_symlinks=False)
    except FileExistsError as exc:
        raise WorkbookExportError(f"Workbook destination '{destination}' already exists.") from exc
    except OSError as exc:
        raise WorkbookExportError("Atomic no-replace workbook publication failed.") from exc
    source_metadata = source.stat(follow_symlinks=False)
    destination_metadata = destination.stat(follow_symlinks=False)
    if not os.path.samestat(source_metadata, destination_metadata):
        raise WorkbookExportError("Published workbook identity verification failed.")


def _remove_owned_file(path: Path, identity: os.stat_result) -> None:
    try:
        observed = path.stat(follow_symlinks=False)
        if not path.is_symlink() and os.path.samestat(identity, observed):
            path.unlink()
    except OSError:
        pass
