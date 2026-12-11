from datetime import date

import pytest
from sqlmodel.ext.asyncio.session import AsyncSession

from app.agent.safety import detect_emergency
from app.models import HumanRequestKind, HumanRequestStatus
from app.services.errors import AmbiguousPatientError
from app.services.human_requests import create_human_request
from app.services.patients import identify_patient
from tests.factories import make_clinic, make_patient

TWINS_DOB = date(2010, 7, 7)


async def test_identifies_patient_by_last_name_and_birthday(session: AsyncSession) -> None:
    clinic = await make_clinic(session)
    emily = await make_patient(session, clinic.id)

    found = await identify_patient(
        session, clinic_id=clinic.id, last_name="  carter ", date_of_birth=date(1988, 4, 12)
    )

    assert found is not None and found.id == emily.id


async def test_wrong_birthday_finds_nobody(session: AsyncSession) -> None:
    clinic = await make_clinic(session)
    await make_patient(session, clinic.id)

    found = await identify_patient(
        session, clinic_id=clinic.id, last_name="Carter", date_of_birth=date(1988, 4, 13)
    )

    assert found is None


async def test_patients_of_another_clinic_are_invisible(session: AsyncSession) -> None:
    clinic, other = await make_clinic(session), await make_clinic(session)
    await make_patient(session, other.id)

    found = await identify_patient(
        session, clinic_id=clinic.id, last_name="Carter", date_of_birth=date(1988, 4, 12)
    )

    assert found is None


async def test_twins_need_a_first_name(session: AsyncSession) -> None:
    clinic = await make_clinic(session)
    await make_patient(
        session, clinic.id, first_name="Noah", last_name="Patel", date_of_birth=TWINS_DOB
    )
    ava = await make_patient(
        session, clinic.id, first_name="Ava", last_name="Patel", date_of_birth=TWINS_DOB
    )

    with pytest.raises(AmbiguousPatientError):
        await identify_patient(
            session, clinic_id=clinic.id, last_name="Patel", date_of_birth=TWINS_DOB
        )
    found = await identify_patient(
        session, clinic_id=clinic.id, last_name="Patel", date_of_birth=TWINS_DOB, first_name="ava"
    )
    assert found is not None and found.id == ava.id


async def test_human_request_starts_pending(session: AsyncSession) -> None:
    clinic = await make_clinic(session)

    request = await create_human_request(
        session,
        clinic_id=clinic.id,
        kind=HumanRequestKind.PRESCRIPTION_REFILL,
        summary=" Refill of lisinopril 10mg ",
    )

    assert request.status == HumanRequestStatus.PENDING
    assert request.summary == "Refill of lisinopril 10mg"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I have really bad chest pain", "chest pain"),
        ("my dad can’t breathe properly", "can't breathe"),
        ("she's having trouble breathing", "can't breathe"),
        ("I think he's having a stroke", "stroke signs"),
        ("my son passed out and won't wake up", "unconscious"),
        ("I want to kill myself", "suicide or self-harm"),
        ("my throat is swelling after eating peanuts", "severe allergic reaction"),
    ],
)
def test_detects_emergencies(text: str, expected: str) -> None:
    assert detect_emergency(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "I'd like to book a check-up next Tuesday",
        "Can I move my appointment with Dr. Raman?",
        "I need a refill for my blood pressure medicine",
        "Do you take Blue Cross insurance?",
        "I had a chest X-ray last week, are the results back?",
    ],
)
def test_normal_requests_are_not_emergencies(text: str) -> None:
    assert detect_emergency(text) is None
