from __future__ import annotations

import math
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, cast

import pytest
from pydantic import ValidationError

from pharmvalidate.domain.provenance import ProvenanceRecord
from pharmvalidate.domain.warnings import ScientificWarning, WarningCode


def _attempt_mutation(target: object, key: object, value: object) -> None:
    cast(Any, target)[key] = value


def _as_float(value: object) -> float:
    assert isinstance(value, float | int)
    return float(value)


def test_provenance_record_normalizes_parameters_and_serializes_stably() -> None:
    record = ProvenanceRecord(
        engine_name="pharmvalidate",
        engine_version="0.1.0",
        algorithm_name="feature-extraction",
        algorithm_version="2026.08",
        schema_version="1.0.0",
        parameters={"b": 2, "a": {"y": 2, "x": 1}, "c": [3, {"z": 1, "a": 2}]},
        input_hashes={"dataset.csv": "a" * 64, "config.json": "B" * 64},
        random_seed=42,
        dependency_versions={"pydantic": "2.11.7", "python": "3.12.10"},
        platform={"os": "Windows", "arch": "AMD64"},
        created_at=datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
    )

    dumped = record.model_dump(mode="json")

    assert dumped["created_at"] == "2026-08-31T22:15:00Z"
    assert list(dumped["parameters"]) == ["a", "b", "c"]
    assert list(dumped["parameters"]["a"]) == ["x", "y"]
    assert list(dumped["input_hashes"]) == ["config.json", "dataset.csv"]
    assert dumped["input_hashes"]["config.json"] == "b" * 64


def test_provenance_rejects_naive_timestamp_invalid_hash_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ProvenanceRecord(
            engine_name="pharmvalidate",
            engine_version="0.1.0",
            algorithm_name="feature-extraction",
            algorithm_version="2026.08",
            schema_version="1.0.0",
            parameters={},
            input_hashes={"dataset.csv": "not-a-sha"},
            dependency_versions={},
            platform={},
            created_at=datetime(2026, 8, 31, 22, 15),
        )

    with pytest.raises(ValidationError):
        ProvenanceRecord.model_validate(
            {
                "engine_name": "pharmvalidate",
                "engine_version": "0.1.0",
                "algorithm_name": "feature-extraction",
                "algorithm_version": "2026.08",
                "schema_version": "1.0.0",
                "parameters": {},
                "input_hashes": {"dataset.csv": "a" * 64},
                "dependency_versions": {},
                "platform": {},
                "created_at": datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
                "unexpected": True,
            }
        )


def test_warning_contract_is_typed_and_immutable() -> None:
    warning = ScientificWarning(
        code=WarningCode.DUPLICATE_ID,
        message="Duplicate identifier detected during import.",
        subject_id="CHEMBL1",
        details={"field": "user_id"},
    )

    assert warning.code is WarningCode.DUPLICATE_ID

    with pytest.raises(ValidationError):
        warning.code = WarningCode.MISSING_SCORE


def test_provenance_payloads_are_deeply_immutable_and_round_trip_json_safe() -> None:
    record = ProvenanceRecord(
        engine_name="pharmvalidate",
        engine_version="0.1.0",
        algorithm_name="feature-extraction",
        algorithm_version="2026.08",
        schema_version="1.0.0",
        parameters={"nested": {"steps": [1, {"name": "normalize"}]}},
        input_hashes={"dataset.csv": "a" * 64},
        dependency_versions={"python": "3.12.10"},
        platform={"os": "Windows", "labels": ["ci", "local"]},
        created_at=datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
    )
    warning = ScientificWarning(
        code=WarningCode.DUPLICATE_ID,
        message="Duplicate identifier detected during import.",
        details={"nested": {"items": [1, 2, 3]}},
    )

    assert isinstance(record.parameters, MappingProxyType)
    assert isinstance(record.parameters["nested"], MappingProxyType)
    assert isinstance(record.parameters["nested"]["steps"], tuple)
    assert isinstance(record.platform, MappingProxyType)
    assert isinstance(record.platform["labels"], tuple)
    assert isinstance(warning.details, MappingProxyType)
    assert isinstance(warning.details["nested"], MappingProxyType)

    with pytest.raises(TypeError):
        _attempt_mutation(record.parameters, "nested", {})

    with pytest.raises(TypeError):
        _attempt_mutation(record.parameters["nested"]["steps"], 0, 99)

    with pytest.raises(TypeError):
        _attempt_mutation(warning.details["nested"]["items"], 0, 99)

    payload = record.model_dump_json()
    restored = ProvenanceRecord.model_validate_json(payload)
    assert restored == record


