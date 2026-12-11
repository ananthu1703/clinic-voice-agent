"""Requests the receptionist must hand to clinic staff (refills, urgent symptoms, ...)."""

from typing import Literal
from uuid import UUID

from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import HumanRequest, HumanRequestKind, HumanRequestStatus
from app.models.common import utcnow
from app.services.errors import ConflictError, NotFoundError
from app.services.events import notify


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
    await notify(session, "requests")
    await session.commit()
    return request


async def decide_human_request(
    session: AsyncSession,
    *,
    clinic_id: UUID,
    request_id: UUID,
    decision: Literal["approved", "rejected"],
    note: str | None = None,
) -> HumanRequest:
    """A staff member approves or rejects a request. Each request is decided once."""
    request = await session.get(HumanRequest, request_id, with_for_update=True)
    if request is None or request.clinic_id != clinic_id:
        raise NotFoundError("Request not found.")
    if request.status != HumanRequestStatus.PENDING:
        raise ConflictError(f"This request was already {request.status}.")
    request.status = HumanRequestStatus(decision)
    request.decision_note = (note or "").strip() or None
    request.decided_at = utcnow()
    await notify(session, "requests")
    await session.commit()
    return request
