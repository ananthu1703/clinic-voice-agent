"""Small helpers that build test data directly in the database."""

from datetime import date, datetime, timedelta
from uuid import UUID

from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Clinic, Doctor, Patient, Slot


async def make_clinic(session: AsyncSession) -> Clinic:
    clinic = Clinic(
        name="Test Clinic", timezone="America/New_York", phone="+1-555-0000", address="1 Test St"
    )
    session.add(clinic)
    await session.commit()
    return clinic


async def make_doctor(session: AsyncSession, clinic_id: UUID, name: str = "Dr. Test") -> Doctor:
    doctor = Doctor(clinic_id=clinic_id, name=name, specialty="Family medicine")
    session.add(doctor)
    await session.commit()
    return doctor


async def make_patient(
    session: AsyncSession,
    clinic_id: UUID,
    *,
    first_name: str = "Emily",
    last_name: str = "Carter",
    date_of_birth: date = date(1988, 4, 12),
) -> Patient:
    patient = Patient(
        clinic_id=clinic_id,
        first_name=first_name,
        last_name=last_name,
        date_of_birth=date_of_birth,
        phone="+1-555-0101",
    )
    session.add(patient)
    await session.commit()
    return patient


async def make_slot(
    session: AsyncSession, clinic_id: UUID, doctor_id: UUID, starts_at: datetime
) -> Slot:
    slot = Slot(
        clinic_id=clinic_id,
        doctor_id=doctor_id,
        starts_at=starts_at,
        ends_at=starts_at + timedelta(minutes=30),
    )
    session.add(slot)
    await session.commit()
    return slot
