"""Appointments: find free slots, book, reschedule, cancel.

Correctness lives in the database where it can: the partial unique index
`uq_appointments_active_slot` makes double booking impossible even when two calls race,
and `uq_appointments_idempotency_key` makes a retried booking return the first result.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, exists
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.models import Appointment, AppointmentStatus, Doctor, Patient, Slot
from app.models.common import utcnow
from app.services.db_errors import violated_constraint
from app.services.errors import ConflictError, NotFoundError, SlotUnavailableError
from app.services.events import notify

# No 0/O or 1/I/L: the code is read aloud over the phone.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 6
_CODE_ATTEMPTS = 3


@dataclass(frozen=True)
class OpenSlot:
    slot_id: UUID
    doctor_id: UUID
    doctor_name: str
    specialty: str
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True)
class UpcomingAppointment:
    appointment_id: UUID
    confirmation_code: str
    doctor_name: str
    starts_at: datetime
    reason: str | None


def new_confirmation_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))


def _slot_is_taken():  # type: ignore[no-untyped-def]
    return exists().where(
        and_(
            Appointment.slot_id == Slot.id,
            Appointment.status == AppointmentStatus.BOOKED,
        )
    )


async def find_open_slots(
    session: AsyncSession,
    *,
    clinic_id: UUID,
    start: datetime,
    end: datetime,
    doctor_id: UUID | None = None,
    limit: int = 10,
    now: datetime | None = None,
) -> list[OpenSlot]:
    """Free slots between `start` and `end`, earliest first. Past slots never count."""
    now = now or utcnow()
    query = (
        select(Slot, Doctor)
        .join(Doctor, Doctor.id == Slot.doctor_id)
        .where(
            Slot.clinic_id == clinic_id,
            Slot.starts_at >= max(start, now),
            Slot.starts_at < end,
            ~_slot_is_taken(),
        )
        .order_by(Slot.starts_at, Doctor.name)
        .limit(limit)
    )
    if doctor_id is not None:
        query = query.where(Slot.doctor_id == doctor_id)
    rows = (await session.exec(query)).all()
    return [
        OpenSlot(
            slot_id=slot.id,
            doctor_id=doctor.id,
            doctor_name=doctor.name,
            specialty=doctor.specialty,
            starts_at=slot.starts_at,
            ends_at=slot.ends_at,
        )
        for slot, doctor in rows
    ]


async def list_upcoming_appointments(
    session: AsyncSession, *, clinic_id: UUID, patient_id: UUID, now: datetime | None = None
) -> list[UpcomingAppointment]:
    now = now or utcnow()
    rows = (
        await session.exec(
            select(Appointment, Slot, Doctor)
            .join(Slot, Slot.id == Appointment.slot_id)
            .join(Doctor, Doctor.id == Slot.doctor_id)
            .where(
                Appointment.clinic_id == clinic_id,
                Appointment.patient_id == patient_id,
                Appointment.status == AppointmentStatus.BOOKED,
                Slot.starts_at >= now,
            )
            .order_by(Slot.starts_at)
        )
    ).all()
    return [
        UpcomingAppointment(
            appointment_id=appointment.id,
            confirmation_code=appointment.confirmation_code,
            doctor_name=doctor.name,
            starts_at=slot.starts_at,
            reason=appointment.reason,
        )
        for appointment, slot, doctor in rows
    ]


async def _get_patient(session: AsyncSession, clinic_id: UUID, patient_id: UUID) -> Patient:
    patient = await session.get(Patient, patient_id)
    if patient is None or patient.clinic_id != clinic_id:
        raise NotFoundError("I couldn't find that patient record.")
    return patient


async def _get_bookable_slot(
    session: AsyncSession, clinic_id: UUID, slot_id: UUID, now: datetime
) -> Slot:
    slot = await session.get(Slot, slot_id)
    if slot is None or slot.clinic_id != clinic_id:
        raise SlotUnavailableError("That time slot doesn't exist.")
    if slot.starts_at <= now:
        raise SlotUnavailableError("That time has already passed.")
    return slot


async def _get_patients_appointment(
    session: AsyncSession, clinic_id: UUID, patient_id: UUID, appointment_id: UUID
) -> Appointment:
    appointment = await session.get(Appointment, appointment_id)
    # Same message whether it doesn't exist or belongs to someone else: a caller
    # must not learn that another patient's appointment exists.
    if (
        appointment is None
        or appointment.clinic_id != clinic_id
        or appointment.patient_id != patient_id
    ):
        raise NotFoundError("I couldn't find that appointment for this patient.")
    return appointment


async def _find_by_idempotency_key(
    session: AsyncSession, clinic_id: UUID, key: str
) -> Appointment | None:
    return (
        await session.exec(
            select(Appointment).where(
                Appointment.clinic_id == clinic_id, Appointment.idempotency_key == key
            )
        )
    ).first()


def _replay(existing: Appointment, patient_id: UUID, slot_id: UUID) -> Appointment:
    """The same request again returns the original booking; a different one is a bug."""
    if existing.patient_id != patient_id or existing.slot_id != slot_id:
        raise ConflictError("This request id was already used for a different booking.")
    return existing


async def book_appointment(
    session: AsyncSession,
    *,
    clinic_id: UUID,
    patient_id: UUID,
    slot_id: UUID,
    reason: str | None = None,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> Appointment:
    now = now or utcnow()
    if idempotency_key is not None:
        existing = await _find_by_idempotency_key(session, clinic_id, idempotency_key)
        if existing is not None:
            return _replay(existing, patient_id, slot_id)

    await _get_patient(session, clinic_id, patient_id)
    await _get_bookable_slot(session, clinic_id, slot_id, now)

    for _ in range(_CODE_ATTEMPTS):
        appointment = Appointment(
            clinic_id=clinic_id,
            patient_id=patient_id,
            slot_id=slot_id,
            reason=reason,
            idempotency_key=idempotency_key,
            confirmation_code=new_confirmation_code(),
        )
        session.add(appointment)
        try:
            await notify(session, "appointments")
            await session.commit()
            return appointment
        except IntegrityError as exc:
            await session.rollback()
            constraint = violated_constraint(exc)
            if constraint == "uq_appointments_active_slot":
                raise SlotUnavailableError("Sorry, that time was just taken.") from exc
            if constraint == "uq_appointments_idempotency_key" and idempotency_key:
                # A concurrent retry with the same key won the race: return its result.
                existing = await _find_by_idempotency_key(session, clinic_id, idempotency_key)
                if existing is not None:
                    return _replay(existing, patient_id, slot_id)
            if constraint != "uq_appointments_confirmation_code":
                raise
            # Confirmation code collision (rare): try again with a new code.
    raise ConflictError("Couldn't generate a unique confirmation code. Please try again.")


async def cancel_appointment(
    session: AsyncSession,
    *,
    clinic_id: UUID,
    patient_id: UUID,
    appointment_id: UUID,
    now: datetime | None = None,
) -> Appointment:
    """Cancel. Inside the notice period it's still allowed, but flagged as late."""
    now = now or utcnow()
    appointment = await _get_patients_appointment(session, clinic_id, patient_id, appointment_id)
    if appointment.status == AppointmentStatus.CANCELLED:
        raise ConflictError("That appointment is already cancelled.")
    slot = await session.get(Slot, appointment.slot_id)
    assert slot is not None  # foreign key
    if slot.starts_at <= now:
        raise ConflictError("That appointment has already started, so it can't be cancelled.")

    notice = timedelta(hours=get_settings().cancellation_notice_hours)
    appointment.status = AppointmentStatus.CANCELLED
    appointment.cancelled_at = now
    appointment.late_cancellation = slot.starts_at - now < notice
    await notify(session, "appointments")
    await session.commit()
    return appointment


