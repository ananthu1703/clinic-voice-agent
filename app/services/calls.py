"""Call logs: opened when a call starts (so the dashboard shows it live), closed with the
transcript, actions and latency when it ends."""

from typing import Any
from uuid import UUID

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.calls import CallLog, CallStatus
from app.models.common import utcnow
from app.services.events import notify


async def start_call(
    session: AsyncSession, *, clinic_id: UUID, call_id: str, room_name: str, llm_model: str
) -> CallLog:
    call = CallLog(
        clinic_id=clinic_id,
        call_id=call_id,
        room_name=room_name,
        llm_model=llm_model,
        started_at=utcnow(),
    )
    session.add(call)
    await notify(session, "calls")
    await session.commit()
    return call


async def end_call(
    session: AsyncSession,
    *,
    call_id: str,
    transcript: list[dict[str, Any]],
    actions: list[str],
    turn_latencies: list[dict[str, float | None]],
    patient_id: UUID | None,
    emergency: bool,
    usage: dict[str, Any] | None = None,
) -> None:
    call = (await session.exec(select(CallLog).where(CallLog.call_id == call_id))).one()
    call.status = CallStatus.ENDED
    call.ended_at = utcnow()
    call.transcript = transcript
    call.actions = actions
    call.turn_latencies = turn_latencies
    call.patient_id = patient_id
    call.emergency = emergency
    call.usage = usage or {}
    await notify(session, "calls")
    await session.commit()
