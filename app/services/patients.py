"""Identifying callers. A caller is matched by last name + date of birth, never by
name alone, and the lookup never lists patients: it returns one match or nothing."""

from datetime import date
from uuid import UUID

from sqlalchemy import func
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Patient
from app.services.errors import AmbiguousPatientError


def _normalize(name: str) -> str:
    return " ".join(name.split()).lower()


async def identify_patient(
    session: AsyncSession,
    *,
    clinic_id: UUID,
    last_name: str,
    date_of_birth: date,
    first_name: str | None = None,
) -> Patient | None:
    query = select(Patient).where(
        Patient.clinic_id == clinic_id,
        func.lower(Patient.last_name) == _normalize(last_name),
        Patient.date_of_birth == date_of_birth,
    )
    if first_name:
        query = query.where(func.lower(Patient.first_name) == _normalize(first_name))
    matches = list((await session.exec(query.limit(2))).all())
    if len(matches) > 1:
        # e.g. twins: same last name, same birthday.
        raise AmbiguousPatientError("More than one patient matches. Please ask for the first name.")
    return matches[0] if matches else None
