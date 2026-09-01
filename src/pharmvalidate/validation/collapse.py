from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from enum import Enum

from pydantic import Field, field_serializer, field_validator, model_validator

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.pharmacophore import (
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)


class AggregationUnit(str, Enum):
    PARENT = "parent"
    MICROSPECIES = "microspecies"


class AggregationPolicy(FrozenDomainModel):
    analysis_unit: AggregationUnit = AggregationUnit.PARENT


class ParentPharmacophoreResult(FrozenDomainModel):
    parent_molecule_id: str
    group_microspecies_id: str | None = None
    experimental_class: DatasetClass | None = None
    score: float | None = None
    hit_status: HitStatus
    result_state: ResultState
    score_direction: ScoreDirection
    best_conformer_id: str | None = None
    best_microspecies_id: str | None = None
    best_stereoisomer_id: str | None = None
    selected_source_provenance: PharmacophoreSourceProvenance
    source_provenances: tuple[PharmacophoreSourceProvenance, ...]
    source_row_numbers: tuple[int, ...]
    observation_count: int = Field(ge=1)
    valid_score_count: int = Field(ge=0)
    no_hit_count: int = Field(ge=0)
    missing_failed_count: int = Field(ge=0)
    aggregation_policy: AggregationPolicy
    metadata: Mapping[str, object] = Field(default_factory=dict)

    @field_validator("parent_molecule_id", "group_microspecies_id")
    @classmethod
    def _normalize_identifiers(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Collapsed result identifiers must not be blank.")
        return normalized

    @field_validator("score", mode="before")
    @classmethod
    def _reject_boolean_score(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("Collapsed scores must be numeric, not boolean.")
        return value

    @field_validator("score")
    @classmethod
    def _require_finite_score(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("Collapsed scores must be finite JSON numbers.")
        return value

    @field_validator("metadata", mode="before")
    @classmethod
    def _freeze_metadata(cls, value: object) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @field_validator("metadata", mode="after")
    @classmethod
    def _refreeze_metadata(cls, value: Mapping[str, object]) -> Mapping[str, object]:
        return freeze_json_mapping(value, field_name="metadata")

    @model_validator(mode="after")
    def _validate_consistency(self) -> ParentPharmacophoreResult:
        counts = self.valid_score_count + self.no_hit_count + self.missing_failed_count
        if counts != self.observation_count or len(self.source_provenances) != counts:
            raise ValueError("Collapsed result count fields must cover every observation.")
        expected_rows = tuple(item.source_row_number for item in self.source_provenances)
        if self.source_row_numbers != expected_rows:
            raise ValueError("Collapsed source row numbers must match ordered source provenance.")
        if self.selected_source_provenance not in self.source_provenances:
            raise ValueError("Selected provenance must be one of the group source records.")
        if any(
            source.score_direction is not self.score_direction for source in self.source_provenances
        ):
            raise ValueError("Every source provenance must match the collapsed score direction.")
        if self.aggregation_policy.analysis_unit is AggregationUnit.PARENT:
            if self.group_microspecies_id is not None:
                raise ValueError("Parent analysis cannot expose a microspecies group key.")
        elif self.group_microspecies_id is None:
            raise ValueError("Microspecies analysis requires a microspecies group key.")
        self._validate_state()
        return self

    def _validate_state(self) -> None:
        lineage = (
            self.best_conformer_id,
            self.best_microspecies_id,
            self.best_stereoisomer_id,
        )
        if self.result_state is ResultState.VALID_SCORE:
            if self.score is None or self.hit_status is not HitStatus.HIT:
                raise ValueError("valid_score requires a score and hit status.")
            if self.valid_score_count < 1:
                raise ValueError("valid_score requires at least one valid observation.")
            if (
                self.aggregation_policy.analysis_unit is AggregationUnit.MICROSPECIES
                and self.best_microspecies_id != self.group_microspecies_id
            ):
                raise ValueError("The best microspecies must match its analysis group.")
            return
        if self.score is not None or any(item is not None for item in lineage):
            raise ValueError("Non-scored collapsed states cannot expose a score or best lineage.")
        if self.result_state is ResultState.NO_HIT:
            if (
                self.hit_status is not HitStatus.NO_HIT
                or self.no_hit_count != self.observation_count
            ):
                raise ValueError("no_hit requires every observation to be a completed no-hit.")
        elif (
            self.hit_status is not HitStatus.UNKNOWN
            or self.missing_failed_count < 1
            or self.valid_score_count != 0
        ):
            raise ValueError("missing_failed requires incomplete evidence and unknown hit status.")

    @field_serializer("metadata")
    def _serialize_metadata(self, value: Mapping[str, object]) -> object:
        return thaw_json_value(value)


def collapse_to_parent(
    observations: Sequence[PharmacophoreObservation],
    aggregation_policy: AggregationPolicy,
) -> list[ParentPharmacophoreResult]:
    """Collapse conformer observations into deterministic independent analysis units."""

    if not observations:
        raise ValueError("collapse_to_parent requires at least one observation.")
    if any(not isinstance(item, PharmacophoreObservation) for item in observations):
        raise TypeError("Every input must be a PharmacophoreObservation.")
    _reject_duplicate_provenance(observations)

    groups: defaultdict[tuple[str, str | None], list[PharmacophoreObservation]] = defaultdict(list)
    for observation in observations:
        microspecies = _group_microspecies(observation, aggregation_policy)
        groups[(observation.parent_molecule_id, microspecies)].append(observation)

    ordered_keys = sorted(groups, key=_group_sort_key)
    return [
        _collapse_group(groups[key], aggregation_policy, group_microspecies_id=key[1])
        for key in ordered_keys
    ]


def _group_microspecies(
    observation: PharmacophoreObservation,
    policy: AggregationPolicy,
) -> str | None:
    if policy.analysis_unit is AggregationUnit.PARENT:
        return None
    if observation.microspecies_id is None:
        raise ValueError("Per-microspecies analysis requires every microspecies identifier.")
    return observation.microspecies_id


def _group_sort_key(key: tuple[str, str | None]) -> tuple[str, int, str]:
    parent, microspecies = key
    return parent, int(microspecies is not None), microspecies or ""


def _collapse_group(
    observations: list[PharmacophoreObservation],
    policy: AggregationPolicy,
    *,
    group_microspecies_id: str | None,
) -> ParentPharmacophoreResult:
    ordered = sorted(observations, key=_provenance_sort_key)
    direction = _one_direction(ordered)
    experimental_class = _one_experimental_class(ordered)
    valid = [item for item in ordered if item.result_state is ResultState.VALID_SCORE]
    no_hit_count = sum(item.result_state is ResultState.NO_HIT for item in ordered)
    missing_count = sum(item.result_state is ResultState.MISSING_FAILED for item in ordered)

    winner = _best_valid(valid, direction) if valid else None
    state, hit_status, selected = _collapsed_state(ordered, winner)
    return ParentPharmacophoreResult(
        parent_molecule_id=ordered[0].parent_molecule_id,
        group_microspecies_id=group_microspecies_id,
        experimental_class=experimental_class,
        score=winner.score if winner is not None else None,
        hit_status=hit_status,
        result_state=state,
        score_direction=direction,
        best_conformer_id=winner.conformer_id if winner is not None else None,
        best_microspecies_id=winner.microspecies_id if winner is not None else None,
        best_stereoisomer_id=winner.stereoisomer_id if winner is not None else None,
        selected_source_provenance=selected.source_provenance,
        source_provenances=tuple(item.source_provenance for item in ordered),
        source_row_numbers=tuple(item.source_row_number for item in ordered),
        observation_count=len(ordered),
        valid_score_count=len(valid),
        no_hit_count=no_hit_count,
        missing_failed_count=missing_count,
        aggregation_policy=policy,
        metadata={"tie_breaker": "source_provenance_then_lineage"},
    )


def _one_direction(observations: list[PharmacophoreObservation]) -> ScoreDirection:
    directions = {item.score_direction for item in observations}
    if len(directions) != 1:
        raise ValueError("A collapsed group cannot contain mixed score directions.")
    return next(iter(directions))


def _one_experimental_class(
    observations: list[PharmacophoreObservation],
) -> DatasetClass | None:
    classes = {item.experimental_class for item in observations if item.experimental_class}
    if len(classes) > 1:
        raise ValueError("A collapsed group cannot contain contradictory experimental classes.")
    return next(iter(classes), None)


def _best_valid(
    observations: list[PharmacophoreObservation],
    direction: ScoreDirection,
) -> PharmacophoreObservation:
    reverse = direction is ScoreDirection.HIGHER_IS_BETTER
    ranked = sorted(observations, key=lambda item: item.score or 0.0, reverse=reverse)
    best_score = ranked[0].score
    tied = [item for item in observations if item.score == best_score]
    return min(tied, key=_provenance_sort_key)


def _collapsed_state(
    ordered: list[PharmacophoreObservation],
    winner: PharmacophoreObservation | None,
) -> tuple[ResultState, HitStatus, PharmacophoreObservation]:
    if winner is not None:
        return ResultState.VALID_SCORE, HitStatus.HIT, winner
    missing = [item for item in ordered if item.result_state is ResultState.MISSING_FAILED]
    if missing:
        return ResultState.MISSING_FAILED, HitStatus.UNKNOWN, missing[0]
    return ResultState.NO_HIT, HitStatus.NO_HIT, ordered[0]


def _provenance_sort_key(observation: PharmacophoreObservation) -> tuple[object, ...]:
    source = observation.source_provenance
    return (
        source.source_path,
        source.source_sha256,
        source.sheet_name or "",
        source.source_row_number,
        observation.microspecies_id or "",
        observation.stereoisomer_id or "",
        observation.conformer_id or "",
    )


def _reject_duplicate_provenance(observations: Sequence[PharmacophoreObservation]) -> None:
    identities = [
        (
            item.source_provenance.source_path,
            item.source_provenance.source_sha256,
            item.source_provenance.sheet_name,
            item.source_row_number,
        )
        for item in observations
    ]
    if len(identities) != len(set(identities)):
        raise ValueError("Input contains duplicate source provenance records.")


__all__ = [
    "AggregationPolicy",
    "AggregationUnit",
    "ParentPharmacophoreResult",
    "collapse_to_parent",
]
