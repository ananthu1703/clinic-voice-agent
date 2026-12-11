"""Database tables. Import every model module here so Alembic sees all tables."""

from app.models.clinic import (
    Appointment,
    AppointmentStatus,
    Clinic,
    Doctor,
    HumanRequest,
    HumanRequestKind,
    HumanRequestStatus,
    Patient,
    Slot,
)
from app.models.knowledge import KnowledgeChunk, KnowledgeDocument

__all__ = [
    "Appointment",
    "AppointmentStatus",
    "Clinic",
    "Doctor",
    "HumanRequest",
    "HumanRequestKind",
    "HumanRequestStatus",
    "KnowledgeChunk",
    "KnowledgeDocument",
    "Patient",
    "Slot",
]
