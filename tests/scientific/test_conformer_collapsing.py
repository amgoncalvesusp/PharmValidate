from __future__ import annotations

from copy import deepcopy
from types import MappingProxyType
from typing import Any, cast

import pytest
from pydantic import ValidationError

from pharmvalidate.domain import (
    ColumnMapping,
    DatasetClass,
    DatasetSourceFormat,
    HitStatus,
    PharmacophoreObservation,
    PharmacophoreSourceProvenance,
    ResultState,
    ScoreDirection,
)
from pharmvalidate.validation import (
    INPUT_EVIDENCE_SCHEMA_VERSION,
    AggregationPolicy,
    AggregationUnit,
    ParentPharmacophoreResult,
    calculate_input_evidence_sha256,
    collapse_to_parent,
    verify_input_evidence,
)


def _provenance(
    row: int,
    direction: ScoreDirection,
    *,
    source: str = "results.csv",
) -> PharmacophoreSourceProvenance:
    return PharmacophoreSourceProvenance(
        source_path=source,
        source_sha256=("a" if source == "results.csv" else "b") * 64,
        source_format=DatasetSourceFormat.CSV,
        header_row=1,
        source_row_number=row,
        adapter_name="test",
        adapter_version="1.0.0",
        adapter_schema_version="1",
        score_direction=direction,
        column_mapping=ColumnMapping(
            molecule_id="Molecule",
            score="Score",
            result_state="State",
        ),
    )


def _observation(
    parent: str,
    row: int,
    *,
    score: float | None = None,
    state: ResultState = ResultState.VALID_SCORE,
    direction: ScoreDirection = ScoreDirection.HIGHER_IS_BETTER,
    experimental_class: DatasetClass | None = DatasetClass.ACTIVE,
    microspecies: str | None = "ms-1",
    stereoisomer: str | None = "st-1",
    conformer: str | None = None,
    source: str = "results.csv",
) -> PharmacophoreObservation:
    statuses = {
        ResultState.VALID_SCORE: HitStatus.HIT,
        ResultState.NO_HIT: HitStatus.NO_HIT,
        ResultState.MISSING_FAILED: HitStatus.UNKNOWN,
    }
    return PharmacophoreObservation(
        parent_molecule_id=parent,
        microspecies_id=microspecies,
        stereoisomer_id=stereoisomer,
        conformer_id=conformer or f"conf-{row}",
        experimental_class=experimental_class,
        score=score,
        hit_status=statuses[state],
        result_state=state,
        score_direction=direction,
        source_provenance=_provenance(row, direction, source=source),
    )


def _attempt_mutation(target: object, key: str, value: object) -> None:
    cast(Any, target)[key] = value


def test_five_hundred_conformers_of_one_active_parent_are_one_positive_sample() -> None:
    observations = [
        _observation("ACTIVE-1", index + 2, score=float(index), conformer=f"conf-{index:04d}")
        for index in range(500)
    ]
    observations.extend(
        [
            _observation(
                "DECOY-1",
                600,
                score=1.0,
                experimental_class=DatasetClass.DECOY,
            ),
            _observation(
                "DECOY-2",
                601,
                score=None,
                state=ResultState.NO_HIT,
                experimental_class=DatasetClass.DECOY,
            ),
        ]
    )

    collapsed = collapse_to_parent(observations, AggregationPolicy())

    assert len(collapsed) == 3
    assert {item.parent_molecule_id for item in collapsed} == {
        "ACTIVE-1",
        "DECOY-1",
        "DECOY-2",
    }
    active = next(item for item in collapsed if item.parent_molecule_id == "ACTIVE-1")
    assert active.experimental_class is DatasetClass.ACTIVE
    assert active.observation_count == 500
    assert active.valid_score_count == 500
    assert active.score == 499
    assert active.best_conformer_id == "conf-0499"


