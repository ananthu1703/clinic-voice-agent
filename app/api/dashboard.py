"""The clinic staff dashboard: appointments, staff requests, call logs, and a live event
stream that tells the page when to refresh.

No login: this is a demo with fake data. A real deployment would put staff auth (and
per-clinic access checks) in front of every route here.
"""

import asyncio
from collections.abc import AsyncIterable
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel
from sqlmodel import col, select

from app.config import get_settings
from app.db import SessionDep
from app.models import (
    Appointment,
    AppointmentStatus,
    CallLog,
    Clinic,
    Doctor,
    HumanRequest,
    HumanRequestStatus,
    Patient,
    Slot,
)
from app.models.common import utcnow
from app.services import events
from app.services.errors import ConflictError, NotFoundError
from app.services.human_requests import decide_human_request
from app.services.pricing import CallUsage, estimate_cost

router = APIRouter(tags=["dashboard"])
HEARTBEAT_SECONDS = 15


async def current_clinic(session: SessionDep) -> Clinic:
    """The demo has one clinic: the first one created."""
    clinic = (await session.exec(select(Clinic).order_by(col(Clinic.created_at)))).first()
    if clinic is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No clinic yet: run python -m app.seed")
    return clinic


ClinicDep = Annotated[Clinic, Depends(current_clinic)]


class DoctorOut(BaseModel):
    id: UUID
    name: str
    specialty: str


class ClinicOut(BaseModel):
    name: str
    timezone: str
    phone: str
    address: str
    doctors: list[DoctorOut]


@router.get("/clinic", response_model=ClinicOut)
async def get_clinic(clinic: ClinicDep, session: SessionDep) -> ClinicOut:
    doctors = (
        await session.exec(
            select(Doctor).where(Doctor.clinic_id == clinic.id).order_by(col(Doctor.name))
        )
    ).all()
    return ClinicOut(
        name=clinic.name,
        timezone=clinic.timezone,
        phone=clinic.phone,
        address=clinic.address,
        doctors=[DoctorOut(id=d.id, name=d.name, specialty=d.specialty) for d in doctors],
    )


class AppointmentOut(BaseModel):
    id: UUID
    starts_at: datetime
    ends_at: datetime
    doctor_id: UUID
    doctor_name: str
    patient_name: str
    reason: str | None
    status: AppointmentStatus
    confirmation_code: str
    late_cancellation: bool
    created_at: datetime
    cancelled_at: datetime | None
    booked_by_receptionist: bool  # made on a call (vs. the demo's seeded bookings)


@router.get("/appointments", response_model=list[AppointmentOut])
async def list_appointments(
    clinic: ClinicDep,
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=14)] = 7,
    include_cancelled: bool = True,
) -> list[AppointmentOut]:
    now = utcnow()
    query = (
        select(Appointment, Slot, Doctor, Patient)
        .join(Slot, col(Slot.id) == Appointment.slot_id)
        .join(Doctor, col(Doctor.id) == Slot.doctor_id)
        .join(Patient, col(Patient.id) == Appointment.patient_id)
        .where(
            Appointment.clinic_id == clinic.id,
            Slot.starts_at >= now - timedelta(hours=12),
            Slot.starts_at < now + timedelta(days=days),
        )
        .order_by(col(Slot.starts_at), col(Doctor.name))
    )
    if not include_cancelled:
        query = query.where(Appointment.status == AppointmentStatus.BOOKED)
    rows = (await session.exec(query)).all()
    return [
        AppointmentOut(
            id=a.id,
            starts_at=s.starts_at,
            ends_at=s.ends_at,
            doctor_id=d.id,
            doctor_name=d.name,
            patient_name=f"{p.first_name} {p.last_name}",
            reason=a.reason,
            status=a.status,
            confirmation_code=a.confirmation_code,
            late_cancellation=a.late_cancellation,
            created_at=a.created_at,
            cancelled_at=a.cancelled_at,
            # The receptionist books with an idempotency key or moves an existing booking.
            booked_by_receptionist=a.idempotency_key is not None
            or a.rescheduled_from_id is not None,
        )
        for a, s, d, p in rows
    ]


class HumanRequestOut(BaseModel):
    id: UUID
    kind: str
    summary: str
    status: HumanRequestStatus
    patient_name: str | None
    decision_note: str | None
    created_at: datetime
    decided_at: datetime | None


