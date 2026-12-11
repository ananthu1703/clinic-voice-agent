from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Column, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.models.common import optional_timestamp_field, timestamp_field


class CallStatus(StrEnum):
    ACTIVE = "active"
    ENDED = "ended"


class CallLog(SQLModel, table=True):
    """One phone or browser call: what was said, what was done, and how fast it was."""

    __tablename__ = "call_logs"  # type: ignore[assignment]

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    call_id: str = Field(max_length=100, unique=True)
    room_name: str = Field(max_length=100)
    status: CallStatus = Field(default=CallStatus.ACTIVE, sa_type=String(20))  # type: ignore[call-overload]
    llm_model: str = Field(max_length=100)
    patient_id: UUID | None = Field(default=None, foreign_key="patients.id", ondelete="SET NULL")
    started_at: datetime = timestamp_field(index=True)
    ended_at: datetime | None = optional_timestamp_field()
    # [{"role": "user" | "assistant", "text": str, "at": iso8601}]
    transcript: list[dict[str, Any]] = Field(default_factory=list, sa_column=Column(JSONB))
    actions: list[str] = Field(default_factory=list, sa_column=Column(JSONB))
    # [{"total": s, "end_of_turn": s, "transcription": s, "llm_first_token": s, "tts_first_audio": s}]
    turn_latencies: list[dict[str, float | None]] = Field(
        default_factory=list, sa_column=Column(JSONB)
    )
    emergency: bool = False
    # Token, audio and character counts (see app/services/pricing.py CallUsage).
    usage: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, server_default="{}")
    )
