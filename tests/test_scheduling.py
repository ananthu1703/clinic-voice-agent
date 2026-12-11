import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Appointment, AppointmentStatus
from app.services import scheduling
from app.services.errors import ConflictError, NotFoundError, SlotUnavailableError
from tests.factories import make_clinic, make_doctor, make_patient, make_slot

NOW = datetime(2026, 12, 14, 14, 0, tzinfo=UTC)


@pytest.fixture
async def world(session: AsyncSession) -> dict:
    clinic = await make_clinic(session)
    doctor = await make_doctor(session, clinic.id)
    emily = await make_patient(session, clinic.id)
    james = await make_patient(session, clinic.id, first_name="James", last_name="Nguyen")
    tomorrow = await make_slot(session, clinic.id, doctor.id, NOW + timedelta(days=1))
    in_two_days = await make_slot(session, clinic.id, doctor.id, NOW + timedelta(days=2))
    soon = await make_slot(session, clinic.id, doctor.id, NOW + timedelta(hours=3))
    past = await make_slot(session, clinic.id, doctor.id, NOW - timedelta(hours=1))
    return {
        "clinic": clinic,
        "doctor": doctor,
        "emily": emily,
        "james": james,
        "tomorrow": tomorrow,
        "in_two_days": in_two_days,
        "soon": soon,
        "past": past,
    }


async def _book(session: AsyncSession, world: dict, patient: str, slot: str, **kwargs):
    return await scheduling.book_appointment(
        session,
        clinic_id=world["clinic"].id,
        patient_id=world[patient].id,
        slot_id=world[slot].id,
        now=NOW,
        **kwargs,
    )


async def test_open_slots_exclude_booked_and_past(session: AsyncSession, world: dict) -> None:
    await _book(session, world, "emily", "tomorrow")

    slots = await scheduling.find_open_slots(
        session,
        clinic_id=world["clinic"].id,
        start=NOW - timedelta(days=1),
        end=NOW + timedelta(days=7),
        now=NOW,
    )

    assert [s.slot_id for s in slots] == [world["soon"].id, world["in_two_days"].id]


async def test_booking_returns_a_spoken_friendly_confirmation_code(
    session: AsyncSession, world: dict
) -> None:
    appointment = await _book(session, world, "emily", "tomorrow", reason="Check-up")

    assert appointment.status == AppointmentStatus.BOOKED
    assert len(appointment.confirmation_code) == 6
    assert not set(appointment.confirmation_code) & set("0O1IL")


async def test_cannot_book_a_taken_slot(session: AsyncSession, world: dict) -> None:
    await _book(session, world, "emily", "tomorrow")

    with pytest.raises(SlotUnavailableError):
        await _book(session, world, "james", "tomorrow")


async def test_cannot_book_a_past_slot(session: AsyncSession, world: dict) -> None:
    with pytest.raises(SlotUnavailableError):
        await _book(session, world, "emily", "past")


async def test_two_callers_racing_for_one_slot_only_one_wins(
    session_factory: async_sessionmaker[AsyncSession], session: AsyncSession, world: dict
) -> None:
    """Both calls pass the "is it free?" check at the same moment; the database's
    partial unique index lets exactly one INSERT through."""

    async def attempt(patient: str) -> str:
        async with session_factory() as own_session:
            try:
                await _book(own_session, world, patient, "tomorrow")
                return "booked"
            except SlotUnavailableError:
                return "taken"

    results = await asyncio.gather(*(attempt(p) for p in ["emily", "james"] * 5))

    assert sorted(results).count("booked") == 1
    booked = (
        await session.exec(
            select(Appointment).where(Appointment.status == AppointmentStatus.BOOKED)
        )
    ).all()
    assert len(booked) == 1


async def test_retried_booking_with_same_key_returns_the_original(
    session: AsyncSession, world: dict
) -> None:
    first = await _book(session, world, "emily", "tomorrow", idempotency_key="call-1:turn-4")
    retry = await _book(session, world, "emily", "tomorrow", idempotency_key="call-1:turn-4")

    assert retry.id == first.id
    count = len((await session.exec(select(Appointment))).all())
    assert count == 1


async def test_same_key_for_a_different_booking_is_rejected(
    session: AsyncSession, world: dict
) -> None:
    await _book(session, world, "emily", "tomorrow", idempotency_key="call-1:turn-4")

    with pytest.raises(ConflictError):
        await _book(session, world, "emily", "in_two_days", idempotency_key="call-1:turn-4")


