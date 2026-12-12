from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.agent.toolbox import CallState, ClinicToolbox, ToolRefusal, spell_code, spoken_time
from app.models import Appointment, AppointmentStatus, HumanRequest, HumanRequestKind
from tests.factories import make_clinic, make_doctor, make_patient, make_slot

# Friday Dec 11 2026, 10:00 in New York.
NOW = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
NY = ZoneInfo("America/New_York")


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=NY).astimezone(UTC)


@pytest.fixture
async def toolbox(
    session_factory: async_sessionmaker[AsyncSession], session: AsyncSession
) -> ClinicToolbox:
    clinic = await make_clinic(session)
    raman = await make_doctor(session, clinic.id, "Dr. Priya Raman")
    okafor = await make_doctor(session, clinic.id, "Dr. Daniel Okafor")
    await make_patient(session, clinic.id)  # Emily Carter, 1988-04-12
    for day, hour, doctor in [
        (14, 9, raman),
        (14, 10, raman),
        (14, 14, okafor),
        (15, 9, okafor),
        (16, 15, raman),
        (17, 11, raman),
    ]:
        await make_slot(session, clinic.id, doctor.id, at(day, hour))
    return ClinicToolbox(session_factory, clinic, CallState(call_id="call-1"), now=lambda: NOW)


async def confirmed(action, *args, **kwargs):  # type: ignore[no-untyped-def]
    """Propose in one turn, then act in the next (after the caller's yes)."""
    ask = await action(*args, turn="t1", **kwargs)
    assert ask.startswith("Not done yet")
    return await action(*args, turn="t2", **kwargs)


async def verify_emily(toolbox: ClinicToolbox) -> None:
    result = await toolbox.verify_patient("Carter", date(1988, 4, 12))
    assert result.startswith("Verified")


def test_times_and_codes_are_said_the_way_people_say_them() -> None:
    assert spoken_time(at(14, 9, 30), NY) == "Monday, December 14 at 9:30 AM"
    assert spoken_time(at(14, 14), NY) == "Monday, December 14 at 2 PM"
    assert spell_code("K7P2QM") == "K, 7, P, 2, Q, M"


async def test_appointments_need_a_verified_caller(toolbox: ClinicToolbox) -> None:
    await toolbox.find_available_times()

    with pytest.raises(ToolRefusal, match="verify_patient"):
        await toolbox.book_appointment(1, turn="t1")
    with pytest.raises(ToolRefusal, match="verify_patient"):
        await toolbox.list_my_appointments()


async def test_wrong_details_reveal_nothing_and_attempts_are_limited(
    toolbox: ClinicToolbox,
) -> None:
    for _ in range(3):
        result = await toolbox.verify_patient("Carter", date(1990, 1, 1))
        assert "No patient matches" in result
        assert "Emily" not in result

    with pytest.raises(ToolRefusal, match="Too many failed attempts"):
        await toolbox.verify_patient("Carter", date(1988, 4, 12))
    assert toolbox.state.patient_id is None


async def test_offered_times_are_numbered_options_spread_over_days(
    toolbox: ClinicToolbox,
) -> None:
    result = await toolbox.find_available_times()

    assert "Option 1: Monday, December 14 at 9 AM with Dr. Priya Raman" in result
    assert len(toolbox.state.offered_slots) == 5
    # One slot per day first, so the 5 options cover 4 different days.
    assert "Tuesday" in result and "Wednesday" in result and "Thursday" in result
    assert "-" not in "".join(str(k) for k in toolbox.state.offered_slots)  # no ids leak


async def test_filters_by_doctor_and_time_of_day(toolbox: ClinicToolbox) -> None:
    afternoon = await toolbox.find_available_times(time_of_day="afternoon")
    okafor = await toolbox.find_available_times(doctor_name="okafor")
    unknown = await toolbox.find_available_times(doctor_name="Dr. House")

    assert "9 AM" not in afternoon and "2 PM" in afternoon
    assert "Raman" not in okafor and "Okafor" in okafor
    assert "The doctors are: " in unknown


async def test_book_with_an_option_number_and_read_back_the_code(
    toolbox: ClinicToolbox, session: AsyncSession
) -> None:
    await verify_emily(toolbox)
    await toolbox.find_available_times()

    result = await confirmed(toolbox.book_appointment, 1, reason="Check-up")

    assert result.startswith("Booked for Monday, December 14 at 9 AM with Dr. Priya Raman")
    appointment = (await session.exec(select(Appointment))).one()
    assert spell_code(appointment.confirmation_code) in result


