from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from enum import Enum
from hashlib import sha256
from hmac import compare_digest
from typing import Any, Literal, Self

from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator

from pharmvalidate.domain.datasets import DatasetClass
from pharmvalidate.domain.ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value
from pharmvalidate.domain.pharmacophore import (
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)

INPUT_EVIDENCE_SCHEMA_VERSION = "1"
_INPUT_EVIDENCE_DOMAIN = "pharmvalidate.parent-collapse.input-evidence"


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
    source_observations: tuple[PharmacophoreObservation, ...]
    source_provenances: tuple[PharmacophoreSourceProvenance, ...]
    source_row_numbers: tuple[int, ...]
    observation_count: int = Field(ge=1)
    valid_score_count: int = Field(ge=0)
    no_hit_count: int = Field(ge=0)
    missing_failed_count: int = Field(ge=0)
    aggregation_policy: AggregationPolicy
    input_evidence_schema_version: Literal["1"]
    input_evidence_sha256: str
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

    @field_validator("input_evidence_sha256")
    @classmethod
    def _validate_input_evidence_sha256(cls, value: str) -> str:
        normalized = value.lower()
        if len(normalized) != 64 or any(
            character not in "0123456789abcdef" for character in normalized
        ):
            raise ValueError("input_evidence_sha256 must be a SHA-256 hexadecimal digest.")
        return normalized

    @field_validator("source_observations", mode="before")
    @classmethod
    def _revalidate_source_observations(
        cls,
        value: object,
    ) -> tuple[PharmacophoreObservation, ...]:
        if not isinstance(value, list | tuple):
            raise ValueError("source_observations must be a sequence.")
        validated: list[PharmacophoreObservation] = []
        for item in value:
            payload = (
                item.model_dump(mode="json") if isinstance(item, PharmacophoreObservation) else item
            )
            validated.append(PharmacophoreObservation.model_validate(payload))
        return tuple(validated)

    @field_validator("aggregation_policy", mode="before")
    @classmethod
    def _revalidate_policy(cls, value: object) -> AggregationPolicy:
        payload = value.model_dump(mode="json") if isinstance(value, AggregationPolicy) else value
        return AggregationPolicy.model_validate(payload)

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
        observations = list(self.source_observations)
        _reject_duplicate_provenance(observations)
        _validate_evidence_members(observations, self.aggregation_policy)
        if tuple(sorted(observations, key=_provenance_sort_key)) != self.source_observations:
            raise ValueError("Source observations must retain deterministic order.")
        expected_fingerprint = calculate_input_evidence_sha256(
            observations,
            self.aggregation_policy,
        )
        if not compare_digest(self.input_evidence_sha256, expected_fingerprint):
            raise ValueError("Collapsed input evidence fingerprint does not match its inputs.")
        counts = self.valid_score_count + self.no_hit_count + self.missing_failed_count
        if (
            counts != self.observation_count
            or len(self.source_provenances) != counts
            or len(self.source_observations) != counts
        ):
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
        self._validate_against_observations()
        return self

    def _validate_against_observations(self) -> None:
        observations = list(self.source_observations)
        expected = _derived_values(observations, self.aggregation_policy)
        comparisons = (
            ("parent molecule", self.parent_molecule_id, expected["parent_molecule_id"]),
            ("microspecies group", self.group_microspecies_id, expected["group_microspecies_id"]),
            ("experimental class", self.experimental_class, expected["experimental_class"]),
            ("score", self.score, expected["score"]),
            ("hit status", self.hit_status, expected["hit_status"]),
            ("result state", self.result_state, expected["result_state"]),
            ("score direction", self.score_direction, expected["score_direction"]),
            ("best conformer", self.best_conformer_id, expected["best_conformer_id"]),
            ("best microspecies", self.best_microspecies_id, expected["best_microspecies_id"]),
            ("best stereoisomer", self.best_stereoisomer_id, expected["best_stereoisomer_id"]),
            (
                "selected source provenance",
                self.selected_source_provenance,
                expected["selected_source_provenance"],
            ),
            ("source provenance", self.source_provenances, expected["source_provenances"]),
            ("source row", self.source_row_numbers, expected["source_row_numbers"]),
            ("observation count", self.observation_count, expected["observation_count"]),
            ("valid score count", self.valid_score_count, expected["valid_score_count"]),
            ("no-hit count", self.no_hit_count, expected["no_hit_count"]),
            (
                "missing/failed count",
                self.missing_failed_count,
                expected["missing_failed_count"],
            ),
            ("metadata", self.metadata, expected["metadata"]),
        )
        for label, actual, derived in comparisons:
            if actual != derived:
                raise ValueError(f"Collapsed {label} does not match source observations.")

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

    def model_copy(
        self,
        *,
        update: Mapping[str, Any] | None = None,
        deep: bool = False,
    ) -> Self:
        """Return a fully revalidated copy; contradictory updates are never trusted."""

        payload = self.model_dump(mode="json", round_trip=True)
        if update:
            payload.update(
                {key: _json_ready_update(value, deep=deep) for key, value in update.items()}
            )
        return type(self).model_validate(payload)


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
        source_observations=tuple(ordered),
        source_provenances=tuple(item.source_provenance for item in ordered),
        source_row_numbers=tuple(item.source_row_number for item in ordered),
        observation_count=len(ordered),
        valid_score_count=len(valid),
        no_hit_count=no_hit_count,
        missing_failed_count=missing_count,
        aggregation_policy=policy,
        input_evidence_schema_version=INPUT_EVIDENCE_SCHEMA_VERSION,
        input_evidence_sha256=calculate_input_evidence_sha256(ordered, policy),
        metadata=_aggregation_metadata(policy),
    )


