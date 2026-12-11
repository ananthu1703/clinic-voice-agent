from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime, func
from sqlmodel import Field


def utcnow() -> datetime:
    return datetime.now(UTC)


def created_at_field() -> Any:
    """A timezone-aware creation timestamp, set by Python and by the database."""
    return Field(
        default_factory=utcnow,
        sa_type=DateTime(timezone=True),  # type: ignore[call-overload]
        sa_column_kwargs={"server_default": func.now()},
    )


def timestamp_field(*, index: bool = False) -> Any:
    """A required timezone-aware timestamp. Every time in this app is stored in UTC."""
    return Field(sa_type=DateTime(timezone=True), index=index)  # type: ignore[call-overload]


def optional_timestamp_field() -> Any:
    return Field(default=None, sa_type=DateTime(timezone=True))  # type: ignore[call-overload]
