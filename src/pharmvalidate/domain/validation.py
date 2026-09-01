from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from copy import deepcopy
from enum import Enum
from hashlib import sha256
from hmac import compare_digest
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from pharmvalidate.validation.collapse import AggregationUnit, ParentPharmacophoreResult

from .datasets import DatasetClass
from .ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from .pharmacophore import ResultState, ScoreDirection
from .warnings import WarningCode

VALIDATION_INPUT_SCHEMA_VERSION = "1"
ROC_RESULT_SCHEMA_VERSION = "1"
THRESHOLD_RESULT_SCHEMA_VERSION = "1"
ROC_CURVE_METRIC_ID = "pharmvalidate.metric.roc_curve.v1"
ROC_AUC_METRIC_ID = "pharmvalidate.metric.roc_auc.v1"
CLASSIFICATION_METRIC_FAMILY_ID = "classification-threshold-v1"
SCORE_DIRECTION_DIAGNOSTIC_VERSION = "1"
SCORE_DIRECTION_SUSPECT_REQUESTED_AUC_MAX = 0.25
SCORE_DIRECTION_SUSPECT_OPPOSITE_AUC_MIN = 0.75


class RevalidatedFrozenModel(FrozenDomainModel):
    """Frozen persisted model whose copies pass the complete validation boundary."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
        hide_input_in_errors=True,
    )

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        payload = self.model_dump(mode="json", round_trip=True)
        if update:
            payload.update(
                {key: _json_ready_update(value, deep=deep) for key, value in update.items()}
            )
        return type(self).model_validate(payload)


class ValidationWarningCode(str, Enum):
    MISSING_FAILED_EXCLUDED = "MISSING_FAILED_EXCLUDED"
    UNDEFINED_METRIC = "UNDEFINED_METRIC"


class ValidationWarning(RevalidatedFrozenModel):
    code: WarningCode | ValidationWarningCode
    message: str
    affected_parent_ids: tuple[str, ...] = ()
    details: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("message")
    @classmethod
    def _require_message(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Validation warning messages must not be blank.")
        return normalized

    @field_validator("affected_parent_ids")
    @classmethod
    def _validate_parent_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _normalized_unique_ids(value, field_name="affected_parent_ids", allow_empty=True)

    @field_validator("details", mode="before")
    @classmethod
    def _freeze_details(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_validator("details", mode="after")
    @classmethod
    def _refreeze_details(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="details")

    @field_serializer("details")
    def _serialize_details(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


class ValidationSample(RevalidatedFrozenModel):
    parent_molecule_id: str
    experimental_class: DatasetClass
    result_state: ResultState
    score: float | None
    score_direction: ScoreDirection
    source_result: ParentPharmacophoreResult

    @field_validator("parent_molecule_id")
    @classmethod
    def _normalize_parent_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Parent molecule IDs must not be blank.")
        return normalized

    @field_validator("score", mode="before")
    @classmethod
    def _reject_boolean_score(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Validation scores must be numeric, not boolean.")
        return value

    @field_validator("score")
    @classmethod
    def _finite_score(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Validation scores must be finite JSON numbers.")
        return value

    @field_validator("source_result", mode="before")
    @classmethod
    def _revalidate_source(cls, value: object) -> ParentPharmacophoreResult:
        payload = (
            value.model_dump(mode="json") if isinstance(value, ParentPharmacophoreResult) else value
        )
        return ParentPharmacophoreResult.model_validate(payload)

    @model_validator(mode="after")
    def _match_source_result(self) -> ValidationSample:
        source = self.source_result
        if source.aggregation_policy.analysis_unit is not AggregationUnit.PARENT:
            raise ValueError("Validation samples must be collapsed at parent-molecule level.")
        expected = (
            source.parent_molecule_id,
            source.experimental_class,
            source.result_state,
            source.score,
            source.score_direction,
        )
        actual = (
            self.parent_molecule_id,
            self.experimental_class,
            self.result_state,
            self.score,
            self.score_direction,
        )
        if source.experimental_class is None:
            raise ValueError("Every validation sample requires an experimental class.")
        if actual != expected:
            raise ValueError("Validation sample fields must match collapsed source evidence.")
        return self

    @classmethod
    def from_parent_result(cls, result: ParentPharmacophoreResult) -> ValidationSample:
        if result.experimental_class is None:
            raise ValueError("Every validation sample requires an experimental class.")
        return cls(
            parent_molecule_id=result.parent_molecule_id,
            experimental_class=result.experimental_class,
            result_state=result.result_state,
            score=result.score,
            score_direction=result.score_direction,
            source_result=result,
        )


class ValidationInput(RevalidatedFrozenModel):
    samples: tuple[ValidationSample, ...]
    sample_count: int = Field(ge=1)
    valid_score_count: int = Field(ge=0)
    no_hit_count: int = Field(ge=0)
    missing_failed_count: int = Field(ge=0)
    active_count: int = Field(ge=0)
    decoy_count: int = Field(ge=0)
    score_direction: ScoreDirection
    schema_version: Literal["1"] = VALIDATION_INPUT_SCHEMA_VERSION
    input_evidence_sha256: str

    @field_validator("samples", mode="before")
    @classmethod
    def _revalidate_and_order_samples(cls, value: object) -> tuple[ValidationSample, ...]:
        if not isinstance(value, list | tuple) or not value:
            raise ValueError("Validation input requires at least one sample.")
        samples = []
        for item in value:
            payload = item.model_dump(mode="json") if isinstance(item, ValidationSample) else item
            samples.append(ValidationSample.model_validate(payload))
        return tuple(sorted(samples, key=lambda item: item.parent_molecule_id))

    @field_validator("input_evidence_sha256")
    @classmethod
    def _validate_digest(cls, value: str) -> str:
        normalized = value.lower()
        if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
            raise ValueError("input_evidence_sha256 must be a SHA-256 hexadecimal digest.")
        return normalized

    @model_validator(mode="after")
    def _validate_derived_input(self) -> ValidationInput:
        identifiers = tuple(sample.parent_molecule_id for sample in self.samples)
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Parent molecule IDs must be unique independent samples.")
        directions = {sample.score_direction for sample in self.samples}
        if directions != {self.score_direction}:
            raise ValueError("Every validation sample must use the declared score direction.")
        expected = _validation_input_derived(self.samples)
        actual = (
            self.sample_count,
            self.valid_score_count,
            self.no_hit_count,
            self.missing_failed_count,
            self.active_count,
            self.decoy_count,
        )
        if actual != expected:
            raise ValueError("Validation input derived counts do not match source samples.")
        digest = calculate_validation_input_sha256(self.samples)
        if not compare_digest(self.input_evidence_sha256, digest):
            raise ValueError("Validation input evidence fingerprint does not match source samples.")
        return self

    @classmethod
    def from_parent_results(cls, results: Sequence[ParentPharmacophoreResult]) -> ValidationInput:
        samples = tuple(ValidationSample.from_parent_result(result) for result in results)
        if not samples:
            raise ValueError("Validation input requires at least one collapsed result.")
        ordered = tuple(sorted(samples, key=lambda item: item.parent_molecule_id))
        counts = _validation_input_derived(ordered)
        directions = {sample.score_direction for sample in ordered}
        if len(directions) != 1:
            raise ValueError("Validation samples cannot mix score directions.")
        return cls(
            samples=ordered,
            sample_count=counts[0],
            valid_score_count=counts[1],
            no_hit_count=counts[2],
            missing_failed_count=counts[3],
            active_count=counts[4],
            decoy_count=counts[5],
            score_direction=next(iter(directions)),
            input_evidence_sha256=calculate_validation_input_sha256(ordered),
        )


class RocPoint(RevalidatedFrozenModel):
    threshold: float | None
    tp: int = Field(ge=0)
    fp: int = Field(ge=0)
    tn: int = Field(ge=0)
    fn: int = Field(ge=0)
    true_positive_rate: float
    false_positive_rate: float
    specificity: float
    precision: float | None

    @field_validator("threshold", mode="before")
    @classmethod
    def _reject_boolean_threshold(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("ROC thresholds must be numeric, not boolean.")
        return value

    @field_validator(
        "threshold", "true_positive_rate", "false_positive_rate", "specificity", "precision"
    )
    @classmethod
    def _finite_values(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("ROC values must be finite JSON numbers.")
        return value

    @model_validator(mode="after")
    def _validate_rates(self) -> RocPoint:
        expected = _rates_from_counts(self.tp, self.fp, self.tn, self.fn)
        actual = (
            self.true_positive_rate,
            self.false_positive_rate,
            self.specificity,
            self.precision,
        )
        if actual != expected:
            raise ValueError("ROC point rates must be derived from its confusion counts.")
        return self

    @property
    def tpr(self) -> float:
        return self.true_positive_rate

    @property
    def fpr(self) -> float:
        return self.false_positive_rate


class RocResult(RevalidatedFrozenModel):
    input_data: ValidationInput
    points: tuple[RocPoint, ...]
    requested_direction_auc: float
    opposite_direction_auc: float
    positive_count: int = Field(ge=1)
    negative_count: int = Field(ge=1)
    ranked_sample_count: int = Field(ge=2)
    excluded_missing_failed_ids: tuple[str, ...]
    warnings: tuple[ValidationWarning, ...]
    metric_ids: tuple[
        Literal["pharmvalidate.metric.roc_curve.v1", "pharmvalidate.metric.roc_auc.v1"],
        Literal["pharmvalidate.metric.roc_curve.v1", "pharmvalidate.metric.roc_auc.v1"],
    ]
    schema_version: Literal["1"] = ROC_RESULT_SCHEMA_VERSION
    diagnostic_policy_version: Literal["1"] = SCORE_DIRECTION_DIAGNOSTIC_VERSION
    diagnostic_parameters: Mapping[str, object]

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_input(cls, value: object) -> ValidationInput:
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator("points", mode="before")
    @classmethod
    def _revalidate_points(cls, value: object) -> tuple[RocPoint, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("ROC points must be a sequence.")
        return tuple(
            RocPoint.model_validate(
                item.model_dump(mode="json") if isinstance(item, RocPoint) else item
            )
            for item in value
        )

    @field_validator("warnings", mode="before")
    @classmethod
    def _revalidate_warnings(cls, value: object) -> tuple[ValidationWarning, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("ROC warnings must be a sequence.")
        return tuple(
            ValidationWarning.model_validate(
                item.model_dump(mode="json") if isinstance(item, ValidationWarning) else item
            )
            for item in value
        )

    @field_validator("requested_direction_auc", "opposite_direction_auc")
    @classmethod
    def _validate_auc(cls, value: float) -> float:
        if not math.isfinite(value) or not 0.0 <= value <= 1.0:
            raise ValueError("ROC-AUC values must be finite and within [0, 1].")
        return value

    @field_validator("excluded_missing_failed_ids")
    @classmethod
    def _validate_excluded(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _normalized_unique_ids(
            value, field_name="excluded_missing_failed_ids", allow_empty=True
        )

    @field_validator("diagnostic_parameters", mode="before")
    @classmethod
    def _freeze_diagnostic_parameters(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="diagnostic_parameters")

    @field_validator("diagnostic_parameters", mode="after")
    @classmethod
    def _refreeze_diagnostic_parameters(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="diagnostic_parameters")

    @field_serializer("diagnostic_parameters")
    def _serialize_diagnostic_parameters(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)

    @model_validator(mode="after")
    def _validate_roc_derivation(self) -> RocResult:
        from pharmvalidate.validation.roc import _derive_roc_payload

        expected = _derive_roc_payload(self.input_data)
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"ROC {field_name} must match its derived input evidence.")
        return self


class ClassificationSource(str, Enum):
    EXPLICIT_PREDICTIONS = "explicit_predictions"
    SCORE_THRESHOLD = "score_threshold"
    HIT_STATUS = "hit_status"


class ConfusionMetrics(RevalidatedFrozenModel):
    source: ClassificationSource
    input_data: ValidationInput | None = None
    parent_molecule_ids: tuple[str, ...]
    experimental_labels: tuple[DatasetClass, ...]
    predicted_positive: tuple[bool, ...]
    excluded_missing_failed_ids: tuple[str, ...] = ()
    threshold: float | None = None
    score_direction: ScoreDirection | None = None
    tp: int = Field(ge=0)
    tn: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    sensitivity: float | None
    specificity: float | None
    precision: float | None
    negative_predictive_value: float | None
    accuracy: float | None
    balanced_accuracy: float | None
    f1: float | None
    matthews_correlation_coefficient: float | None
    false_positive_rate: float | None
    false_negative_rate: float | None
    youden_j: float | None
    undefined_metrics: tuple[str, ...]
    warnings: tuple[ValidationWarning, ...]
    metric_family_id: Literal["classification-threshold-v1"] = CLASSIFICATION_METRIC_FAMILY_ID

    @field_validator("input_data", mode="before")
    @classmethod
    def _revalidate_optional_input(cls, value: object) -> ValidationInput | None:
        if value is None:
            return None
        payload = value.model_dump(mode="json") if isinstance(value, ValidationInput) else value
        return ValidationInput.model_validate(payload)

    @field_validator("parent_molecule_ids")
    @classmethod
    def _validate_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _normalized_unique_ids(value, field_name="parent_molecule_ids", allow_empty=False)

    @field_validator("predicted_positive", mode="before")
    @classmethod
    def _strict_predictions(cls, value: object) -> object:
        if not isinstance(value, list | tuple) or any(not isinstance(item, bool) for item in value):
            raise ValueError("predicted_positive must contain strict boolean values.")
        return value

    @field_validator("threshold", mode="before")
    @classmethod
    def _strict_threshold(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Classification thresholds must be numeric, not boolean.")
        return value

    @field_validator(
        "threshold",
        "sensitivity",
        "specificity",
        "precision",
        "negative_predictive_value",
        "accuracy",
        "balanced_accuracy",
        "f1",
        "matthews_correlation_coefficient",
        "false_positive_rate",
        "false_negative_rate",
        "youden_j",
    )
    @classmethod
    def _finite_metrics(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Classification values must be finite JSON numbers.")
        return value

    @field_validator("excluded_missing_failed_ids")
    @classmethod
    def _validate_missing_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _normalized_unique_ids(
            value, field_name="excluded_missing_failed_ids", allow_empty=True
        )

    @field_validator("warnings", mode="before")
    @classmethod
    def _validate_warnings(cls, value: object) -> tuple[ValidationWarning, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("Classification warnings must be a sequence.")
        return tuple(
            ValidationWarning.model_validate(
                item.model_dump(mode="json") if isinstance(item, ValidationWarning) else item
            )
            for item in value
        )

    @model_validator(mode="after")
    def _validate_classification_derivation(self) -> ConfusionMetrics:
        from pharmvalidate.validation.classification import (
            _classification_evidence,
            _derive_confusion_payload,
        )

        if not (
            len(self.parent_molecule_ids)
            == len(self.experimental_labels)
            == len(self.predicted_positive)
        ):
            raise ValueError("Classification evidence arrays must have equal lengths.")
        if set(self.parent_molecule_ids).intersection(self.excluded_missing_failed_ids):
            raise ValueError("Included and excluded parent IDs must be disjoint.")
        if self.source is ClassificationSource.SCORE_THRESHOLD:
            if self.input_data is None or self.threshold is None or self.score_direction is None:
                raise ValueError("Score-threshold classification requires threshold and direction.")
        elif self.source is ClassificationSource.HIT_STATUS:
            if self.input_data is None:
                raise ValueError("Hit-status classification requires validation input evidence.")
            if self.threshold is not None or self.score_direction is not None:
                raise ValueError("Hit-status classification cannot carry threshold metadata.")
        elif (
            self.input_data is not None
            or self.threshold is not None
            or self.score_direction is not None
        ):
            raise ValueError("Only score-threshold classification may carry threshold metadata.")
        if self.input_data is not None:
            evidence = _classification_evidence(self.input_data, self.source, self.threshold)
            actual_evidence = (
                self.parent_molecule_ids,
                self.experimental_labels,
                self.predicted_positive,
                self.excluded_missing_failed_ids,
                self.score_direction,
            )
            if actual_evidence != evidence:
                raise ValueError("Classification evidence must be derived from validation input.")
        expected = _derive_confusion_payload(
            self.parent_molecule_ids,
            self.experimental_labels,
            self.predicted_positive,
            excluded_missing_failed_ids=self.excluded_missing_failed_ids,
        )
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"Classification {field_name} must match its derived evidence.")
        return self

    @property
    def npv(self) -> float | None:
        return self.negative_predictive_value

    @property
    def mcc(self) -> float | None:
        return self.matthews_correlation_coefficient

    @property
    def fpr(self) -> float | None:
        return self.false_positive_rate

    @property
    def fnr(self) -> float | None:
        return self.false_negative_rate


class ThresholdMode(str, Enum):
    USER_DEFINED = "user_defined"
    YOUDEN_J = "youden_j"
    MAX_BALANCED_ACCURACY = "max_balanced_accuracy"
    MAX_F1 = "max_f1"


class ThresholdCandidate(RevalidatedFrozenModel):
    threshold: float
    objective_value: float | None
    tp: int = Field(ge=0)
    tn: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    sensitivity: float | None

    @field_validator("threshold", "objective_value", mode="before")
    @classmethod
    def _reject_boolean(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Threshold candidate values must be numeric, not boolean.")
        return value

    @field_validator("threshold", "objective_value", "sensitivity")
    @classmethod
    def _finite_candidate(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Threshold candidate values must be finite JSON numbers.")
        return value

    @model_validator(mode="after")
    def _validate_sensitivity(self) -> ThresholdCandidate:
        expected = self.tp / (self.tp + self.fn) if self.tp + self.fn else None
        if self.sensitivity != expected:
            raise ValueError("Threshold candidate sensitivity must match its counts.")
        return self


class ThresholdResult(RevalidatedFrozenModel):
    roc_result: RocResult
    mode: ThresholdMode
    user_threshold: float | None
    threshold: float
    objective_name: str | None
    objective_value: float | None
    metrics: ConfusionMetrics
    candidates: tuple[ThresholdCandidate, ...]
    tie_break_rule: str
    schema_version: Literal["1"] = THRESHOLD_RESULT_SCHEMA_VERSION

    @field_validator("roc_result", mode="before")
    @classmethod
    def _revalidate_roc(cls, value: object) -> RocResult:
        payload = value.model_dump(mode="json") if isinstance(value, RocResult) else value
        return RocResult.model_validate(payload)

    @field_validator("metrics", mode="before")
    @classmethod
    def _revalidate_metrics(cls, value: object) -> ConfusionMetrics:
        payload = value.model_dump(mode="json") if isinstance(value, ConfusionMetrics) else value
        return ConfusionMetrics.model_validate(payload)

    @field_validator("candidates", mode="before")
    @classmethod
    def _revalidate_candidates(cls, value: object) -> tuple[ThresholdCandidate, ...]:
        if not isinstance(value, list | tuple) or not value:
            raise ValueError("Threshold results require at least one candidate.")
        return tuple(
            ThresholdCandidate.model_validate(
                item.model_dump(mode="json") if isinstance(item, ThresholdCandidate) else item
            )
            for item in value
        )

    @field_validator("user_threshold", "threshold", "objective_value", mode="before")
    @classmethod
    def _reject_boolean_values(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Threshold values must be numeric, not boolean.")
        return value

    @field_validator("user_threshold", "threshold", "objective_value")
    @classmethod
    def _finite_threshold_values(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Threshold values must be finite JSON numbers.")
        return value

    @field_validator("tie_break_rule")
    @classmethod
    def _require_tie_break_rule(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Threshold tie-break rule must not be blank.")
        return value.strip()

    @model_validator(mode="after")
    def _validate_threshold_derivation(self) -> ThresholdResult:
        from pharmvalidate.validation.thresholds import _derive_threshold_payload

        expected = _derive_threshold_payload(self.roc_result, self.mode, self.user_threshold)
        for field_name, expected_value in expected.items():
            if getattr(self, field_name) != expected_value:
                raise ValueError(f"Threshold {field_name} must match its derived ROC evidence.")
        return self


def calculate_validation_input_sha256(samples: Sequence[ValidationSample]) -> str:
    payload = {
        "domain": "pharmvalidate.validation-input",
        "schema_version": VALIDATION_INPUT_SCHEMA_VERSION,
        "samples": [
            {
                "parent_molecule_id": sample.parent_molecule_id,
                "experimental_class": sample.experimental_class.value,
                "result_state": sample.result_state.value,
                "score": sample.score,
                "score_direction": sample.score_direction.value,
                "collapsed_input_evidence_sha256": sample.source_result.input_evidence_sha256,
            }
            for sample in sorted(samples, key=lambda item: item.parent_molecule_id)
        ],
    }
    encoded = json.dumps(
        payload, allow_nan=False, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    return sha256(b"pharmvalidate.validation-input\x00" + encoded).hexdigest()


def _validation_input_derived(
    samples: Sequence[ValidationSample],
) -> tuple[int, int, int, int, int, int]:
    return (
        len(samples),
        sum(sample.result_state is ResultState.VALID_SCORE for sample in samples),
        sum(sample.result_state is ResultState.NO_HIT for sample in samples),
        sum(sample.result_state is ResultState.MISSING_FAILED for sample in samples),
        sum(sample.experimental_class is DatasetClass.ACTIVE for sample in samples),
        sum(sample.experimental_class is DatasetClass.DECOY for sample in samples),
    )


def _rates_from_counts(
    tp: int, fp: int, tn: int, fn: int
) -> tuple[float, float, float, float | None]:
    positive_count = tp + fn
    negative_count = fp + tn
    predicted_positive = tp + fp
    if positive_count == 0 or negative_count == 0:
        raise ValueError("ROC points require both experimental classes.")
    return (
        tp / positive_count,
        fp / negative_count,
        tn / negative_count,
        tp / predicted_positive if predicted_positive else None,
    )


def _normalized_unique_ids(
    values: Sequence[str], *, field_name: str, allow_empty: bool
) -> tuple[str, ...]:
    normalized = tuple(value.strip() for value in values)
    if not allow_empty and not normalized:
        raise ValueError(f"{field_name} must not be empty.")
    if any(not value for value in normalized):
        raise ValueError(f"{field_name} must not contain blank IDs.")
    if tuple(sorted(set(normalized))) != normalized:
        raise ValueError(f"{field_name} must be sorted and contain unique IDs.")
    return normalized


def _json_ready_update(value: object, *, deep: bool) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", round_trip=True)
    if isinstance(value, Mapping):
        return {key: _json_ready_update(item, deep=deep) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return [_json_ready_update(item, deep=deep) for item in value]
    return deepcopy(value) if deep else value


__all__ = [
    "CLASSIFICATION_METRIC_FAMILY_ID",
    "ConfusionMetrics",
    "RocPoint",
    "RocResult",
    "SCORE_DIRECTION_DIAGNOSTIC_VERSION",
    "SCORE_DIRECTION_SUSPECT_OPPOSITE_AUC_MIN",
    "SCORE_DIRECTION_SUSPECT_REQUESTED_AUC_MAX",
    "ThresholdCandidate",
    "ThresholdMode",
    "ThresholdResult",
    "ValidationInput",
    "ValidationSample",
    "ValidationWarning",
    "ValidationWarningCode",
    "calculate_validation_input_sha256",
]
