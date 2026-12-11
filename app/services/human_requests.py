"""Requests the receptionist must hand to clinic staff (refills, urgent symptoms, ...)."""

from uuid import UUID

from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import HumanRequest, HumanRequestKind


async def create_human_request(
    session: AsyncSession,
    *,
    clinic_id: UUID,
    kind: HumanRequestKind,
    summary: str,
    patient_id: UUID | None = None,
) -> HumanRequest:
    request = HumanRequest(
        clinic_id=clinic_id, kind=kind, summary=summary.strip(), patient_id=patient_id
    )
    session.add(request)
    await session.commit()
    return request
