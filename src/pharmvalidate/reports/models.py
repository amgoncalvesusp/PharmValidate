from __future__ import annotations

import math
import re
from base64 import b64decode
from binascii import Error as Base64Error
from collections.abc import Mapping
from enum import Enum
from typing import Any, Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROC_AUC_METRIC_ID = "pharmvalidate.metric.roc_auc.v1"
ROC_AUC_CI95_METRIC_ID = "pharmvalidate.metric.roc_auc_ci95.v1"
AVERAGE_PRECISION_METRIC_ID = "pharmvalidate.metric.average_precision.v1"
PR_AUC_METRIC_ID = "pharmvalidate.metric.pr_auc_trapezoidal.v1"
BEDROC_METRIC_ID = "pharmvalidate.metric.bedroc.v1"
EF_METRIC_IDS = frozenset(
    {
        "pharmvalidate.metric.ef_1_percent.v1",
        "pharmvalidate.metric.ef_2_percent.v1",
        "pharmvalidate.metric.ef_5_percent.v1",
        "pharmvalidate.metric.ef_10_percent.v1",
    }
)
PR_METRIC_IDS = frozenset({AVERAGE_PRECISION_METRIC_ID, PR_AUC_METRIC_ID})
EARLY_RECOGNITION_METRIC_IDS = frozenset({BEDROC_METRIC_ID, *EF_METRIC_IDS})

_STABLE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$")
_WARNING_CODE = re.compile(r"^[A-Z][A-Z0-9_.:-]{0,95}$")
_SAFE_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._%()=+:/-]{0,79}$")
_MAX_EVIDENCE_ITEMS = 64
_MAX_ENCODED_IMAGE_LENGTH = 7_000_000
_PLAIN_TEXT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ReportModelT = TypeVar("_ReportModelT", bound="_RevalidatedReportModel")


class _RevalidatedReportModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
    )

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        del deep
        payload = self.model_dump(mode="json", round_trip=True)
        if update:
            payload.update(update)
        return type(self).model_validate(payload)


class InterpretationSeverity(str, Enum):
    INFORMATION = "information"
    CAUTION = "caution"
    LIMITATION = "limitation"


