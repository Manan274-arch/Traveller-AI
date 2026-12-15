from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.schemas.trip import TripRequirementsResponse


class MessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1200, pattern=r"\S")


class Message(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    role: Literal["user", "assistant"]
    text: str
    interaction: dict
    created_at: datetime


class ConversationTurn(BaseModel):
    status: Literal["clarification_required", "confirmation_required", "answered", "provider_unavailable", "modified", "budget_incomplete", "unchanged"]
    reply: str
    missing: list[str] = Field(default_factory=list)
    saved: list[str] = Field(default_factory=list)
    rejected: list[dict[str, str]] = Field(default_factory=list)
    itinerary_version: int | None = None
    trip: TripRequirementsResponse
