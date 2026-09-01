from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import Field

from .ids import FrozenDomainModel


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
    details: dict[str, Any | None] = Field(default_factory=dict)