@pytest.mark.parametrize(
    ("direction", "scores", "expected", "expected_conformer"),
    [
        (ScoreDirection.HIGHER_IS_BETTER, [1.0, 5.0, 3.0], 5.0, "best-high"),
        (ScoreDirection.LOWER_IS_BETTER, [1.0, -2.0, 0.0], -2.0, "best-low"),
    ],
)
def test_best_score_respects_direction_and_retains_winner_lineage(
    direction: ScoreDirection,
    scores: list[float],
    expected: float,
    expected_conformer: str,
) -> None:
    conformers = ["other-1", expected_conformer, "other-2"]
    observations = [
        _observation(
            "P1",
            index + 2,
            score=score,
            direction=direction,
            microspecies=f"ms-{index}",
            stereoisomer=f"st-{index}",
            conformer=conformers[index],
        )
        for index, score in enumerate(scores)
    ]

    result = collapse_to_parent(observations, AggregationPolicy())[0]

    assert result.score == expected
    assert result.best_conformer_id == expected_conformer
    assert result.best_microspecies_id == "ms-1"
    assert result.best_stereoisomer_id == "st-1"
    assert result.selected_source_provenance.source_row_number == 3


def test_per_microspecies_policy_never_collapses_distinct_microspecies() -> None:
    observations = [
        _observation("P1", 2, score=2.0, microspecies="ms-a"),
        _observation("P1", 3, score=9.0, microspecies="ms-a"),
        _observation("P1", 4, score=4.0, microspecies="ms-b"),
    ]

    parent_result = collapse_to_parent(observations, AggregationPolicy())
    microspecies_results = collapse_to_parent(
        observations,
        AggregationPolicy(analysis_unit=AggregationUnit.MICROSPECIES),
    )

    assert len(parent_result) == 1
    assert [
        (item.parent_molecule_id, item.group_microspecies_id, item.score)
        for item in microspecies_results
    ] == [
        ("P1", "ms-a", 9.0),
        ("P1", "ms-b", 4.0),
    ]

    with pytest.raises(ValueError, match="microspecies identifier"):
        collapse_to_parent(
            [_observation("P1", 5, score=1.0, microspecies=None)],
            AggregationPolicy(analysis_unit=AggregationUnit.MICROSPECIES),
        )


def test_state_precedence_never_turns_incomplete_work_into_no_hit() -> None:
    valid_group = [
        _observation("VALID", 2, score=None, state=ResultState.MISSING_FAILED),
        _observation("VALID", 3, score=None, state=ResultState.NO_HIT),
        _observation("VALID", 4, score=7.0),
    ]
    missing_group = [
        _observation("MISSING", 5, score=None, state=ResultState.NO_HIT),
        _observation("MISSING", 6, score=None, state=ResultState.MISSING_FAILED),
    ]
    no_hit_group = [
        _observation("NO-HIT", 7, score=None, state=ResultState.NO_HIT),
        _observation("NO-HIT", 8, score=None, state=ResultState.NO_HIT),
    ]

    result = collapse_to_parent(valid_group + missing_group + no_hit_group, AggregationPolicy())
    by_parent = {item.parent_molecule_id: item for item in result}

    assert by_parent["VALID"].result_state is ResultState.VALID_SCORE
    assert by_parent["VALID"].score == 7
    assert by_parent["MISSING"].result_state is ResultState.MISSING_FAILED
    assert by_parent["MISSING"].score is None
    assert by_parent["MISSING"].hit_status is HitStatus.UNKNOWN
    assert by_parent["NO-HIT"].result_state is ResultState.NO_HIT
    assert by_parent["NO-HIT"].score is None
    assert by_parent["NO-HIT"].hit_status is HitStatus.NO_HIT
    assert by_parent["MISSING"].missing_failed_count == 1
    assert by_parent["MISSING"].no_hit_count == 1


