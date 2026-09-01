from __future__ import annotations

from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class FrozenDomainModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        populate_by_name=True,
    )


class EntityId(FrozenDomainModel):
    uuid: UUID = Field(default_factory=uuid4)
    user_id: str
