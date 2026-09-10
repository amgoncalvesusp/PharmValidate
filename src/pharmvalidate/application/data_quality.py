from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator

from pharmvalidate.adapters import (
    CrossMinerScoreField,
    GenericCSVPharmacophoreAdapter,
    GenericXLSXPharmacophoreAdapter,
)
from pharmvalidate.datasets import (
    ActiveSelectionOutcome,
    ActiveSelectionResult,
    DecoyAuditResult,
    DecoySelectionResult,
)
from pharmvalidate.domain.datasets import (
    ColumnMapping,
    DatasetAuditResult,
    DatasetClass,
    DatasetIssueCode,
    DatasetRecord,
)
from pharmvalidate.domain.ids import FrozenDomainModel
from pharmvalidate.domain.pharmacophore import (
    PharmacophoreImportResult,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.projects import AuditLog, WarningSetReview

from .commands import PharmacophoreImportCommand, PharmacophoreImportOutcome

_HEX = frozenset("0123456789abcdef")
_SCREENING_EXCLUSIONS = frozenset(
    {
        ActiveSelectionOutcome.EXCLUDED_NOT_ACTIVE,
        ActiveSelectionOutcome.EXCLUDED_MISSING_ID,
        ActiveSelectionOutcome.EXCLUDED_DUPLICATE_ID,
        ActiveSelectionOutcome.EXCLUDED_INVALID_STRUCTURE,
        ActiveSelectionOutcome.EXCLUDED_NON_SINGLE_STRUCTURE,
        ActiveSelectionOutcome.EXCLUDED_INVALID_ACTIVITY,
        ActiveSelectionOutcome.EXCLUDED_DESCRIPTOR_FAILURE,
        ActiveSelectionOutcome.EXCLUDED_ASSAY_TYPE,
        ActiveSelectionOutcome.EXCLUDED_MIXED_ASSAY_REQUIRES_FILTER,
    }
)
_MISSING_CODES = (
    DatasetIssueCode.MISSING_ID,
    DatasetIssueCode.MISSING_CLASS,
    DatasetIssueCode.MISSING_SCORE,
)


class QualityIssueView(FrozenDomainModel):
    issue_id: str
    source: Literal["dataset", "decoy", "active_selection", "pharmacophore"]
    code: str
    severity: Literal["error", "warning"]
    message: str
    source_row_numbers: tuple[int, ...] = ()
    molecule_ids: tuple[str, ...] = ()


class DatasetAuditRowView(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    molecule_id: str | None
    experimental_class: str | None
    disposition: Literal["included", "excluded"]
    issue_codes: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()


class DatasetAuditPresentation(FrozenDomainModel):
    active_count: int = Field(ge=0)
    decoy_count: int = Field(ge=0)
    class_ratio: float | None
    duplicate_count: int = Field(ge=0)
    duplicate_structure_count: int = Field(ge=0)
    conflict_count: int = Field(ge=0)
    missing_value_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    rows: tuple[DatasetAuditRowView, ...]
    issues: tuple[QualityIssueView, ...]


class SelectionStageView(FrozenDomainModel):
    code: Literal["input", "screened", "potency", "selected"]
    label: str
    count: int = Field(ge=0)


class SelectionTraceView(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    molecule_id: str | None
    outcome: str
    details: str


class ActiveSelectionPresentation(FrozenDomainModel):
    stages: tuple[SelectionStageView, ...]
    funnel_text: str
    trace: tuple[SelectionTraceView, ...]
    warnings: tuple[QualityIssueView, ...] = ()


class DecoyPropertyView(FrozenDomainModel):
    property_name: str
    active_n: int
    active_mean: float | None
    active_median: float | None
    active_sample_sd: float | None
    active_minimum: float | None
    active_maximum: float | None
    active_q1: float | None
    active_q3: float | None
    decoy_n: int
    decoy_mean: float | None
    decoy_median: float | None
    decoy_sample_sd: float | None
    decoy_minimum: float | None
    decoy_maximum: float | None
    decoy_q1: float | None
    decoy_q3: float | None
    asmd: float | None
    ks: float
    interpretation: str


class DecoyTraceView(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    candidate_id: str | None
    outcome: str
    source_active_ids: tuple[str, ...] = ()
    selected_source_similarities: tuple[float, ...] = ()
    maximum_similarity: float | None = None
    most_similar_active_id: str | None = None
    failed_tolerances: tuple[str, ...] = ()


class DecoyAuditPresentation(FrozenDomainModel):
    active_count: int = Field(ge=0)
    decoy_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    properties: tuple[DecoyPropertyView, ...]
    issues: tuple[QualityIssueView, ...]
    trace: tuple[DecoyTraceView, ...] = ()


class PharmacophoreRowView(FrozenDomainModel):
    source_row_number: int = Field(ge=1)
    parent_molecule_id: str | None
    experimental_class: str | None
    score: float | None
    result_state: str
    issue_code: str | None = None
    message: str = ""


class PharmacophoreImportPresentation(FrozenDomainModel):
    source_row_count: int = Field(ge=0)
    valid_score_count: int = Field(ge=0)
    no_hit_count: int = Field(ge=0)
    missing_failed_count: int = Field(ge=0)
    issue_count: int = Field(ge=0)
    score_direction: ScoreDirection | None
    adapter_name: str
    rows: tuple[PharmacophoreRowView, ...]


class GenericPharmacophoreImportCommand(FrozenDomainModel):
    source_path: str
    mapping: ColumnMapping
    score_direction: ScoreDirection
    sheet_name: str | None = None
    header_row: int = 1
    max_rows: int = 100_000
    max_file_size_bytes: int = 25_000_000
    dataset: DatasetRecord | None = None

    @model_validator(mode="after")
    def _validate_snapshot(self) -> GenericPharmacophoreImportCommand:
        if self.dataset is not None:
            if Path(self.dataset.source_path).resolve() != Path(self.source_path).resolve():
                raise ValueError("The confirmed dataset belongs to a different source file.")
            if self.dataset.row_count > self.max_rows:
                raise ValueError("The confirmed dataset exceeds the import row limit.")
        return self

    @field_validator("source_path")
    @classmethod
    def _source_path(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("source_path must not be blank.")
        return normalized

    @field_validator("sheet_name")
    @classmethod
    def _sheet_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("sheet_name must not be blank when supplied.")
        return normalized

    @field_validator("header_row", "max_rows", "max_file_size_bytes", mode="before")
    @classmethod
    def _positive_integer(cls, value: object) -> int:
        if type(value) is not int or value <= 0:
            raise ValueError("Import limits must be positive true integers.")
        return value


DataQualityWarningReview = WarningSetReview


class DataQualityGateCommand(FrozenDomainModel):
    dataset_audit: DatasetAuditResult | None = None
    active_selection: ActiveSelectionResult | None = None
    decoy_audit: DecoyAuditResult | None = None
    pharmacophore_import: PharmacophoreImportResult | None = None
    project_root: str
    run_id: str

    @field_validator("project_root", "run_id")
    @classmethod
    def _review_context(cls, value: str, info) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Gate review context must not be blank.")
        return str(Path(normalized).resolve()) if info.field_name == "project_root" else normalized

    @model_validator(mode="after")
    def _require_evidence(self) -> DataQualityGateCommand:
        if not any(
            (
                self.dataset_audit,
                self.active_selection,
                self.decoy_audit,
                self.pharmacophore_import,
            )
        ):
            raise ValueError("The data quality gate requires typed input evidence.")
        return self


class DataQualityGateSnapshot(FrozenDomainModel):
    active_count: int = Field(ge=0)
    decoy_count: int = Field(ge=0)
    hit_count: int = Field(ge=0)
    no_hit_count: int = Field(ge=0)
    missing_failed_count: int = Field(ge=0)
    duplicate_id_count: int = Field(ge=0)
    conflict_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    issues: tuple[QualityIssueView, ...]
    critical_ids: tuple[str, ...]
    warning_ids: tuple[str, ...]
    input_digest: str
    review: DataQualityWarningReview | None = None
    review_is_stale: bool = False
    can_proceed: bool

    @field_validator("critical_ids", "warning_ids")
    @classmethod
    def _stable_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(set(value))) != value:
            raise ValueError("Gate issue IDs must be sorted and unique.")
        return value

    @field_validator("input_digest")
    @classmethod
    def _input_digest(cls, value: str) -> str:
        normalized = value.lower()
        if len(normalized) != 64 or not set(normalized) <= _HEX:
            raise ValueError("input_digest must be a lowercase SHA-256 digest.")
        return normalized

    @model_validator(mode="after")
    def _consistent_gate(self) -> DataQualityGateSnapshot:
        errors = tuple(item.issue_id for item in self.issues if item.severity == "error")
        warnings = tuple(item.issue_id for item in self.issues if item.severity == "warning")
        if (
            tuple(sorted(errors)) != self.critical_ids
            or tuple(sorted(warnings)) != self.warning_ids
        ):
            raise ValueError("Gate issue views must match their stable identifiers.")
        if (self.error_count, self.warning_count) != (
            len(self.critical_ids),
            len(self.warning_ids),
        ):
            raise ValueError("Gate counts must match the issue identifiers.")
        if self.review is not None and (
            self.review.input_digest != self.input_digest
            or self.review.warning_ids != self.warning_ids
        ):
            raise ValueError("Gate review must match the current evidence and warnings.")
        if self.review_is_stale and self.review is not None:
            raise ValueError("A stale review cannot authorize the current gate.")
        expected = (
            not self.critical_ids
            and not self.review_is_stale
            and (not self.warning_ids or self.review is not None)
        )
        if self.can_proceed != expected:
            raise ValueError("can_proceed must reflect critical errors and explicit review.")
        return self


class DataQualityWarningReviewCommand(FrozenDomainModel):
    gate_command: DataQualityGateCommand
    expected_input_digest: str
    warning_ids: tuple[str, ...]
    reviewed_by: str

    @field_validator("warning_ids")
    @classmethod
    def _normalized_warning_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(sorted(set(value))) != value:
            raise ValueError("warning_ids must be sorted and unique.")
        return value

    @field_validator("expected_input_digest")
    @classmethod
    def _expected_digest(cls, value: str) -> str:
        normalized = value.lower()
        if len(normalized) != 64 or not set(normalized) <= _HEX:
            raise ValueError("expected_input_digest must be a lowercase SHA-256 digest.")
        return normalized

    @field_validator("reviewed_by")
    @classmethod
    def _required_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Review fields must not be blank.")
        return normalized


def present_dataset_audit(result: DatasetAuditResult) -> DatasetAuditPresentation:
    issues = tuple(_dataset_issue_view(item) for item in result.issues)
    issue_by_row = _issues_by_row(issues)
    rows = tuple(
        _dataset_row_view(row, issue_by_row.get(row.source_row_number, ())) for row in result.rows
    )
    return DatasetAuditPresentation(
        active_count=result.active_count,
        decoy_count=result.decoy_count,
        class_ratio=result.active_count / result.decoy_count if result.decoy_count else None,
        duplicate_count=_affected_row_count(result, DatasetIssueCode.DUPLICATE_ID),
        duplicate_structure_count=_affected_row_count(result, DatasetIssueCode.DUPLICATE_STRUCTURE),
        conflict_count=_affected_row_count(result, DatasetIssueCode.CLASS_CONFLICT),
        missing_value_count=len(
            {
                row
                for issue in result.issues
                if issue.code in _MISSING_CODES
                for row in issue.source_row_numbers
            }
        ),
        error_count=result.error_count,
        warning_count=result.warning_count,
        rows=rows,
        issues=issues,
    )


def present_active_selection(result: ActiveSelectionResult) -> ActiveSelectionPresentation:
    screened = sum(item.outcome not in _SCREENING_EXCLUSIONS for item in result.trace)
    potency = sum(
        item.outcome in {ActiveSelectionOutcome.INCLUDED, ActiveSelectionOutcome.EXCLUDED_DIVERSITY}
        for item in result.trace
    )
    counts = (result.input_count, screened, potency, len(result.included_molecule_ids))
    stages = tuple(
        SelectionStageView(code=code, label=label, count=count)
        for code, label, count in zip(
            ("input", "screened", "potency", "selected"),
            ("Input rows", "Screened candidates", "Potency retained", "Final selected"),
            counts,
            strict=True,
        )
    )
    return ActiveSelectionPresentation(
        stages=stages,
        funnel_text=" → ".join(str(count) for count in counts),
        trace=tuple(_selection_trace_view(item) for item in result.trace),
        warnings=tuple(_selection_warning_view(item) for item in result.warnings),
    )


def present_decoy_audit(
    result: DecoyAuditResult,
    selection: DecoySelectionResult | None = None,
) -> DecoyAuditPresentation:
    return DecoyAuditPresentation(
        active_count=result.active_count,
        decoy_count=result.decoy_count,
        error_count=result.error_count,
        warning_count=result.warning_count,
        properties=tuple(_property_view(item) for item in result.properties.values()),
        issues=tuple(_decoy_issue_view(item) for item in result.issues),
        trace=()
        if selection is None
        else tuple(_decoy_trace_view(item, selection) for item in selection.trace),
    )


def present_pharmacophore_import(
    result: PharmacophoreImportResult,
) -> PharmacophoreImportPresentation:
    rows = [
        PharmacophoreRowView(
            source_row_number=item.source_row_number,
            parent_molecule_id=item.parent_molecule_id,
            experimental_class=(
                item.experimental_class.value if item.experimental_class is not None else None
            ),
            score=item.score,
            result_state=item.result_state.name,
        )
        for item in result.observations
    ]
    rows.extend(
        PharmacophoreRowView(
            source_row_number=item.source_row_number,
            parent_molecule_id=None,
            experimental_class=None,
            score=None,
            result_state="INVALID",
            issue_code=item.code.value,
            message=item.message,
        )
        for item in result.issues
    )
    counts = _pharmacophore_counts(result)
    return PharmacophoreImportPresentation(
        source_row_count=result.source_row_count,
        valid_score_count=counts[ResultState.VALID_SCORE],
        no_hit_count=counts[ResultState.NO_HIT],
        missing_failed_count=counts[ResultState.MISSING_FAILED],
        issue_count=result.issue_count,
        score_direction=result.provenance.score_direction,
        adapter_name=result.provenance.adapter_name,
        rows=tuple(sorted(rows, key=lambda item: item.source_row_number)),
    )


def run_generic_pharmacophore_import(
    command: GenericPharmacophoreImportCommand,
) -> PharmacophoreImportOutcome:
    suffix = Path(command.source_path).suffix.casefold()
    if command.dataset is not None or suffix in {".sdf", ".mol2"}:
        from pharmvalidate.adapters.base import (
            PharmacophoreAdapterConfig,
            parse_pharmacophore_record,
        )
        from pharmvalidate.datasets.importers import preview_dataset

        dataset = command.dataset or preview_dataset(
            command.source_path,
            sheet_name=command.sheet_name,
            header_row=command.header_row,
            max_rows=command.max_rows,
            max_file_size_bytes=command.max_file_size_bytes,
        )
        config = PharmacophoreAdapterConfig(
            mapping=command.mapping,
            score_direction=command.score_direction,
            header_row=dataset.header_row,
            max_rows=command.max_rows,
            max_file_size_bytes=command.max_file_size_bytes,
            provenance_metadata={
                "confirmed_dataset_sha256": hashlib.sha256(
                    dataset.model_dump_json().encode("utf-8")
                ).hexdigest(),
                "row_number_semantics": (
                    "molecular_record_index" if suffix in {".sdf", ".mol2"} else "table_row"
                ),
            },
        )
        return PharmacophoreImportOutcome(
            result=parse_pharmacophore_record(
                dataset, config=config, adapter_name=f"generic_{dataset.source_format.value}"
            )
        )
    common = {
        "mapping": command.mapping,
        "score_direction": command.score_direction,
        "header_row": command.header_row,
        "max_rows": command.max_rows,
        "max_file_size_bytes": command.max_file_size_bytes,
    }
    if suffix == ".csv":
        if command.sheet_name is not None:
            raise ValueError("CSV imports cannot specify a worksheet.")
        adapter = GenericCSVPharmacophoreAdapter(**common)
    elif suffix == ".xlsx":
        adapter = GenericXLSXPharmacophoreAdapter(sheet_name=command.sheet_name, **common)
    else:
        raise ValueError("Generic results require CSV, XLSX, SDF or MOL2 with mapped evidence.")
    return PharmacophoreImportOutcome(result=adapter.read(command.source_path))


def make_crossminer_import_command(
    source_path: str,
    score_field: Literal["Fit", "RMSD"],
    *,
    sheet_name: str | None = None,
    header_row: int = 1,
) -> PharmacophoreImportCommand:
    return PharmacophoreImportCommand(
        source_path=source_path,
        score_field=CrossMinerScoreField(score_field),
        sheet_name=sheet_name,
        header_row=header_row,
    )


def build_data_quality_gate(command: DataQualityGateCommand) -> DataQualityGateSnapshot:
    issues = _gate_issues(command)
    critical_ids = tuple(sorted(item.issue_id for item in issues if item.severity == "error"))
    warning_ids = tuple(sorted(item.issue_id for item in issues if item.severity == "warning"))
    digest = _gate_digest(command)
    counts = _gate_counts(command)
    review = None
    stale = False
    entry, stale = AuditLog(Path(command.project_root)).warning_set_review_state(
        input_digest=digest,
        warning_ids=warning_ids,
        run_id=command.run_id,
    )
    if entry is not None:
        review = DataQualityWarningReview(
            input_digest=digest,
            warning_ids=warning_ids,
            reviewed_by=entry.reviewed_by or "",
            run_id=entry.run_id,
        )
    return DataQualityGateSnapshot(
        **counts,
        error_count=len(critical_ids),
        warning_count=len(warning_ids),
        issues=issues,
        critical_ids=critical_ids,
        warning_ids=warning_ids,
        input_digest=digest,
        review=review,
        review_is_stale=stale,
        can_proceed=not critical_ids and not stale and (not warning_ids or review is not None),
    )


def review_data_quality_warnings(
    command: DataQualityWarningReviewCommand,
) -> DataQualityGateSnapshot:
    snapshot = build_data_quality_gate(command.gate_command)
    if not hmac.compare_digest(snapshot.input_digest, command.expected_input_digest):
        raise ValueError("The data quality review is stale for the current input evidence.")
    if snapshot.critical_ids:
        raise ValueError("Warnings cannot override critical data quality errors.")
    requested = set(command.warning_ids)
    current = set(snapshot.warning_ids)
    if not requested <= current:
        raise ValueError("The review contains unknown warning ID(s).")
    if requested != current or not requested:
        raise ValueError("Explicit review must cover every current warning.")
    if snapshot.review is not None:
        return snapshot
    review = DataQualityWarningReview(
        input_digest=snapshot.input_digest,
        warning_ids=command.warning_ids,
        reviewed_by=command.reviewed_by,
        run_id=command.gate_command.run_id,
    )
    AuditLog(Path(command.gate_command.project_root)).mark_warning_set_reviewed(
        input_digest=review.input_digest,
        warning_ids=review.warning_ids,
        reviewed_by=review.reviewed_by,
        run_id=review.run_id,
    )
    payload = snapshot.model_dump(mode="json")
    payload.update(review=review.model_dump(mode="json"), review_is_stale=False, can_proceed=True)
    return DataQualityGateSnapshot.model_validate(payload)


def _dataset_issue_view(issue) -> QualityIssueView:
    return QualityIssueView(
        issue_id=_issue_id(
            "dataset", issue.code.value, issue.source_row_numbers, issue.molecule_ids
        ),
        source="dataset",
        code=issue.code.value,
        severity=issue.severity.value,
        message=issue.message,
        source_row_numbers=issue.source_row_numbers,
        molecule_ids=issue.molecule_ids,
    )


def _decoy_issue_view(issue) -> QualityIssueView:
    return QualityIssueView(
        issue_id=_issue_id("decoy", issue.code.value, issue.source_row_numbers, issue.molecule_ids),
        source="decoy",
        code=issue.code.value,
        severity=issue.severity.value,
        message=issue.message,
        source_row_numbers=issue.source_row_numbers,
        molecule_ids=issue.molecule_ids,
    )


def _selection_warning_view(warning) -> QualityIssueView:
    return QualityIssueView(
        issue_id=_issue_id("active_selection", warning.code.value, (), ()),
        source="active_selection",
        code=warning.code.value,
        severity="warning",
        message=warning.message,
    )


def _pharmacophore_issue_view(issue) -> QualityIssueView:
    return QualityIssueView(
        issue_id=_issue_id("pharmacophore", issue.code.value, (issue.source_row_number,), ()),
        source="pharmacophore",
        code=issue.code.value,
        severity="error",
        message=issue.message,
        source_row_numbers=(issue.source_row_number,),
    )


def _missing_failed_issue(row_number: int, molecule_id: str) -> QualityIssueView:
    code = "MISSING_FAILED"
    return QualityIssueView(
        issue_id=_issue_id("pharmacophore", code, (row_number,), (molecule_id,)),
        source="pharmacophore",
        code=code,
        severity="warning",
        message="The pharmacophore row is missing or failed and has no completed no-hit evidence.",
        source_row_numbers=(row_number,),
        molecule_ids=(molecule_id,),
    )


def _issues_by_row(
    issues: tuple[QualityIssueView, ...],
) -> dict[int, tuple[QualityIssueView, ...]]:
    result: dict[int, list[QualityIssueView]] = {}
    for issue in issues:
        for row_number in issue.source_row_numbers:
            result.setdefault(row_number, []).append(issue)
    return {key: tuple(value) for key, value in result.items()}


def _dataset_row_view(row, issues: tuple[QualityIssueView, ...]) -> DatasetAuditRowView:
    has_error = any(issue.severity == "error" for issue in issues)
    return DatasetAuditRowView(
        source_row_number=row.source_row_number,
        molecule_id=row.molecule_id,
        experimental_class=(
            row.experimental_class.value if row.experimental_class is not None else None
        ),
        disposition="excluded" if has_error else "included",
        issue_codes=tuple(sorted(issue.code for issue in issues)),
        evidence=tuple(issue.message for issue in issues),
    )


def _affected_row_count(result: DatasetAuditResult, code: DatasetIssueCode) -> int:
    return len(
        {
            row_number
            for issue in result.issues
            if issue.code is code
            for row_number in issue.source_row_numbers
        }
    )


def _selection_trace_view(item) -> SelectionTraceView:
    return SelectionTraceView(
        source_row_number=item.source_row_number,
        molecule_id=item.molecule_id,
        outcome=item.outcome.value,
        details=json.dumps(
            dict(item.details), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ),
    )


def _property_view(item) -> DecoyPropertyView:
    active = item.active
    decoy = item.decoy
    return DecoyPropertyView(
        property_name=item.property_name,
        active_n=active.n,
        active_mean=active.mean,
        active_median=active.median,
        active_sample_sd=active.sample_sd,
        active_minimum=active.minimum,
        active_maximum=active.maximum,
        active_q1=active.q1,
        active_q3=active.q3,
        decoy_n=decoy.n,
        decoy_mean=decoy.mean,
        decoy_median=decoy.median,
        decoy_sample_sd=decoy.sample_sd,
        decoy_minimum=decoy.minimum,
        decoy_maximum=decoy.maximum,
        decoy_q1=decoy.q1,
        decoy_q3=decoy.q3,
        asmd=item.absolute_standardized_mean_difference,
        ks=item.ks_statistic,
        interpretation=item.interpretation,
    )


def _decoy_trace_view(item, selection: DecoySelectionResult) -> DecoyTraceView:
    similarities = tuple(
        selected.source_similarity
        for selected in selection.selected
        if selected.candidate_id == item.candidate_id
        and selected.source_active_id in item.selected_for_active_ids
    )
    return DecoyTraceView(
        source_row_number=item.source_row_number,
        candidate_id=item.candidate_id,
        outcome=item.outcome.value,
        source_active_ids=item.selected_for_active_ids,
        selected_source_similarities=similarities,
        maximum_similarity=item.maximum_similarity,
        most_similar_active_id=item.most_similar_active_id,
        failed_tolerances=item.failed_tolerances,
    )


def _pharmacophore_counts(result: PharmacophoreImportResult) -> dict[ResultState, int]:
    return {
        state: sum(item.result_state is state for item in result.observations)
        for state in ResultState
    }


def _gate_issues(command: DataQualityGateCommand) -> tuple[QualityIssueView, ...]:
    issues: list[QualityIssueView] = []
    if command.dataset_audit is not None:
        issues.extend(_dataset_issue_view(item) for item in command.dataset_audit.issues)
    if command.active_selection is not None:
        issues.extend(_selection_warning_view(item) for item in command.active_selection.warnings)
    if command.decoy_audit is not None:
        issues.extend(_decoy_issue_view(item) for item in command.decoy_audit.issues)
    if command.pharmacophore_import is not None:
        issues.extend(
            _pharmacophore_issue_view(item) for item in command.pharmacophore_import.issues
        )
        issues.extend(
            _missing_failed_issue(item.source_row_number, item.parent_molecule_id)
            for item in command.pharmacophore_import.observations
            if item.result_state is ResultState.MISSING_FAILED
        )
    return tuple(sorted(issues, key=lambda item: item.issue_id))


def _gate_counts(command: DataQualityGateCommand) -> dict[str, int]:
    active, decoy = _class_counts(command)
    imported = command.pharmacophore_import
    state_counts = (
        _pharmacophore_counts(imported)
        if imported is not None
        else {state: 0 for state in ResultState}
    )
    dataset = command.dataset_audit
    return {
        "active_count": active,
        "decoy_count": decoy,
        "hit_count": state_counts[ResultState.VALID_SCORE],
        "no_hit_count": state_counts[ResultState.NO_HIT],
        "missing_failed_count": state_counts[ResultState.MISSING_FAILED],
        "duplicate_id_count": 0
        if dataset is None
        else _affected_row_count(dataset, DatasetIssueCode.DUPLICATE_ID),
        "conflict_count": 0
        if dataset is None
        else _affected_row_count(dataset, DatasetIssueCode.CLASS_CONFLICT),
    }


def _class_counts(command: DataQualityGateCommand) -> tuple[int, int]:
    if command.dataset_audit is not None:
        return command.dataset_audit.active_count, command.dataset_audit.decoy_count
    if command.pharmacophore_import is None:
        return 0, 0
    classes = tuple(item.experimental_class for item in command.pharmacophore_import.observations)
    return (
        sum(item is DatasetClass.ACTIVE for item in classes),
        sum(item is DatasetClass.DECOY for item in classes),
    )


def _gate_digest(command: DataQualityGateCommand) -> str:
    payload = command.model_dump(mode="json", exclude={"project_root", "run_id"})
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(b"pharmvalidate.data-quality-gate\0" + encoded).hexdigest()


def _issue_id(
    source: str,
    code: str,
    rows: tuple[int, ...],
    molecule_ids: tuple[str, ...],
) -> str:
    payload = json.dumps(
        {"source": source, "code": code, "rows": rows, "molecule_ids": molecule_ids},
        sort_keys=True,
        separators=(",", ":"),
    )
    suffix = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"{source}.{code.lower()}.{suffix}"