def test_ties_and_output_order_are_deterministic_from_provenance_not_input_order() -> None:
    observations = [
        _observation("Z", 20, score=5.0, conformer="later"),
        _observation("A", 30, score=1.0),
        _observation("Z", 10, score=5.0, conformer="earlier"),
    ]
    forward = collapse_to_parent(observations, AggregationPolicy())
    reverse = collapse_to_parent(list(reversed(observations)), AggregationPolicy())

    assert forward == reverse
    assert [item.parent_molecule_id for item in forward] == ["A", "Z"]
    assert forward[1].best_conformer_id == "earlier"
    assert forward[1].source_row_numbers == (10, 20)
    assert isinstance(forward[1].metadata, MappingProxyType)


def test_mixed_direction_conflicting_classes_duplicate_provenance_and_empty_input_fail() -> None:
    with pytest.raises(ValueError, match="at least one"):
        collapse_to_parent([], AggregationPolicy())

    with pytest.raises(ValueError, match="mixed score directions"):
        collapse_to_parent(
            [
                _observation("P", 2, score=1.0),
                _observation(
                    "P",
                    3,
                    score=2.0,
                    direction=ScoreDirection.LOWER_IS_BETTER,
                ),
            ],
            AggregationPolicy(),
        )

    with pytest.raises(ValueError, match="contradictory experimental classes"):
        collapse_to_parent(
            [
                _observation("P", 2, score=1.0),
                _observation("P", 3, score=2.0, experimental_class=DatasetClass.DECOY),
            ],
            AggregationPolicy(),
        )

    duplicate = _observation("P", 2, score=1.0)
    with pytest.raises(ValueError, match="duplicate source provenance"):
        collapse_to_parent([duplicate, duplicate], AggregationPolicy())