@router.get("/requests", response_model=list[HumanRequestOut])
async def list_requests(
    clinic: ClinicDep, session: SessionDep, limit: Annotated[int, Query(le=100)] = 30
) -> list[HumanRequestOut]:
    rows = (
        await session.exec(
            select(HumanRequest, Patient)
            .join(Patient, col(Patient.id) == HumanRequest.patient_id, isouter=True)
            .where(HumanRequest.clinic_id == clinic.id)
            # Pending first (urgent at the top), then the most recent decisions.
            .order_by(
                col(HumanRequest.status) != HumanRequestStatus.PENDING,
                col(HumanRequest.kind) != "urgent_symptoms",
                col(HumanRequest.created_at).desc(),
            )
            .limit(limit)
        )
    ).all()
    return [
        HumanRequestOut(
            id=r.id,
            kind=r.kind,
            summary=r.summary,
            status=r.status,
            patient_name=f"{p.first_name} {p.last_name}" if p else None,
            decision_note=r.decision_note,
            created_at=r.created_at,
            decided_at=r.decided_at,
        )
        for r, p in rows
    ]


class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = None


@router.post("/requests/{request_id}/decision", response_model=HumanRequestOut)
async def decide(
    request_id: UUID, body: DecisionIn, clinic: ClinicDep, session: SessionDep
) -> HumanRequestOut:
    try:
        decided = await decide_human_request(
            session,
            clinic_id=clinic.id,
            request_id=request_id,
            decision=body.decision,
            note=body.note,
        )
    except NotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, exc.message) from exc
    except ConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.message) from exc
    patient = await session.get(Patient, decided.patient_id) if decided.patient_id else None
    return HumanRequestOut(
        id=decided.id,
        kind=decided.kind,
        summary=decided.summary,
        status=decided.status,
        patient_name=f"{patient.first_name} {patient.last_name}" if patient else None,
        decision_note=decided.decision_note,
        created_at=decided.created_at,
        decided_at=decided.decided_at,
    )


class CallSummary(BaseModel):
    id: UUID
    status: str
    started_at: datetime
    ended_at: datetime | None
    llm_model: str
    patient_name: str | None
    actions: list[str]
    emergency: bool
    turns: int
    p50_ms: int | None
    p95_ms: int | None
    # Estimated cost at list prices (the demo runs on free tiers); None before usage was logged.
    cost_usd: dict[str, float] | None


class CallDetail(CallSummary):
    usage: dict[str, Any]
    transcript: list[dict[str, Any]]
    turn_latencies: list[dict[str, float | None]]


def _percentile_ms(values: list[float], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * fraction))] * 1000)


def _summary(call: CallLog, patient: Patient | None) -> dict[str, Any]:
    totals = [t["total"] for t in call.turn_latencies if t.get("total") is not None]
    return {
        "id": call.id,
        "status": call.status,
        "started_at": call.started_at,
        "ended_at": call.ended_at,
        "llm_model": call.llm_model,
        "patient_name": f"{patient.first_name} {patient.last_name}" if patient else None,
        "actions": call.actions,
        "emergency": call.emergency,
        "turns": len(totals),
        "p50_ms": _percentile_ms(totals, 0.5),  # type: ignore[arg-type]
        "p95_ms": _percentile_ms(totals, 0.95),  # type: ignore[arg-type]
        "cost_usd": estimate_cost(CallUsage.from_dict(call.usage)) if call.usage else None,
    }


@router.get("/calls", response_model=list[CallSummary])
async def list_calls(
    clinic: ClinicDep, session: SessionDep, limit: Annotated[int, Query(le=100)] = 20
) -> list[CallSummary]:
    rows = (
        await session.exec(
            select(CallLog, Patient)
            .join(Patient, col(Patient.id) == CallLog.patient_id, isouter=True)
            .where(CallLog.clinic_id == clinic.id)
            .order_by(col(CallLog.started_at).desc())
            .limit(limit)
        )
    ).all()
    return [CallSummary(**_summary(c, p)) for c, p in rows]


@router.get("/calls/{call_id}", response_model=CallDetail)
async def get_call(call_id: UUID, clinic: ClinicDep, session: SessionDep) -> CallDetail:
    call = await session.get(CallLog, call_id)
    if call is None or call.clinic_id != clinic.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Call not found")
    patient = await session.get(Patient, call.patient_id) if call.patient_id else None
    return CallDetail(
        **_summary(call, patient),
        transcript=call.transcript,
        turn_latencies=call.turn_latencies,
        usage=call.usage,
    )


@router.get("/events", response_class=EventSourceResponse)
async def stream_events(
    request: Request, response: Response, session: SessionDep
) -> AsyncIterable[ServerSentEvent]:
    """Live signals for the dashboard: `appointments`, `requests` or `calls` changed.
    The page refetches that list. A comment every 15 s keeps proxies from closing it."""
    await session.close()  # don't hold a pooled connection for the life of the stream
    # Proxies that compress (Next.js does) would buffer the stream; "no-transform" stops it.
    response.headers["Cache-Control"] = "no-cache, no-transform"
    async with events.listen(get_settings().database_url) as topics:
        yield ServerSentEvent(event="ready", data={})
        while not await request.is_disconnected():
            try:
                topic = await asyncio.wait_for(topics.get(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                yield ServerSentEvent(comment="heartbeat")
                continue
            yield ServerSentEvent(event=topic, data={})