async def test_a_repeated_tool_call_does_not_book_twice(
    toolbox: ClinicToolbox, session: AsyncSession
) -> None:
    await verify_emily(toolbox)
    await toolbox.find_available_times()

    first = await confirmed(toolbox.book_appointment, 1)
    # The whole exchange again (a retried call, or the model asking twice): still one booking.
    await toolbox.book_appointment(1, turn="t3")
    second = await toolbox.book_appointment(1, turn="t4")

    assert first == second
    assert len((await session.exec(select(Appointment))).all()) == 1


async def test_an_option_that_was_never_offered_is_refused(toolbox: ClinicToolbox) -> None:
    await verify_emily(toolbox)

    with pytest.raises(ToolRefusal, match="find_available_times"):
        await toolbox.book_appointment(3, turn="t1")


async def test_reschedule_and_cancel_use_listed_appointment_numbers(
    toolbox: ClinicToolbox, session: AsyncSession
) -> None:
    await verify_emily(toolbox)
    await toolbox.find_available_times()
    await confirmed(toolbox.book_appointment, 1)

    listing = await toolbox.list_my_appointments()
    assert "Appointment 1: Monday, December 14 at 9 AM" in listing
    await toolbox.find_available_times(from_date=date(2026, 12, 17))
    moved = await confirmed(toolbox.reschedule_appointment, 1, 1)
    assert moved.startswith("Moved to Thursday, December 17 at 11 AM")

    await toolbox.list_my_appointments()
    cancelled = await confirmed(toolbox.cancel_appointment, 1)

    assert cancelled == "Cancelled. No fee applies."
    statuses = (await session.exec(select(Appointment.status))).all()
    assert sorted(statuses) == [AppointmentStatus.CANCELLED, AppointmentStatus.CANCELLED]


async def test_clinic_info_answers_or_says_it_does_not_know(
    toolbox: ClinicToolbox, session: AsyncSession
) -> None:
    from pathlib import Path

    from app.services.knowledge import sync_folder

    root = Path(__file__).resolve().parent.parent
    await sync_folder(session, clinic_id=toolbox.clinic.id, folder=root / "knowledge")

    answer = await toolbox.search_clinic_info("is there parking")
    unknown = await toolbox.search_clinic_info("what's the capital of France")

    assert "[Hours and location - Parking]" in answer
    assert unknown.startswith("Nothing in the clinic's information answers this")


async def test_staff_follow_up_is_linked_to_the_verified_patient(
    toolbox: ClinicToolbox, session: AsyncSession
) -> None:
    await verify_emily(toolbox)

    result = await toolbox.request_staff_follow_up(
        HumanRequestKind.PRESCRIPTION_REFILL, "Lisinopril 10 mg, running out Friday"
    )

    assert "two business days" in result
    request = (await session.exec(select(HumanRequest))).one()
    assert request.patient_id == toolbox.state.patient_id
    assert toolbox.state.actions[-1] == "staff request: prescription_refill"


async def test_search_window_is_capped_at_two_weeks(toolbox: ClinicToolbox) -> None:
    result = await toolbox.find_available_times(from_date=NOW.date() + timedelta(days=30))

    assert "too far ahead" in result


async def test_refills_and_billing_need_a_verified_caller(toolbox: ClinicToolbox) -> None:
    with pytest.raises(ToolRefusal, match="verify_patient"):
        await toolbox.request_staff_follow_up(HumanRequestKind.PRESCRIPTION_REFILL, "Lisinopril")
    with pytest.raises(ToolRefusal, match="verify_patient"):
        await toolbox.request_staff_follow_up(HumanRequestKind.BILLING, "Wrong bill")

    # A general message needs no identity (e.g. someone asking for a callback).
    result = await toolbox.request_staff_follow_up(HumanRequestKind.OTHER, "Please call back")
    assert "staff" in result


async def test_booking_waits_for_the_callers_yes_in_a_later_turn(
    toolbox: ClinicToolbox, session: AsyncSession
) -> None:
    await verify_emily(toolbox)
    await toolbox.find_available_times()

    ask = await toolbox.book_appointment(1, turn="t1")
    same_turn = await toolbox.book_appointment(1, turn="t1")  # the model "confirms" itself

    assert ask.startswith("Not done yet")
    assert "Shall I book Monday, December 14 at 9 AM with Dr. Priya Raman?" in ask
    assert same_turn.startswith("Not done yet")
    assert (await session.exec(select(Appointment))).all() == []

    booked = await toolbox.book_appointment(1, turn="t2")  # after the caller said yes
    assert booked.startswith("Booked for")


async def test_cancel_reads_back_the_appointment_first(toolbox: ClinicToolbox) -> None:
    await verify_emily(toolbox)
    await toolbox.find_available_times()
    await confirmed(toolbox.book_appointment, 1)
    await toolbox.list_my_appointments()

    ask = await toolbox.cancel_appointment(1, turn="t5")

    assert "Shall I cancel your appointment on Monday, December 14 at 9 AM" in ask