def test_collapsed_results_are_immutable_roundtrip_safe_and_reject_hostile_payloads() -> None:
    result = collapse_to_parent(
        [_observation("P", 2, score=3.0), _observation("P", 3, score=1.0)],
        AggregationPolicy(),
    )[0]
    restored = ParentPharmacophoreResult.model_validate_json(result.model_dump_json())
    assert restored == result
    with pytest.raises(ValidationError):
        result.score = 7  # type: ignore[misc]
    with pytest.raises(TypeError):
        _attempt_mutation(result.metadata, "unsafe", True)

    payload = result.model_dump(mode="json")
    payload["observation_count"] = 999
    with pytest.raises(ValidationError, match="count"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["score"] = None
    with pytest.raises(ValidationError, match="valid_score"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["source_row_numbers"] = [2]
    with pytest.raises(ValidationError, match="source row"):
        ParentPharmacophoreResult.model_validate(payload)


def test_persisted_observation_evidence_rejects_every_partial_derived_forgery() -> None:
    result = collapse_to_parent(
        [_observation("P", 2, score=3.0), _observation("P", 3, score=1.0)],
        AggregationPolicy(),
    )[0]
    assert [item.source_row_number for item in result.source_observations] == [2, 3]

    payload = result.model_dump(mode="json")
    payload["best_conformer_id"] = "forged"
    with pytest.raises(ValidationError, match="best conformer"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["selected_source_provenance"] = payload["source_provenances"][1]
    with pytest.raises(ValidationError, match="selected source provenance"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["valid_score_count"] = 1
    payload["no_hit_count"] = 1
    with pytest.raises(ValidationError, match="valid score count"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["source_observations"] = payload["source_observations"][:1]
    with pytest.raises(ValidationError, match="input evidence fingerprint"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["source_observations"] = list(reversed(payload["source_observations"]))
    with pytest.raises(ValidationError, match="deterministic order"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    payload["source_observations"].append(payload["source_observations"][0])
    with pytest.raises(ValidationError, match="duplicate source provenance"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = result.model_dump(mode="json")
    extra = _observation("OTHER", 4, score=9.0).model_dump(mode="json")
    payload["source_observations"].append(extra)
    with pytest.raises(ValidationError, match="parent molecule"):
        ParentPharmacophoreResult.model_validate(payload)


def test_model_copy_revalidates_updates_including_nested_evidence() -> None:
    result = collapse_to_parent(
        [_observation("P", 2, score=3.0), _observation("P", 3, score=1.0)],
        AggregationPolicy(),
    )[0]

    with pytest.raises(ValidationError):
        result.model_copy(
            update={
                "result_state": ResultState.NO_HIT,
                "hit_status": HitStatus.NO_HIT,
                "score": None,
                "valid_score_count": 0,
                "no_hit_count": 999,
            }
        )

    forged_observation = result.source_observations[0].model_copy(
        update={"score": None, "result_state": ResultState.VALID_SCORE}
    )
    with pytest.raises(ValidationError, match="valid_score"):
        result.model_copy(update={"source_observations": (forged_observation,)}, deep=True)

    copied = result.model_copy(update={"score": 3.0}, deep=True)
    assert copied == result
    assert copied is not result


@pytest.mark.parametrize(
    ("field_name", "forged_value", "message"),
    [
        ("parent_molecule_id", "OTHER", "parent molecule"),
        ("experimental_class", "decoy", "experimental class"),
        ("score", 999.0, "score"),
        ("score_direction", "lower_is_better", "score direction"),
        ("best_microspecies_id", "forged-ms", "best microspecies"),
        ("best_stereoisomer_id", "forged-st", "best stereoisomer"),
        ("metadata", {"tie_breaker": "attacker-controlled"}, "metadata"),
    ],
)
def test_persisted_evidence_binds_remaining_derived_fields(
    field_name: str,
    forged_value: object,
    message: str,
) -> None:
    result = collapse_to_parent(
        [_observation("P", 2, score=3.0), _observation("P", 3, score=1.0)],
        AggregationPolicy(),
    )[0]
    payload = result.model_dump(mode="json")
    payload[field_name] = forged_value

    with pytest.raises(ValidationError, match=message):
        ParentPharmacophoreResult.model_validate(payload)


def test_persisted_microspecies_evidence_rejects_cross_group_member() -> None:
    policy = AggregationPolicy(analysis_unit=AggregationUnit.MICROSPECIES)
    result = collapse_to_parent(
        [
            _observation("P", 2, score=3.0, microspecies="ms-a"),
            _observation("P", 3, score=1.0, microspecies="ms-a"),
        ],
        policy,
    )[0]
    payload = result.model_dump(mode="json")
    payload["source_observations"].append(
        _observation("P", 4, score=2.0, microspecies="ms-b").model_dump(mode="json")
    )

    with pytest.raises(ValidationError, match="microspecies group"):
        ParentPharmacophoreResult.model_validate(payload)


def _payload_with_original_fingerprint(
    original: ParentPharmacophoreResult,
    rewritten: ParentPharmacophoreResult,
) -> dict[str, object]:
    payload = rewritten.model_dump(mode="json")
    payload["input_evidence_sha256"] = original.input_evidence_sha256
    payload["input_evidence_schema_version"] = original.input_evidence_schema_version
    return payload


def test_input_fingerprint_rejects_coordinated_evidence_and_derived_rewrites() -> None:
    observations = [
        _observation("P", 2, score=3.0, microspecies="ms-a"),
        _observation("P", 3, score=1.0, microspecies="ms-a"),
    ]
    original = collapse_to_parent(observations, AggregationPolicy())[0]
    rewrites = [
        collapse_to_parent(observations[:1], AggregationPolicy())[0],
        collapse_to_parent(
            [
                _observation("OTHER", 2, score=3.0, microspecies="ms-a"),
                _observation("OTHER", 3, score=1.0, microspecies="ms-a"),
            ],
            AggregationPolicy(),
        )[0],
        collapse_to_parent(
            [
                _observation(
                    "P",
                    2,
                    score=3.0,
                    microspecies="ms-a",
                    experimental_class=DatasetClass.DECOY,
                ),
                _observation(
                    "P",
                    3,
                    score=1.0,
                    microspecies="ms-a",
                    experimental_class=DatasetClass.DECOY,
                ),
            ],
            AggregationPolicy(),
        )[0],
        collapse_to_parent(
            [
                _observation("P", 2, score=None, state=ResultState.NO_HIT),
                _observation("P", 3, score=None, state=ResultState.NO_HIT),
            ],
            AggregationPolicy(),
        )[0],
        collapse_to_parent(
            observations,
            AggregationPolicy(analysis_unit=AggregationUnit.MICROSPECIES),
        )[0],
        collapse_to_parent(
            [
                _observation(
                    "P",
                    2,
                    score=3.0,
                    microspecies="ms-a",
                    direction=ScoreDirection.LOWER_IS_BETTER,
                ),
                _observation(
                    "P",
                    3,
                    score=1.0,
                    microspecies="ms-a",
                    direction=ScoreDirection.LOWER_IS_BETTER,
                ),
            ],
            AggregationPolicy(),
        )[0],
    ]

    for rewritten in rewrites:
        payload = _payload_with_original_fingerprint(original, rewritten)
        with pytest.raises(ValidationError, match="input evidence fingerprint"):
            ParentPharmacophoreResult.model_validate(payload)


def test_input_fingerprint_rejects_coordinated_model_copy_update() -> None:
    observations = [_observation("P", 2, score=3.0), _observation("P", 3, score=1.0)]
    original = collapse_to_parent(observations, AggregationPolicy())[0]
    rewritten = collapse_to_parent(observations[:1], AggregationPolicy())[0]
    update = rewritten.model_dump(mode="json")
    update.pop("input_evidence_sha256")
    update.pop("input_evidence_schema_version")

    with pytest.raises(ValidationError, match="input evidence fingerprint"):
        original.model_copy(update=update, deep=True)


def test_input_fingerprint_is_stable_validated_and_verifiable_against_trusted_inputs() -> None:
    observations = [_observation("P", 2, score=3.0), _observation("P", 3, score=1.0)]
    policy = AggregationPolicy()
    forward = collapse_to_parent(observations, policy)[0]
    reverse = collapse_to_parent(list(reversed(observations)), policy)[0]

    assert forward.input_evidence_schema_version == INPUT_EVIDENCE_SCHEMA_VERSION
    assert forward.input_evidence_sha256 == reverse.input_evidence_sha256
    assert forward.input_evidence_sha256 == calculate_input_evidence_sha256(observations, policy)
    assert verify_input_evidence(forward, observations, policy)
    assert not verify_input_evidence(forward, observations[:1], policy)
    assert ParentPharmacophoreResult.model_validate_json(forward.model_dump_json()) == forward
    assert forward.metadata["integrity_scope"] == "checksum_not_authentication"

    payload = forward.model_dump(mode="json")
    payload["input_evidence_sha256"] = "f" * 64
    with pytest.raises(ValidationError, match="input evidence fingerprint"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = forward.model_dump(mode="json")
    payload["input_evidence_sha256"] = "not-a-digest"
    with pytest.raises(ValidationError, match="SHA-256"):
        ParentPharmacophoreResult.model_validate(payload)

    payload = forward.model_dump(mode="json")
    payload["input_evidence_schema_version"] = "2"
    with pytest.raises(ValidationError):
        ParentPharmacophoreResult.model_validate(payload)

    payload = forward.model_dump(mode="json")
    payload.pop("input_evidence_schema_version")
    with pytest.raises(ValidationError):
        ParentPharmacophoreResult.model_validate(payload)


def test_external_verification_detects_recomputed_checksum_boundary() -> None:
    original_observations = [_observation("P", 2, score=3.0)]
    rewritten_observations = [_observation("P", 2, score=999.0)]
    policy = AggregationPolicy()
    original = collapse_to_parent(original_observations, policy)[0]
    rewritten = collapse_to_parent(rewritten_observations, policy)[0]

    assert verify_input_evidence(rewritten, rewritten_observations, policy)
    assert not verify_input_evidence(rewritten, original_observations, policy)
    assert original.input_evidence_sha256 != rewritten.input_evidence_sha256


def _observation_from_payload(
    observation: PharmacophoreObservation,
    path: tuple[str, ...],
    value: object,
) -> PharmacophoreObservation:
    payload = observation.model_dump(mode="json")
    target = cast(dict[str, object], payload)
    for key in path[:-1]:
        nested = target[key]
        assert isinstance(nested, dict)
        target = cast(dict[str, object], nested)
    target[path[-1]] = value
    return PharmacophoreObservation.model_validate(payload)


def test_input_fingerprint_is_relocatable_but_binds_scientific_source_evidence() -> None:
    policy = AggregationPolicy()
    baseline = _observation("P", 2, score=3.0)
    baseline_digest = calculate_input_evidence_sha256([baseline], policy)

    relocated = _observation_from_payload(
        baseline,
        ("source_provenance", "source_path"),
        "D:/relocated/project/results.csv",
    )
    assert calculate_input_evidence_sha256([relocated], policy) == baseline_digest

    second = _observation("P", 3, score=1.0, source="second.csv")
    baseline_first = _observation_from_payload(
        baseline, ("source_provenance", "source_path"), "A:/first.csv"
    )
    baseline_second = _observation_from_payload(
        second, ("source_provenance", "source_path"), "Z:/second.csv"
    )
    relocated_first = _observation_from_payload(
        baseline_first, ("source_provenance", "source_path"), "Z:/first.csv"
    )
    relocated_second = _observation_from_payload(
        baseline_second, ("source_provenance", "source_path"), "A:/second.csv"
    )
    assert calculate_input_evidence_sha256(
        [baseline_first, baseline_second], policy
    ) == calculate_input_evidence_sha256([relocated_first, relocated_second], policy)

    changed_sha = _observation_from_payload(
        baseline,
        ("source_provenance", "source_sha256"),
        "b" * 64,
    )
    changed_row = _observation_from_payload(
        baseline,
        ("source_provenance", "source_row_number"),
        9,
    )
    changed_mapping = _observation_from_payload(
        baseline,
        ("source_provenance", "column_mapping", "score"),
        "OtherScore",
    )
    changed_score = _observation_from_payload(baseline, ("score",), 4.0)
    changed_id = _observation_from_payload(baseline, ("parent_molecule_id",), "OTHER")

    xlsx_payload = baseline.model_dump(mode="json")
    xlsx_payload["source_provenance"]["source_path"] = "results.xlsx"
    xlsx_payload["source_provenance"]["source_format"] = "xlsx"
    xlsx_payload["source_provenance"]["sheet_name"] = "Sheet A"
    xlsx_baseline = PharmacophoreObservation.model_validate(xlsx_payload)
    xlsx_other_sheet_payload = deepcopy(xlsx_payload)
    xlsx_other_sheet_payload["source_provenance"]["sheet_name"] = "Sheet B"
    xlsx_other_sheet = PharmacophoreObservation.model_validate(xlsx_other_sheet_payload)

    assert calculate_input_evidence_sha256(
        [xlsx_baseline], policy
    ) != calculate_input_evidence_sha256([xlsx_other_sheet], policy)
    for changed in (changed_sha, changed_row, changed_mapping, changed_score, changed_id):
        assert calculate_input_evidence_sha256([changed], policy) != baseline_digest


def test_public_fingerprint_and_verification_reject_impossible_scientific_groups() -> None:
    policy = AggregationPolicy()
    mixed_direction = [
        _observation("P", 2, score=3.0),
        _observation("P", 3, score=1.0, direction=ScoreDirection.LOWER_IS_BETTER),
    ]
    contradictory_class = [
        _observation("P", 2, score=3.0),
        _observation("P", 3, score=1.0, experimental_class=DatasetClass.DECOY),
    ]
    valid_result = collapse_to_parent([_observation("P", 4, score=2.0)], policy)[0]

    for impossible, message in (
        (mixed_direction, "mixed score directions"),
        (contradictory_class, "contradictory experimental classes"),
    ):
        with pytest.raises(ValueError, match=message):
            calculate_input_evidence_sha256(impossible, policy)
        with pytest.raises(ValueError, match=message):
            verify_input_evidence(valid_result, impossible, policy)


def test_relocated_copy_of_same_physical_source_row_is_always_a_duplicate() -> None:
    policy = AggregationPolicy()
    original = _observation("P", 2, score=3.0)
    relocated_copy = _observation_from_payload(
        original,
        ("source_provenance", "source_path"),
        "D:/relocated/copy/results.csv",
    )
    valid_result = collapse_to_parent([original], policy)[0]

    with pytest.raises(ValueError, match="duplicate source provenance"):
        collapse_to_parent([original, relocated_copy], policy)
    with pytest.raises(ValueError, match="duplicate source provenance"):
        calculate_input_evidence_sha256([original, relocated_copy], policy)
    with pytest.raises(ValueError, match="duplicate source provenance"):
        verify_input_evidence(valid_result, [original, relocated_copy], policy)


def test_tied_winner_uses_relocatable_scientific_identity_not_path() -> None:
    policy = AggregationPolicy()
    source_a = _observation(
        "P",
        2,
        score=5.0,
        source="results.csv",
        conformer="conf-a",
    )
    source_b = _observation(
        "P",
        2,
        score=5.0,
        source="second.csv",
        conformer="conf-b",
    )
    baseline_a = _observation_from_payload(
        source_a, ("source_provenance", "source_path"), "Z:/source-a.csv"
    )
    baseline_b = _observation_from_payload(
        source_b, ("source_provenance", "source_path"), "A:/source-b.csv"
    )
    relocated_a = _observation_from_payload(
        baseline_a, ("source_provenance", "source_path"), "A:/source-a.csv"
    )
    relocated_b = _observation_from_payload(
        baseline_b, ("source_provenance", "source_path"), "Z:/source-b.csv"
    )

    baseline = collapse_to_parent([baseline_a, baseline_b], policy)[0]
    relocated = collapse_to_parent([relocated_a, relocated_b], policy)[0]

    assert baseline.score == relocated.score == 5.0
    assert baseline.best_conformer_id == relocated.best_conformer_id
    assert (
        baseline.selected_source_provenance.source_sha256
        == relocated.selected_source_provenance.source_sha256
    )
    assert (
        baseline.selected_source_provenance.source_row_number
        == relocated.selected_source_provenance.source_row_number
    )
    assert baseline.input_evidence_sha256 == relocated.input_evidence_sha256
    assert (
        baseline.selected_source_provenance.source_path
        != relocated.selected_source_provenance.source_path
    )


def test_distinct_rows_or_source_hashes_are_not_false_duplicate_matches() -> None:
    policy = AggregationPolicy()
    original = _observation("P", 2, score=3.0)
    different_row = _observation_from_payload(
        original,
        ("source_provenance", "source_row_number"),
        3,
    )
    different_sha = _observation_from_payload(
        original,
        ("source_provenance", "source_sha256"),
        "b" * 64,
    )

    by_row = collapse_to_parent([original, different_row], policy)[0]
    by_sha = collapse_to_parent([original, different_sha], policy)[0]
    assert by_row.observation_count == by_sha.observation_count == 2
    assert calculate_input_evidence_sha256([original, different_row], policy)
    assert calculate_input_evidence_sha256([original, different_sha], policy)