async def reschedule_appointment(
    session: AsyncSession,
    *,
    clinic_id: UUID,
    patient_id: UUID,
    appointment_id: UUID,
    new_slot_id: UUID,
    now: datetime | None = None,
) -> Appointment:
    """Move to another slot in one transaction: the patient never ends up with both
    appointments, or with neither (if the new slot is taken, the old one stays)."""
    now = now or utcnow()
    old = await _get_patients_appointment(session, clinic_id, patient_id, appointment_id)
    if old.status != AppointmentStatus.BOOKED:
        raise ConflictError("That appointment is cancelled, so it can't be moved.")
    if old.slot_id == new_slot_id:
        raise ConflictError("The appointment is already at that time.")
    old_slot = await session.get(Slot, old.slot_id)
    assert old_slot is not None  # foreign key
    if old_slot.starts_at <= now:
        raise ConflictError("That appointment has already started, so it can't be moved.")
    await _get_bookable_slot(session, clinic_id, new_slot_id, now)

    old.status = AppointmentStatus.CANCELLED
    old.cancelled_at = now
    new = Appointment(
        clinic_id=clinic_id,
        patient_id=patient_id,
        slot_id=new_slot_id,
        reason=old.reason,
        confirmation_code=new_confirmation_code(),
        rescheduled_from_id=old.id,
    )
    session.add(new)
    try:
        await notify(session, "appointments")
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()  # the old appointment is booked again
        if violated_constraint(exc) == "uq_appointments_active_slot":
            raise SlotUnavailableError("Sorry, that time was just taken.") from exc
        raise
    return new