async def test_cancel_with_enough_notice_is_not_late(session: AsyncSession, world: dict) -> None:
    appointment = await _book(session, world, "emily", "in_two_days")

    cancelled = await scheduling.cancel_appointment(
        session,
        clinic_id=world["clinic"].id,
        patient_id=world["emily"].id,
        appointment_id=appointment.id,
        now=NOW,
    )

    assert cancelled.status == AppointmentStatus.CANCELLED
    assert cancelled.late_cancellation is False


async def test_cancel_inside_24_hours_is_flagged_late(session: AsyncSession, world: dict) -> None:
    appointment = await _book(session, world, "emily", "soon")

    cancelled = await scheduling.cancel_appointment(
        session,
        clinic_id=world["clinic"].id,
        patient_id=world["emily"].id,
        appointment_id=appointment.id,
        now=NOW,
    )

    assert cancelled.late_cancellation is True


async def test_a_cancelled_slot_can_be_booked_again(session: AsyncSession, world: dict) -> None:
    appointment = await _book(session, world, "emily", "tomorrow")
    await scheduling.cancel_appointment(
        session,
        clinic_id=world["clinic"].id,
        patient_id=world["emily"].id,
        appointment_id=appointment.id,
        now=NOW,
    )

    rebooked = await _book(session, world, "james", "tomorrow")

    assert rebooked.status == AppointmentStatus.BOOKED


async def test_cannot_cancel_someone_elses_appointment(session: AsyncSession, world: dict) -> None:
    appointment = await _book(session, world, "emily", "tomorrow")

    with pytest.raises(NotFoundError):
        await scheduling.cancel_appointment(
            session,
            clinic_id=world["clinic"].id,
            patient_id=world["james"].id,
            appointment_id=appointment.id,
            now=NOW,
        )


async def test_reschedule_moves_the_appointment(session: AsyncSession, world: dict) -> None:
    old = await _book(session, world, "emily", "tomorrow", reason="Check-up")

    new = await scheduling.reschedule_appointment(
        session,
        clinic_id=world["clinic"].id,
        patient_id=world["emily"].id,
        appointment_id=old.id,
        new_slot_id=world["in_two_days"].id,
        now=NOW,
    )

    await session.refresh(old)
    assert old.status == AppointmentStatus.CANCELLED
    assert new.slot_id == world["in_two_days"].id
    assert new.reason == "Check-up"
    assert new.rescheduled_from_id == old.id


async def test_reschedule_to_a_taken_slot_keeps_the_original(
    session: AsyncSession, world: dict
) -> None:
    old = await _book(session, world, "emily", "tomorrow")
    await _book(session, world, "james", "in_two_days")

    with pytest.raises(SlotUnavailableError):
        await scheduling.reschedule_appointment(
            session,
            clinic_id=world["clinic"].id,
            patient_id=world["emily"].id,
            appointment_id=old.id,
            new_slot_id=world["in_two_days"].id,
            now=NOW,
        )

    await session.refresh(old)
    assert old.status == AppointmentStatus.BOOKED


async def test_reschedule_race_never_leaves_two_bookings(
    session_factory: async_sessionmaker[AsyncSession], session: AsyncSession, world: dict
) -> None:
    """Emily moves to a slot while James books the same slot. Whoever loses, the
    database ends with exactly one booking on that slot and Emily keeps one appointment."""
    emily_appt = await _book(session, world, "emily", "tomorrow")

    async def emily_moves() -> None:
        async with session_factory() as s:
            try:
                await scheduling.reschedule_appointment(
                    s,
                    clinic_id=world["clinic"].id,
                    patient_id=world["emily"].id,
                    appointment_id=emily_appt.id,
                    new_slot_id=world["in_two_days"].id,
                    now=NOW,
                )
            except SlotUnavailableError:
                pass

    async def james_books() -> None:
        async with session_factory() as s:
            try:
                await _book(s, world, "james", "in_two_days")
            except SlotUnavailableError:
                pass

    await asyncio.gather(emily_moves(), james_books())

    booked = list(
        (
            await session.exec(
                select(Appointment).where(Appointment.status == AppointmentStatus.BOOKED)
            )
        ).all()
    )
    assert sum(a.slot_id == world["in_two_days"].id for a in booked) == 1
    assert sum(a.patient_id == world["emily"].id for a in booked) == 1


async def test_upcoming_appointments_only_lists_this_patients_future_bookings(
    session: AsyncSession, world: dict
) -> None:
    await _book(session, world, "emily", "tomorrow")
    await _book(session, world, "james", "in_two_days")

    upcoming = await scheduling.list_upcoming_appointments(
        session, clinic_id=world["clinic"].id, patient_id=world["emily"].id, now=NOW
    )

    assert [a.doctor_name for a in upcoming] == ["Dr. Test"]