class InterpretationStatement(_RevalidatedReportModel):
    text: str = Field(max_length=500)
    severity: InterpretationSeverity
    evidence_refs: tuple[str, ...] = Field(max_length=32)
    limitation_refs: tuple[str, ...] = Field(default=(), max_length=32)

    @field_validator("text")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Interpretation text must not be blank.")
        if len(normalized) > 500:
            raise ValueError("Interpretation text must contain at most 500 characters.")
        if "{{" in normalized or "{%" in normalized:
            raise ValueError("Interpretation text cannot contain template expressions.")
        if normalized[-1] not in ".!?":
            raise ValueError("Interpretation text must be a complete sentence.")
        return normalized

    @field_validator("evidence_refs", "limitation_refs")
    @classmethod
    def _validate_references(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _unique_stable_ids(value, field_name="evidence references", allow_empty=True)

    @model_validator(mode="after")
    def _require_evidence(self) -> InterpretationStatement:
        if not self.evidence_refs:
            raise ValueError("Every interpretation requires at least one evidence reference.")
        if not set(self.limitation_refs) <= set(self.evidence_refs):
            raise ValueError("Limitation references must also be evidence references.")
        return self


class MetricEvidence(_RevalidatedReportModel):
    evidence_id: str
    metric_id: str
    display_label: str = Field(max_length=80)
    value: float

    @field_validator("evidence_id", "metric_id")
    @classmethod
    def _validate_ids(cls, value: str) -> str:
        return _stable_id(value)

    @field_validator("display_label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not _SAFE_LABEL.fullmatch(normalized):
            raise ValueError("Metric labels must use bounded plain-text characters.")
        return normalized

    @field_validator("value", mode="before")
    @classmethod
    def _strict_finite_value(cls, value: object) -> float:
        return _finite_real(value)

    @model_validator(mode="after")
    def _validate_metric_range(self) -> MetricEvidence:
        if self.metric_id in {ROC_AUC_METRIC_ID, *PR_METRIC_IDS, BEDROC_METRIC_ID}:
            if not 0.0 <= self.value <= 1.0:
                raise ValueError("Bounded ranking metrics must be within [0, 1].")
        elif self.metric_id in EF_METRIC_IDS and self.value < 0.0:
            raise ValueError("Enrichment factors cannot be negative.")
        return self


class IntervalEvidence(_RevalidatedReportModel):
    evidence_id: str
    metric_id: str
    display_label: str = Field(max_length=80)
    point_estimate: float
    lower: float
    upper: float

    @field_validator("evidence_id", "metric_id")
    @classmethod
    def _validate_ids(cls, value: str) -> str:
        return _stable_id(value)

    @field_validator("display_label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return MetricEvidence._validate_label(value)

    @field_validator("point_estimate", "lower", "upper", mode="before")
    @classmethod
    def _strict_finite_values(cls, value: object) -> float:
        return _finite_real(value)

    @model_validator(mode="after")
    def _validate_interval(self) -> IntervalEvidence:
        if not self.lower <= self.point_estimate <= self.upper:
            raise ValueError("Intervals require lower <= point_estimate <= upper.")
        if self.metric_id in {
            ROC_AUC_METRIC_ID,
            ROC_AUC_CI95_METRIC_ID,
            *PR_METRIC_IDS,
            BEDROC_METRIC_ID,
        } and not (0.0 <= self.lower <= self.upper <= 1.0):
            raise ValueError("Bounded metric intervals must remain within [0, 1].")
        return self

    @property
    def width(self) -> float:
        return self.upper - self.lower


class ClassCountEvidence(_RevalidatedReportModel):
    evidence_id: str
    active_count: int = Field(ge=1)
    decoy_count: int = Field(ge=1)
    total_count: int = Field(ge=2)
    active_fraction: float = Field(gt=0, lt=1)

    @field_validator("evidence_id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _stable_id(value)

    @field_validator("active_count", "decoy_count", "total_count", mode="before")
    @classmethod
    def _strict_counts(cls, value: object) -> int:
        if type(value) is not int:
            raise ValueError("Class counts must be true integers.")
        return value

    @field_validator("active_fraction", mode="before")
    @classmethod
    def _strict_fraction(cls, value: object) -> float:
        return _finite_real(value)

    @model_validator(mode="after")
    def _validate_derived_counts(self) -> ClassCountEvidence:
        if self.total_count != self.active_count + self.decoy_count:
            raise ValueError("Total count must equal active_count + decoy_count.")
        expected_fraction = self.active_count / self.total_count
        if not math.isclose(self.active_fraction, expected_fraction, rel_tol=0.0, abs_tol=1e-15):
            raise ValueError("Active fraction must match the class counts.")
        return self


class WarningEvidence(_RevalidatedReportModel):
    evidence_id: str
    code: str = Field(max_length=96)
    message: str = Field(max_length=500)

    @field_validator("evidence_id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _stable_id(value)

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not _WARNING_CODE.fullmatch(normalized):
            raise ValueError("Warning codes must be stable uppercase identifiers.")
        return normalized

    @field_validator("message")
    @classmethod
    def _validate_message(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("Warning messages must not be blank.")
        if len(normalized) > 500:
            raise ValueError("Warning messages must contain at most 500 characters.")
        return normalized


class InterpretationInput(_RevalidatedReportModel):
    roc_auc: MetricEvidence
    roc_auc_ci: IntervalEvidence
    pr_metric: MetricEvidence
    early_recognition_metrics: tuple[MetricEvidence, ...] = Field(min_length=2, max_length=8)
    class_counts: ClassCountEvidence
    robustness_intervals: tuple[IntervalEvidence, ...] = Field(min_length=1, max_length=8)
    dataset_warnings: tuple[WarningEvidence, ...] = Field(default=(), max_length=32)

    @field_validator("roc_auc", "pr_metric", mode="before")
    @classmethod
    def _revalidate_metric(cls, value: object) -> MetricEvidence:
        return _revalidate(MetricEvidence, value)

    @field_validator("roc_auc_ci", mode="before")
    @classmethod
    def _revalidate_auc_ci(cls, value: object) -> IntervalEvidence:
        return _revalidate(IntervalEvidence, value)

    @field_validator("class_counts", mode="before")
    @classmethod
    def _revalidate_counts(cls, value: object) -> ClassCountEvidence:
        return _revalidate(ClassCountEvidence, value)

    @field_validator("early_recognition_metrics", mode="before")
    @classmethod
    def _revalidate_early_metrics(cls, value: object) -> tuple[MetricEvidence, ...]:
        return _revalidate_sequence(MetricEvidence, value, field_name="early_recognition_metrics")

    @field_validator("robustness_intervals", mode="before")
    @classmethod
    def _revalidate_intervals(cls, value: object) -> tuple[IntervalEvidence, ...]:
        return _revalidate_sequence(IntervalEvidence, value, field_name="robustness_intervals")

    @field_validator("dataset_warnings", mode="before")
    @classmethod
    def _revalidate_warnings(cls, value: object) -> tuple[WarningEvidence, ...]:
        return _revalidate_sequence(WarningEvidence, value, field_name="dataset_warnings")

    @model_validator(mode="after")
    def _validate_evidence_contract(self) -> InterpretationInput:
        _validate_metric_roles(self)
        evidence_ids = self._ordered_evidence_ids()
        if len(evidence_ids) > _MAX_EVIDENCE_ITEMS:
            raise ValueError("Interpretation input exceeds the evidence item limit.")
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("Evidence IDs must be unique across the interpretation input.")
        if self.roc_auc.value != self.roc_auc_ci.point_estimate:
            raise ValueError("ROC-AUC point estimates must agree across evidence.")
        return self

    def _ordered_evidence_ids(self) -> tuple[str, ...]:
        return (
            self.roc_auc.evidence_id,
            self.roc_auc_ci.evidence_id,
            self.pr_metric.evidence_id,
            *(item.evidence_id for item in self.early_recognition_metrics),
            self.class_counts.evidence_id,
            *(item.evidence_id for item in self.robustness_intervals),
            *(item.evidence_id for item in self.dataset_warnings),
        )

    @property
    def evidence_ids(self) -> frozenset[str]:
        return frozenset(self._ordered_evidence_ids())


class ReportProvenanceItem(_RevalidatedReportModel):
    """Bounded plain-text provenance included in publication reports."""

    provenance_id: str
    label: str = Field(max_length=120)
    value: str = Field(max_length=2_000)

    @field_validator("provenance_id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _stable_id(value)

    @field_validator("label")
    @classmethod
    def _validate_label(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Provenance labels", maximum=120)

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Provenance values", maximum=2_000)


class ReportImage(_RevalidatedReportModel):
    """A bounded raster image embedded in a report without filesystem access."""

    image_id: str
    media_type: Literal["image/png", "image/tiff"]
    base64_data: str = Field(max_length=_MAX_ENCODED_IMAGE_LENGTH)
    alt_text: str = Field(max_length=240)
    caption: str = Field(max_length=500)

    @field_validator("image_id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _stable_id(value)

    @field_validator("alt_text")
    @classmethod
    def _validate_alt_text(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Image alternative text", maximum=240)

    @field_validator("caption")
    @classmethod
    def _validate_caption(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Image captions", maximum=500)

    @field_validator("base64_data")
    @classmethod
    def _validate_base64(cls, value: str) -> str:
        if not isinstance(value, str) or not value:
            raise ValueError("Report images require non-empty base64 data.")
        try:
            b64decode(value, validate=True)
        except (Base64Error, ValueError) as exc:
            raise ValueError("Report images require canonical base64 data.") from exc
        return value

    @model_validator(mode="after")
    def _validate_signature(self) -> ReportImage:
        payload = b64decode(self.base64_data, validate=True)
        signatures = {
            "image/png": (b"\x89PNG\r\n\x1a\n",),
            "image/tiff": (b"II*\x00", b"MM\x00*"),
        }
        if not any(payload.startswith(signature) for signature in signatures[self.media_type]):
            raise ValueError("Report image content does not match its declared media type.")
        return self


class ReportModel(_RevalidatedReportModel):
    """Validated, immutable semantic source for equivalent HTML and PDF reports."""

    report_id: str
    title: str = Field(max_length=240)
    project_name: str = Field(max_length=240)
    author_name: str = Field(max_length=160)
    affiliation: str = Field(max_length=160)
    software_version: str = Field(max_length=128)
    methodological_reference: str = Field(max_length=2_000)
    class_counts: ClassCountEvidence
    roc_auc_ci: IntervalEvidence
    warnings: tuple[WarningEvidence, ...] = Field(default=(), max_length=64)
    provenance_summary: tuple[ReportProvenanceItem, ...] = Field(min_length=1, max_length=64)
    full_provenance: tuple[ReportProvenanceItem, ...] = Field(default=(), max_length=500)
    plots: tuple[ReportImage, ...] = Field(min_length=1, max_length=8)

    @field_validator("report_id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        return _stable_id(value)

    @field_validator("title", "project_name")
    @classmethod
    def _validate_long_label(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Report labels", maximum=240)

    @field_validator("author_name", "affiliation")
    @classmethod
    def _validate_attribution(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Report attribution", maximum=160)

    @field_validator("software_version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Software versions", maximum=128)

    @field_validator("methodological_reference")
    @classmethod
    def _validate_reference(cls, value: str) -> str:
        return _bounded_plain_text(value, field_name="Methodological references", maximum=2_000)

    @field_validator("class_counts", mode="before")
    @classmethod
    def _revalidate_counts(cls, value: object) -> ClassCountEvidence:
        return _revalidate(ClassCountEvidence, value)

    @field_validator("roc_auc_ci", mode="before")
    @classmethod
    def _revalidate_auc_ci(cls, value: object) -> IntervalEvidence:
        return _revalidate(IntervalEvidence, value)

    @field_validator("warnings", mode="before")
    @classmethod
    def _revalidate_warnings(cls, value: object) -> tuple[WarningEvidence, ...]:
        return _revalidate_sequence(WarningEvidence, value, field_name="warnings")

    @field_validator("provenance_summary", "full_provenance", mode="before")
    @classmethod
    def _revalidate_provenance(cls, value: object) -> tuple[ReportProvenanceItem, ...]:
        return _revalidate_sequence(ReportProvenanceItem, value, field_name="provenance")

    @field_validator("plots", mode="before")
    @classmethod
    def _revalidate_plots(cls, value: object) -> tuple[ReportImage, ...]:
        return _revalidate_sequence(ReportImage, value, field_name="plots")

    @model_validator(mode="after")
    def _validate_report_contract(self) -> ReportModel:
        if self.roc_auc_ci.metric_id != ROC_AUC_CI95_METRIC_ID:
            raise ValueError("Report ROC-AUC intervals must use the stable CI metric ID.")
        ids = [item.provenance_id for item in self.provenance_summary]
        ids.extend(item.provenance_id for item in self.full_provenance)
        if len(ids) != len(set(ids)):
            raise ValueError("Report provenance IDs must be unique.")
        image_ids = tuple(item.image_id for item in self.plots)
        if len(image_ids) != len(set(image_ids)):
            raise ValueError("Report image IDs must be unique.")
        return self


def _validate_metric_roles(value: InterpretationInput) -> None:
    if value.roc_auc.metric_id != ROC_AUC_METRIC_ID:
        raise ValueError("roc_auc must use the stable ROC-AUC metric ID.")
    if value.roc_auc_ci.metric_id != ROC_AUC_CI95_METRIC_ID:
        raise ValueError("roc_auc_ci must use the stable ROC-AUC CI metric ID.")
    if value.pr_metric.metric_id not in PR_METRIC_IDS:
        raise ValueError("pr_metric must be Average Precision or trapezoidal PR-AUC evidence.")
    metric_ids = tuple(item.metric_id for item in value.early_recognition_metrics)
    if len(metric_ids) != len(set(metric_ids)):
        raise ValueError("Early-recognition metric IDs must be unique.")
    if not set(metric_ids) <= EARLY_RECOGNITION_METRIC_IDS:
        raise ValueError("Unsupported early-recognition metric evidence.")
    if BEDROC_METRIC_ID not in metric_ids or not (set(metric_ids) & EF_METRIC_IDS):
        raise ValueError("Early recognition requires BEDROC and at least one EF result.")


def _finite_real(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("Metric values must be finite real numbers without coercion.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError("Metric values must be finite real numbers without coercion.")
    return numeric


def _stable_id(value: str) -> str:
    if not isinstance(value, str) or not _STABLE_ID.fullmatch(value):
        raise ValueError("Evidence and metric IDs must be a stable identifier.")
    return value


def _bounded_plain_text(value: str, *, field_name: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be plain text.")
    normalized = " ".join(value.split())
    if not normalized or len(normalized) > maximum or _PLAIN_TEXT_CONTROL.search(normalized):
        raise ValueError(f"{field_name} must be non-empty bounded plain text.")
    return normalized


def _unique_stable_ids(
    value: tuple[str, ...], *, field_name: str, allow_empty: bool
) -> tuple[str, ...]:
    if not allow_empty and not value:
        raise ValueError(f"{field_name} cannot be empty.")
    normalized = tuple(_stable_id(item) for item in value)
    if len(normalized) != len(set(normalized)):
        raise ValueError(f"{field_name} must be unique.")
    return normalized


def _revalidate(model_type: type[_ReportModelT], value: object) -> _ReportModelT:
    payload = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    return model_type.model_validate(payload)


def _revalidate_sequence(
    model_type: type[_ReportModelT], value: object, *, field_name: str
) -> tuple[_ReportModelT, ...]:
    if not isinstance(value, list | tuple):
        raise ValueError(f"{field_name} must be a sequence.")
    return tuple(_revalidate(model_type, item) for item in value)


__all__ = [
    "AVERAGE_PRECISION_METRIC_ID",
    "BEDROC_METRIC_ID",
    "ClassCountEvidence",
    "EARLY_RECOGNITION_METRIC_IDS",
    "EF_METRIC_IDS",
    "InterpretationInput",
    "InterpretationSeverity",
    "InterpretationStatement",
    "IntervalEvidence",
    "MetricEvidence",
    "PR_AUC_METRIC_ID",
    "PR_METRIC_IDS",
    "ReportImage",
    "ReportModel",
    "ReportProvenanceItem",
    "ROC_AUC_CI95_METRIC_ID",
    "ROC_AUC_METRIC_ID",
    "WarningEvidence",
]