def _validate_evidence_members(
    observations: list[PharmacophoreObservation],
    policy: AggregationPolicy,
) -> None:
    if not observations:
        raise ValueError("Collapsed evidence requires at least one source observation.")
    if len({item.parent_molecule_id for item in observations}) != 1:
        raise ValueError("Source observations must belong to one parent molecule.")
    if policy.analysis_unit is AggregationUnit.MICROSPECIES:
        microspecies = {item.microspecies_id for item in observations}
        if None in microspecies or len(microspecies) != 1:
            raise ValueError("Source observations must belong to one microspecies group.")


def _json_ready_update(value: object, *, deep: bool) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", round_trip=True)
    if isinstance(value, Mapping):
        return {key: _json_ready_update(item, deep=deep) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        return [_json_ready_update(item, deep=deep) for item in value]
    return deepcopy(value) if deep else value


def _aggregation_metadata(policy: AggregationPolicy) -> dict[str, str]:
    return {
        "analysis_unit": policy.analysis_unit.value,
        "integrity_scope": "checksum_not_authentication",
        "tie_breaker": "source_provenance_then_lineage",
    }


def calculate_input_evidence_sha256(
    observations: Sequence[PharmacophoreObservation],
    aggregation_policy: AggregationPolicy,
) -> str:
    """Fingerprint canonical inputs for self-contained integrity, not authentication.

    A caller that needs protection from malicious checksum recomputation must retain this
    digest in a trusted external manifest. PharmValidate project manifests are introduced in
    Task 17; this helper performs no hidden I/O and uses no secret key.
    """

    policy = _validated_policy(aggregation_policy)
    canonical = _canonical_input_observations(observations, policy)
    projected_observations = sorted(
        (_fingerprint_observation(item) for item in canonical),
        key=_canonical_json,
    )
    payload = {
        "aggregation_policy": policy.model_dump(mode="json"),
        "domain": _INPUT_EVIDENCE_DOMAIN,
        "schema_version": INPUT_EVIDENCE_SCHEMA_VERSION,
        "source_observations": projected_observations,
    }
    encoded = _canonical_json(payload).encode("utf-8")
    domain_separated = _INPUT_EVIDENCE_DOMAIN.encode("ascii") + b"\x00" + encoded
    return sha256(domain_separated).hexdigest()


def verify_input_evidence(
    result: ParentPharmacophoreResult,
    trusted_observations: Sequence[PharmacophoreObservation],
    trusted_policy: AggregationPolicy,
) -> bool:
    """Compare a result with caller-supplied trusted inputs without reading source files.

    This supports future external manifest anchoring. A bare checksum remains recomputable and
    therefore is not an authenticity proof or digital signature.
    """

    expected = calculate_input_evidence_sha256(trusted_observations, trusted_policy)
    return compare_digest(result.input_evidence_sha256, expected)


def _validated_policy(policy: AggregationPolicy) -> AggregationPolicy:
    if not isinstance(policy, AggregationPolicy):
        raise TypeError("aggregation_policy must be an AggregationPolicy.")
    return AggregationPolicy.model_validate(policy.model_dump(mode="json"))


def _canonical_input_observations(
    observations: Sequence[PharmacophoreObservation],
    policy: AggregationPolicy,
) -> tuple[PharmacophoreObservation, ...]:
    if not observations:
        raise ValueError("Input evidence requires at least one source observation.")
    validated: list[PharmacophoreObservation] = []
    for item in observations:
        if not isinstance(item, PharmacophoreObservation):
            raise TypeError("Input evidence members must be PharmacophoreObservation objects.")
        validated.append(PharmacophoreObservation.model_validate(item.model_dump(mode="json")))
    _reject_duplicate_provenance(validated)
    _validate_evidence_members(validated, policy)
    _one_direction(validated)
    _one_experimental_class(validated)
    return tuple(sorted(validated, key=_provenance_sort_key))


def _fingerprint_observation(observation: PharmacophoreObservation) -> dict[str, object]:
    """Project persisted evidence onto a relocatable, scientifically complete payload."""

    payload = observation.model_dump(mode="json")
    source = payload["source_provenance"]
    if not isinstance(source, dict):
        raise ValueError("Observation source provenance must serialize as a JSON object.")
    relocatable_source = dict(source)
    relocatable_source.pop("source_path", None)
    payload["source_provenance"] = relocatable_source
    return payload


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _derived_values(
    observations: list[PharmacophoreObservation],
    policy: AggregationPolicy,
) -> dict[str, object]:
    direction = _one_direction(observations)
    experimental_class = _one_experimental_class(observations)
    valid = [item for item in observations if item.result_state is ResultState.VALID_SCORE]
    winner = _best_valid(valid, direction) if valid else None
    state, hit_status, selected = _collapsed_state(observations, winner)
    group_microspecies = (
        observations[0].microspecies_id
        if policy.analysis_unit is AggregationUnit.MICROSPECIES
        else None
    )
    return {
        "parent_molecule_id": observations[0].parent_molecule_id,
        "group_microspecies_id": group_microspecies,
        "experimental_class": experimental_class,
        "score": winner.score if winner is not None else None,
        "hit_status": hit_status,
        "result_state": state,
        "score_direction": direction,
        "best_conformer_id": winner.conformer_id if winner is not None else None,
        "best_microspecies_id": winner.microspecies_id if winner is not None else None,
        "best_stereoisomer_id": winner.stereoisomer_id if winner is not None else None,
        "selected_source_provenance": selected.source_provenance,
        "source_provenances": tuple(item.source_provenance for item in observations),
        "source_row_numbers": tuple(item.source_row_number for item in observations),
        "observation_count": len(observations),
        "valid_score_count": len(valid),
        "no_hit_count": sum(item.result_state is ResultState.NO_HIT for item in observations),
        "missing_failed_count": sum(
            item.result_state is ResultState.MISSING_FAILED for item in observations
        ),
        "metadata": _aggregation_metadata(policy),
    }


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
    return (
        *_scientific_source_identity(observation),
        _canonical_json(_fingerprint_observation(observation)),
    )


def _reject_duplicate_provenance(observations: Sequence[PharmacophoreObservation]) -> None:
    seen: dict[tuple[str, str, str, int, int], PharmacophoreObservation] = {}
    for observation in observations:
        identity = _scientific_source_identity(observation)
        previous = seen.get(identity)
        if previous is not None:
            raise ValueError(_duplicate_provenance_message(previous, observation))
        seen[identity] = observation


def _scientific_source_identity(
    observation: PharmacophoreObservation,
) -> tuple[str, str, str, int, int]:
    """Identify a physical result row without its relocatable display path."""

    source = observation.source_provenance
    return (
        source.source_sha256,
        source.source_format.value,
        source.sheet_name or "",
        source.header_row,
        source.source_row_number,
    )


def _duplicate_provenance_message(
    first: PharmacophoreObservation,
    second: PharmacophoreObservation,
) -> str:
    source = first.source_provenance
    diagnostics = (
        f"paths={first.source_provenance.source_path!r},{second.source_provenance.source_path!r}; "
        f"adapters={first.source_provenance.adapter_name!r},"
        f"{second.source_provenance.adapter_name!r}; "
        f"schemas={first.source_provenance.adapter_schema_version!r},"
        f"{second.source_provenance.adapter_schema_version!r}; "
        f"score_columns={first.source_provenance.column_mapping.score!r},"
        f"{second.source_provenance.column_mapping.score!r}"
    )
    return (
        "Input contains duplicate source provenance records for "
        f"SHA-256 {source.source_sha256}, {source.source_format.value} "
        f"sheet {source.sheet_name!r}, header {source.header_row}, "
        f"row {source.source_row_number} ({diagnostics})."
    )


__all__ = [
    "AggregationPolicy",
    "AggregationUnit",
    "INPUT_EVIDENCE_SCHEMA_VERSION",
    "ParentPharmacophoreResult",
    "calculate_input_evidence_sha256",
    "collapse_to_parent",
    "verify_input_evidence",
]