def test_provenance_rejects_non_json_payloads_and_empty_hashes() -> None:
    with pytest.raises(ValidationError):
        ProvenanceRecord(
            engine_name="pharmvalidate",
            engine_version="0.1.0",
            algorithm_name="feature-extraction",
            algorithm_version="2026.08",
            schema_version="1.0.0",
            parameters={"bad": object()},
            input_hashes={"dataset.csv": "a" * 64},
            dependency_versions={},
            platform={},
            created_at=datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
        )


@pytest.mark.parametrize("invalid_float", [float("nan"), float("inf"), float("-inf")])
def test_shared_payloads_reject_non_finite_floats_at_any_depth(invalid_float: float) -> None:
    with pytest.raises(ValidationError, match="finite JSON numbers"):
        ProvenanceRecord(
            engine_name="pharmvalidate",
            engine_version="0.1.0",
            algorithm_name="feature-extraction",
            algorithm_version="2026.08",
            schema_version="1.0.0",
            parameters={"threshold": invalid_float},
            input_hashes={"dataset.csv": "a" * 64},
            dependency_versions={},
            platform={},
            created_at=datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
        )

    with pytest.raises(ValidationError, match="finite JSON numbers"):
        ProvenanceRecord(
            engine_name="pharmvalidate",
            engine_version="0.1.0",
            algorithm_name="feature-extraction",
            algorithm_version="2026.08",
            schema_version="1.0.0",
            parameters={},
            input_hashes={"dataset.csv": "a" * 64},
            dependency_versions={"nested": ["ok", {"value": invalid_float}]},
            platform={},
            created_at=datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
        )

    with pytest.raises(ValidationError, match="finite JSON numbers"):
        ScientificWarning(
            code=WarningCode.MISSING_SCORE,
            message="Missing score.",
            details={"nested": [1.0, {"score": invalid_float}]},
        )


def test_shared_payloads_preserve_finite_floats_in_exact_json_round_trip() -> None:
    record = ProvenanceRecord(
        engine_name="pharmvalidate",
        engine_version="0.1.0",
        algorithm_name="feature-extraction",
        algorithm_version="2026.08",
        schema_version="1.0.0",
        parameters={"threshold": 0.75, "nested": [1.25, {"score": -7.2}]},
        input_hashes={"dataset.csv": "a" * 64},
        dependency_versions={"pydantic": "2.11.7"},
        platform={"metrics": [0.5, {"score": 2.5}]},
        created_at=datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
    )
    warning = ScientificWarning(
        code=WarningCode.DUPLICATE_ID,
        message="Duplicate identifier detected during import.",
        details={"score": 1.5, "nested": [0.25, {"score": -0.5}]},
    )

    record_payload = record.model_dump_json()
    warning_payload = warning.model_dump_json()

    restored_record = ProvenanceRecord.model_validate_json(record_payload)
    restored_warning = ScientificWarning.model_validate_json(warning_payload)

    assert restored_record == record
    assert restored_warning == warning
    assert math.isclose(_as_float(restored_record.parameters["threshold"]), 0.75)
    assert math.isclose(_as_float(restored_warning.details["score"]), 1.5)

    with pytest.raises(ValidationError):
        ScientificWarning(
            code=WarningCode.MISSING_SCORE,
            message="Missing score.",
            details={"bad": object()},
        )

    with pytest.raises(ValidationError):
        ProvenanceRecord(
            engine_name="pharmvalidate",
            engine_version="0.1.0",
            algorithm_name="feature-extraction",
            algorithm_version="2026.08",
            schema_version="1.0.0",
            parameters={},
            input_hashes={},
            dependency_versions={},
            platform={},
            created_at=datetime(2026, 8, 31, 22, 15, tzinfo=UTC),
        )
