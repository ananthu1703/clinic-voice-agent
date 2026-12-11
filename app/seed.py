"""Load a fake clinic for development and demos.

    uv run python -m app.seed          # adds the demo clinic if it isn't there,
                                       # and syncs clinic info from knowledge/*.md
    uv run python -m app.seed --reset  # deletes all clinics first, then adds it

Everything here is invented: the clinic, the doctors and the patients.
"""

import argparse
import asyncio
import random
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import delete
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.db import create_engine, create_session_factory
from app.models import Appointment, Clinic, Doctor, Patient, Slot
from app.services.knowledge import sync_folder
from app.services.scheduling import new_confirmation_code

CLINIC_NAME = "Maple Grove Family Clinic"
KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"
TIMEZONE = "America/New_York"
SLOT_MINUTES = 30
OPEN_HOUR, CLOSE_HOUR, LUNCH_HOUR = 9, 17, 12
DAYS_AHEAD = 14

DOCTORS = [
    ("Dr. Priya Raman", "Family medicine"),
    ("Dr. Daniel Okafor", "Internal medicine"),
    ("Dr. Sofia Lindqvist", "Pediatrics"),
]

PATIENTS = [
    ("Emily", "Carter", date(1988, 4, 12), "+1-555-0101"),
    ("James", "Nguyen", date(1975, 9, 3), "+1-555-0102"),
    ("Aisha", "Bello", date(1992, 1, 27), "+1-555-0103"),
    ("Robert", "Hughes", date(1951, 11, 8), "+1-555-0104"),
    ("Maria", "Gonzalez", date(1983, 6, 19), "+1-555-0105"),
    ("Liam", "O'Brien", date(2015, 2, 14), "+1-555-0106"),
    ("Chloe", "Martin", date(1999, 8, 30), "+1-555-0107"),
    ("David", "Kim", date(1967, 3, 21), "+1-555-0108"),
    # Twins: same last name and birthday, so callers must give a first name too.
    ("Noah", "Patel", date(2010, 7, 7), "+1-555-0109"),
    ("Ava", "Patel", date(2010, 7, 7), "+1-555-0109"),
]


def _working_days(start: date, count: int) -> list[date]:
    days, current = [], start
    while len(days) < count:
        if current.weekday() < 5:  # Monday-Friday
            days.append(current)
        current += timedelta(days=1)
    return days


def _slot_times(day: date, tz: ZoneInfo) -> list[datetime]:
    times = []
    for hour in range(OPEN_HOUR, CLOSE_HOUR):
        if hour == LUNCH_HOUR:
            continue
        for minute in range(0, 60, SLOT_MINUTES):
            local = datetime.combine(day, time(hour, minute), tzinfo=tz)
            times.append(local.astimezone(UTC))
    return times


async def seed_demo_clinic(session: AsyncSession, *, today: date | None = None) -> UUID:
    """Create the demo clinic with two weeks of slots and some booked appointments."""
    tz = ZoneInfo(TIMEZONE)
    today = today or datetime.now(tz).date()
    rng = random.Random(42)  # same demo data every time

    clinic = Clinic(
        name=CLINIC_NAME,
        timezone=TIMEZONE,
        phone="+1-555-0100",
        address="120 Maple Grove Ave, Springfield",
    )
    session.add(clinic)
    # Flush in dependency order: the models have no ORM relationships, so SQLAlchemy
    # can't work out on its own that a clinic must exist before its appointments.
    await session.flush()
    doctors = [Doctor(clinic_id=clinic.id, name=n, specialty=s) for n, s in DOCTORS]
    patients = [
        Patient(clinic_id=clinic.id, first_name=f, last_name=l, date_of_birth=d, phone=p)
        for f, l, d, p in PATIENTS
    ]
    session.add_all(doctors + patients)
    await session.flush()

    slots = [
        Slot(
            clinic_id=clinic.id,
            doctor_id=doctor.id,
            starts_at=starts_at,
            ends_at=starts_at + timedelta(minutes=SLOT_MINUTES),
        )
        for day in _working_days(today + timedelta(days=1), DAYS_AHEAD)
        for doctor in doctors
        for starts_at in _slot_times(day, tz)
    ]
    session.add_all(slots)
    await session.flush()

    # About a third of the slots are already taken, so "find a free time" is realistic.
    reasons = ["Annual check-up", "Follow-up visit", "Flu symptoms", "Blood test results", None]
    for slot in rng.sample(slots, k=len(slots) // 3):
        session.add(
            Appointment(
                clinic_id=clinic.id,
                patient_id=rng.choice(patients).id,
                slot_id=slot.id,
                reason=rng.choice(reasons),
                confirmation_code=new_confirmation_code(),
            )
        )
    await session.commit()
    return clinic.id


async def main(reset: bool) -> None:
    engine = create_engine(get_settings().database_url)
    try:
        async with create_session_factory(engine)() as session:
            if reset:
                await session.exec(delete(Clinic))  # cascades to everything else
                await session.commit()
            existing = (
                await session.exec(select(Clinic.id).where(Clinic.name == CLINIC_NAME))
            ).first()
            if existing is None:
                clinic_id = await seed_demo_clinic(session)
                print(f"Created demo clinic {CLINIC_NAME} ({clinic_id}).")
            else:
                clinic_id = existing
                print(f"Demo clinic already exists ({existing}). Use --reset to rebuild it.")
            # Always re-sync clinic info: edited pages are updated, unchanged ones skipped.
            report = await sync_folder(session, clinic_id=clinic_id, folder=KNOWLEDGE_DIR)
            print("Clinic info:", {k: v for k, v in report.items() if v})
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset", action="store_true", help="delete all clinics first")
    asyncio.run(main(parser.parse_args().reset))
