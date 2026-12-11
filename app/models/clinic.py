from datetime import date, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Index, String, Text, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from app.models.common import (
    created_at_field,
    optional_timestamp_field,
    timestamp_field,
)


class Clinic(SQLModel, table=True):
    __tablename__ = "clinics"  # type: ignore[assignment]

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    name: str = Field(max_length=200)
    # IANA name, e.g. "America/New_York". Times are stored in UTC and spoken in this zone.
    timezone: str = Field(max_length=64)
    phone: str = Field(max_length=32)
    address: str = Field(max_length=300)
    created_at: datetime = created_at_field()


class Doctor(SQLModel, table=True):
    __tablename__ = "doctors"  # type: ignore[assignment]

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    name: str = Field(max_length=200)
    specialty: str = Field(max_length=100)


class Patient(SQLModel, table=True):
    """A (fake) patient. The receptionist identifies callers by last name + date of birth."""

    __tablename__ = "patients"  # type: ignore[assignment]

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    first_name: str = Field(max_length=100)
    last_name: str = Field(max_length=100)
    date_of_birth: date
    phone: str = Field(max_length=32)
    created_at: datetime = created_at_field()


class Slot(SQLModel, table=True):
    """A bookable time with one doctor. Free unless an active appointment points at it."""

    __tablename__ = "slots"  # type: ignore[assignment]
    __table_args__ = (
        UniqueConstraint("doctor_id", "starts_at", name="uq_slots_doctor_start"),
        CheckConstraint("ends_at > starts_at", name="slot_ends_after_start"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    doctor_id: UUID = Field(foreign_key="doctors.id", ondelete="CASCADE", index=True)
    starts_at: datetime = timestamp_field(index=True)
    ends_at: datetime = timestamp_field()


class AppointmentStatus(StrEnum):
    BOOKED = "booked"
    CANCELLED = "cancelled"


class Appointment(SQLModel, table=True):
    __tablename__ = "appointments"  # type: ignore[assignment]
    __table_args__ = (
        # No double booking, enforced by the database rather than by application code:
        # at most one *active* appointment per slot. Two callers racing for the same slot
        # can both pass a "is it free?" check, but only one INSERT can succeed.
        Index(
            "uq_appointments_active_slot",
            "slot_id",
            unique=True,
            postgresql_where=text("status = 'booked'"),
        ),
        # A retried tool call (network hiccup, model repeating itself) reuses its key
        # and gets the original appointment back instead of a second booking.
        UniqueConstraint("clinic_id", "idempotency_key", name="uq_appointments_idempotency_key"),
        UniqueConstraint("confirmation_code", name="uq_appointments_confirmation_code"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    patient_id: UUID = Field(foreign_key="patients.id", ondelete="CASCADE", index=True)
    slot_id: UUID = Field(foreign_key="slots.id", ondelete="CASCADE", index=True)
    status: AppointmentStatus = Field(default=AppointmentStatus.BOOKED, sa_type=String(20))  # type: ignore[call-overload]
    reason: str | None = Field(default=None, sa_type=Text)  # type: ignore[call-overload]
    # Short code a caller can read back over the phone, e.g. "K7P2QM".
    confirmation_code: str = Field(max_length=12)
    idempotency_key: str | None = Field(default=None, max_length=100)
    # Set when the patient cancelled inside the policy's notice period.
    late_cancellation: bool = False
    # When this appointment replaced another one (reschedule), the old one.
    rescheduled_from_id: UUID | None = Field(default=None, foreign_key="appointments.id")
    created_at: datetime = created_at_field()
    cancelled_at: datetime | None = optional_timestamp_field()


class HumanRequestKind(StrEnum):
    PRESCRIPTION_REFILL = "prescription_refill"
    URGENT_SYMPTOMS = "urgent_symptoms"
    BILLING = "billing"
    OTHER = "other"


class HumanRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class HumanRequest(SQLModel, table=True):
    """Something the receptionist must not decide alone. Staff approve or reject it."""

    __tablename__ = "human_requests"  # type: ignore[assignment]

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    clinic_id: UUID = Field(foreign_key="clinics.id", ondelete="CASCADE", index=True)
    patient_id: UUID | None = Field(default=None, foreign_key="patients.id", ondelete="SET NULL")
    kind: HumanRequestKind = Field(sa_type=String(30))  # type: ignore[call-overload]
    summary: str = Field(sa_type=Text)  # type: ignore[call-overload]
    status: HumanRequestStatus = Field(
        default=HumanRequestStatus.PENDING,
        sa_type=String(20),  # type: ignore[call-overload]
    )
    decision_note: str | None = Field(default=None, sa_type=Text)  # type: ignore[call-overload]
    created_at: datetime = created_at_field()
    decided_at: datetime | None = optional_timestamp_field()
