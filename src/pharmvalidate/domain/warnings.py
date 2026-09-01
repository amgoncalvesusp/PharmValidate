from __future__ import annotations

from collections.abc import Mapping
from enum import Enum

from pydantic import Field, field_serializer, field_validator

from .ids import FrozenDomainModel, freeze_json_mapping, thaw_json_value


class WarningCode(str, Enum):
    LOW_ACTIVE_COUNT = "LOW_ACTIVE_COUNT"
    DECOY_PROPERTY_IMBALANCE = "DECOY_PROPERTY_IMBALANCE"
    OVERLAPPING_DEVELOPMENT_SET = "OVERLAPPING_DEVELOPMENT_SET"
    MISSING_SCORE = "MISSING_SCORE"
    NO_PHARMACOPHORE_HIT = "NO_PHARMACOPHORE_HIT"
    AMBIGUOUS_BOND_ORDER = "AMBIGUOUS_BOND_ORDER"
    DUPLICATE_ID = "DUPLICATE_ID"
    CLASS_CONFLICT = "CLASS_CONFLICT"
    SCORE_DIRECTION_SUSPECT = "SCORE_DIRECTION_SUSPECT"


class ScientificWarning(FrozenDomainModel):
    code: WarningCode
    message: str
    subject_id: str | None = None
    details: Mapping[str, object] = Field(default_factory=dict)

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
