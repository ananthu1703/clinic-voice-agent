import asyncio
import os
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel.ext.asyncio.session import AsyncSession

from app.main import app
from app.models import HumanRequestKind
from app.models.common import utcnow
from app.services import calls, events, scheduling
from app.services.human_requests import create_human_request
from tests.factories import make_clinic, make_doctor, make_patient, make_slot


@pytest.fixture
async def clinic_data(session: AsyncSession) -> dict:
    clinic = await make_clinic(session)
    doctor = await make_doctor(session, clinic.id, "Dr. Priya Raman")
    emily = await make_patient(session, clinic.id)
    slot = await make_slot(session, clinic.id, doctor.id, utcnow() + timedelta(days=1))
    return {"clinic": clinic, "doctor": doctor, "emily": emily, "slot": slot}


async def test_appointments_show_who_booked_them(session: AsyncSession, clinic_data: dict) -> None:
    await scheduling.book_appointment(
        session,
        clinic_id=clinic_data["clinic"].id,
        patient_id=clinic_data["emily"].id,
        slot_id=clinic_data["slot"].id,
        idempotency_key="call-1:slot",
    )

    with TestClient(app) as client:
        rows = client.get("/api/v1/appointments").json()

    assert len(rows) == 1
    assert rows[0]["patient_name"] == "Emily Carter"
    assert rows[0]["doctor_name"] == "Dr. Priya Raman"
    assert rows[0]["booked_by_receptionist"] is True


async def test_staff_decide_a_request_once(session: AsyncSession, clinic_data: dict) -> None:
    request = await create_human_request(
        session,
        clinic_id=clinic_data["clinic"].id,
        kind=HumanRequestKind.PRESCRIPTION_REFILL,
        summary="Lisinopril 10 mg",
        patient_id=clinic_data["emily"].id,
    )

    with TestClient(app) as client:
        listed = client.get("/api/v1/requests").json()
        approved = client.post(
            f"/api/v1/requests/{request.id}/decision",
            json={"decision": "approved", "note": "Sent to pharmacy"},
        )
        again = client.post(
            f"/api/v1/requests/{request.id}/decision", json={"decision": "rejected"}
        )

    assert listed[0]["patient_name"] == "Emily Carter"
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    assert approved.json()["decision_note"] == "Sent to pharmacy"
    assert again.status_code == 409


async def test_urgent_requests_are_listed_first(session: AsyncSession, clinic_data: dict) -> None:
    clinic_id = clinic_data["clinic"].id
    await create_human_request(
        session, clinic_id=clinic_id, kind=HumanRequestKind.BILLING, summary="Bill question"
    )
    await create_human_request(
        session, clinic_id=clinic_id, kind=HumanRequestKind.URGENT_SYMPTOMS, summary="Chest pain"
    )
    await create_human_request(
        session, clinic_id=clinic_id, kind=HumanRequestKind.OTHER, summary="Later one"
    )

    with TestClient(app) as client:
        kinds = [r["kind"] for r in client.get("/api/v1/requests").json()]

    assert kinds[0] == "urgent_symptoms"


async def test_call_log_reports_latency_percentiles(
    session: AsyncSession, clinic_data: dict
) -> None:
    await calls.start_call(
        session,
        clinic_id=clinic_data["clinic"].id,
        call_id="room-1:abc",
        room_name="room-1",
        llm_model="openai/gpt-oss-120b",
    )
    await calls.end_call(
        session,
        call_id="room-1:abc",
        transcript=[{"role": "user", "text": "Hi", "at": "2026-12-11T10:00:00+00:00"}],
        actions=["verified patient"],
        turn_latencies=[{"total": t} for t in (1.0, 1.2, 1.4, 2.0)] + [{"total": None}],
        patient_id=clinic_data["emily"].id,
        emergency=False,
        usage={"llm_model": "openai/gpt-oss-120b", "llm_input_tokens": 10_000, "call_seconds": 60},
    )

    with TestClient(app) as client:
        summary = client.get("/api/v1/calls").json()[0]
        detail = client.get(f"/api/v1/calls/{summary['id']}").json()

    assert summary["status"] == "ended"
    assert summary["turns"] == 4  # the unmeasured turn isn't counted
    assert (summary["p50_ms"], summary["p95_ms"]) == (1400, 2000)
    assert summary["patient_name"] == "Emily Carter"
    assert detail["transcript"][0]["text"] == "Hi"
    assert summary["cost_usd"]["llm"] == 0.0033
    assert summary["cost_usd"]["voice_platform"] == 0.01


async def test_events_are_delivered_on_commit_and_never_on_rollback(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with events.listen(os.environ["DATABASE_URL"]) as topics:
        async with session_factory() as s:
            await events.notify(s, "appointments")
            await s.rollback()  # e.g. the booking hit the double-booking index
        async with session_factory() as s:
            await events.notify(s, "requests")
            await s.commit()

        first = await asyncio.wait_for(topics.get(), timeout=5)
        assert first == "requests"
        assert topics.empty()
