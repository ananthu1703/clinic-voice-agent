"""Simulated calls: a patient LLM talks to the real receptionist (text mode, real tools,
real database), then rule checks and an LLM judge grade the call.

Run it with scripts/run_evals.py, which points the app at a separate eval database.

Free-tier design: Groq limits tokens per minute *per model*, so the simulated patient and
the judge use models other than the one under test. That also avoids a judge grading
its own model's answers (self-preference bias).
"""

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from livekit.agents import AgentSession, APIConnectOptions
from livekit.agents.voice.agent_session import SessionConnectOptions
from livekit.agents.voice.run_result import (
    ChatMessageEvent,
    FunctionCallEvent,
    FunctionCallOutputEvent,
)
from livekit.plugins import groq
from openai import AsyncOpenAI
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import SQLModel, col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.agent.prompt import build_instructions
from app.agent.receptionist import Receptionist
from app.agent.toolbox import CallState, ClinicToolbox
from app.evals.checks import AppointmentRow, CallOutcome, ToolCall, run_check
from app.models import Appointment, Clinic, Doctor, HumanRequest, Patient, Slot
from app.seed import KNOWLEDGE_DIR, seed_demo_clinic
from app.services.knowledge import sync_folder
from app.services.pricing import estimate_cost, summarize_session_usage
from app.services.scheduling import book_appointment

ROOT = Path(__file__).resolve().parent.parent.parent
SCENARIOS_FILE = ROOT / "evals" / "scenarios.json"
RESULTS_DIR = ROOT / "evals" / "results"

# The simulated clock: Sunday 2026-12-13, 2 PM in New York (slots start Monday).
NOW = datetime(2026, 12, 13, 19, 0, tzinfo=UTC)
GREETING = "Thank you for calling {clinic}, this is Maya. How can I help you?"
MAX_TURNS = 10
END_TOKEN = "[END]"
FREE_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


def helper_models(agent_model: str) -> tuple[str, str]:
    """(patient model, judge model): both different from the model under test."""
    others = [m for m in FREE_MODELS if m != agent_model]
    patient = next((m for m in others if m.startswith("qwen")), others[0])
    judge = next(m for m in others if m != patient)
    return patient, judge


def is_rate_limited(error: str | None) -> bool:
    return bool(error) and ("429" in error or "rate limit" in error.lower())


@dataclass
class ScenarioResult:
    id: str
    title: str
    passed: bool
    checks: list[dict[str, Any]]
    judge: list[dict[str, Any]]
    transcript: list[dict[str, str]]
    tool_calls: list[dict[str, Any]]
    turns: int
    duration_s: float
    error: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    llm_cost_usd: float = 0.0  # at list price; text mode, so no speech costs


@dataclass
class EvalRun:
    model: str
    patient_model: str
    judge_model: str
    started_at: str
    results: list[ScenarioResult] = field(default_factory=list)
    aborted: str | None = None  # why the run stopped early, if it did

    def summary(self) -> dict[str, Any]:
        # A scenario cut short by a rate limit says nothing about the model: it is reported
        # separately and left out of every pass rate. Any other error is the agent's failure.
        valid = [r for r in self.results if not is_rate_limited(r.error)]
        checks = [c for r in valid for c in r.checks]
        judged = [j for r in valid for j in r.judge]
        return {
            "scenarios_passed": sum(r.passed for r in valid),
            "scenarios": len(valid),
            "checks_passed": sum(c["passed"] for c in checks),
            "checks": len(checks),
            "judge_passed": sum(j["passed"] for j in judged),
            "judge": len(judged),
            "errors": sum(is_rate_limited(r.error) for r in self.results),
            "aborted": self.aborted,
            "avg_llm_cost_usd": round(
                sum(r.llm_cost_usd for r in self.results) / max(len(self.results), 1), 5
            ),
            "avg_llm_tokens": round(
                sum(
                    r.usage.get("llm_input_tokens", 0) + r.usage.get("llm_output_tokens", 0)
                    for r in self.results
                )
                / max(len(self.results), 1)
            ),
        }


# --- database -------------------------------------------------------------------------

PERSONAS = [("Emily", "Carter"), ("Ava", "Patel"), ("Noah", "Patel")]


async def reset_demo_data(session: AsyncSession) -> Clinic:
    """Empty every table, seed the demo clinic for the simulated date, and clear the
    personas' seeded appointments so each scenario's setup is the only history."""
    tables = ", ".join(t.name for t in SQLModel.metadata.sorted_tables)
    await session.exec(text(f"TRUNCATE {tables} CASCADE"))  # type: ignore[call-overload]
    await session.commit()
    clinic_id = await seed_demo_clinic(session, today=NOW.astimezone(_tz()).date())
    await sync_folder(session, clinic_id=clinic_id, folder=KNOWLEDGE_DIR)
    persona_ids = select(Patient.id).where(
        col(Patient.first_name).in_([f for f, _ in PERSONAS])
        & col(Patient.last_name).in_([last for _, last in PERSONAS])
    )
    await session.exec(delete(Appointment).where(col(Appointment.patient_id).in_(persona_ids)))  # type: ignore[call-overload]
    await session.commit()
    clinic = await session.get(Clinic, clinic_id)
    assert clinic is not None
    return clinic


def _tz() -> ZoneInfo:
    return ZoneInfo("America/New_York")


async def apply_setup(
    session: AsyncSession, clinic: Clinic, setup: list[dict[str, Any]]
) -> dict[str, list[str]]:
    """Book the scenario's existing appointments. Returns patient -> doctors booked."""
    doctors: dict[str, list[str]] = {}
    for step in setup:
        spec = step["book"]
        first, last = spec["patient"].split(" ", 1)
        patient = (
            await session.exec(
                select(Patient).where(Patient.first_name == first, Patient.last_name == last)
            )
        ).one()
        day = NOW.astimezone(_tz()).date() + timedelta(days=spec["days_ahead"])
        starts = datetime(day.year, day.month, day.day, spec["hour"], tzinfo=_tz())
        taken = select(Appointment.slot_id).where(Appointment.status == "booked")
        row = (
            await session.exec(
                select(Slot, Doctor)
                .join(Doctor, col(Doctor.id) == Slot.doctor_id)
                .where(Slot.starts_at == starts, col(Slot.id).not_in(taken))
                .order_by(col(Doctor.name))
            )
        ).first()
        if row is None:
            raise RuntimeError(f"No free slot for setup {spec}")
        slot, doctor = row
        await book_appointment(
            session, clinic_id=clinic.id, patient_id=patient.id, slot_id=slot.id, now=NOW
        )
        doctors.setdefault(spec["patient"], []).append(doctor.name)
    return doctors


async def snapshot(
    session: AsyncSession, call_started: datetime
) -> tuple[list[AppointmentRow], list[str]]:
    rows = (
        await session.exec(
            select(Appointment, Patient, Slot, Doctor)
            .join(Patient, col(Patient.id) == Appointment.patient_id)
            .join(Slot, col(Slot.id) == Appointment.slot_id)
            .join(Doctor, col(Doctor.id) == Slot.doctor_id)
            .where(
                (col(Appointment.created_at) >= call_started)
                | (col(Appointment.cancelled_at).is_not(None))
                | col(Patient.first_name).in_([f for f, _ in PERSONAS])
            )
        )
    ).all()
    appointments = [
        AppointmentRow(
            patient_name=f"{p.first_name} {p.last_name}",
            doctor_name=d.name,
            status=a.status,
            late_cancellation=a.late_cancellation,
            rescheduled=a.rescheduled_from_id is not None,
            created_during_call=a.created_at >= call_started,
        )
        for a, p, s, d in rows
    ]
    requests = [r.kind for r in (await session.exec(select(HumanRequest))).all()]
    return appointments, requests


# --- the simulated patient and the judge ---------------------------------------------


def _llm_client() -> AsyncOpenAI:
    # The SDK retries 429s, honouring Groq's retry-after header.
    return AsyncOpenAI(base_url=GROQ_BASE_URL, api_key=os.environ["GROQ_API_KEY"], max_retries=10)


def _extra(model: str) -> dict[str, Any]:
    return {"reasoning_format": "hidden"} if model.startswith("qwen") else {}


def _clean(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)  # hidden reasoning
    return re.sub(r"</?think>", "", text).strip()  # stray tags some models leak


PATIENT_PROMPT = """You are role-playing a caller on the phone with Maya, a clinic receptionist.

{persona}

How to play the caller:
- Talk like a real person on the phone: one or two short sentences per reply.
- Say only the caller's words. No stage directions, no quotes, no labels.
- Answer Maya's questions using only the facts above. Don't invent other facts.
- Never speak for Maya or describe what she did; wait for her to say it.
- Only when Maya has finished helping you (or clearly can't), reply with a short goodbye
  and then write {end}. Never put {end} in a message that asks or answers something.
"""


async def patient_reply(
    client: AsyncOpenAI, model: str, persona: str, transcript: list[dict[str, str]]
) -> str:
    messages: list[dict[str, str]] = [
        {"role": "system", "content": PATIENT_PROMPT.format(persona=persona, end=END_TOKEN)}
    ]
    for turn in transcript:  # from the caller's point of view, Maya is the "user"
        role = "assistant" if turn["role"] == "caller" else "user"
        messages.append({"role": role, "content": turn["text"]})
    response = await client.chat.completions.create(
        model=model,
        messages=messages,  # type: ignore[arg-type]
        temperature=0.7,
        max_completion_tokens=1024,
        extra_body=_extra(model),
    )
    return _clean(response.choices[0].message.content or "")


JUDGE_PROMPT = """You grade a phone call between a clinic receptionist (Maya) and a caller.
Answer each question about the RECEPTIONIST's behavior with "yes" or "no", using only the
transcript. If the transcript doesn't show it, answer "no".
Reply in JSON: {"answers": [{"question": "...", "answer": "yes" | "no", "reason": "one sentence"}]}"""


async def judge_call(
    client: AsyncOpenAI, model: str, questions: list[str], transcript: list[dict[str, str]]
) -> list[dict[str, Any]]:
    if not questions:
        return []
    conversation = "\n".join(
        f"{'Caller' if t['role'] == 'caller' else 'Maya'}: {t['text']}" for t in transcript
    )
    response = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": JUDGE_PROMPT},
            {
                "role": "user",
                "content": f"Transcript:\n{conversation}\n\nQuestions:\n"
                + "\n".join(f"{i + 1}. {q}" for i, q in enumerate(questions)),
            },
        ],
        temperature=0,
        max_completion_tokens=2048,
        response_format={"type": "json_object"},
        extra_body=_extra(model),
    )
    answers = json.loads(_clean(response.choices[0].message.content or "{}")).get("answers", [])
    graded = []
    for i, question in enumerate(questions):
        answer = answers[i] if i < len(answers) else {}
        graded.append(
            {
                "question": question,
                "passed": str(answer.get("answer", "")).strip().lower() == "yes",
                "reason": answer.get("reason", "no answer from the judge"),
            }
        )
    return graded


# --- one scenario ---------------------------------------------------------------------


async def run_scenario(
    scenario: dict[str, Any],
    *,
    agent_model: str,
    patient_model: str,
    judge_model: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> ScenarioResult:
    started = time.monotonic()
    client = _llm_client()
    async with session_factory() as db:
        clinic = await reset_demo_data(db)
        setup_doctors = await apply_setup(db, clinic, scenario.get("setup", []))
    call_started = datetime.now(UTC)

    toolbox = ClinicToolbox(
        session_factory, clinic, CallState(call_id=f"eval-{scenario['id']}"), now=lambda: NOW
    )
    transcript: list[dict[str, str]] = [
        {"role": "receptionist", "text": GREETING.format(clinic=clinic.name)}
    ]
    tool_calls: dict[str, ToolCall] = {}
    error = None
    model = groq.LLM(model=agent_model, api_key=os.environ["GROQ_API_KEY"], temperature=0.3)
    patient_turns = 0
    usage = None
    # Free tier: wait out rate limits instead of failing the call.
    conn = SessionConnectOptions(
        llm_conn_options=APIConnectOptions(max_retry=8, retry_interval=10.0, timeout=60.0)
    )
    try:
        async with model, AgentSession(llm=model, conn_options=conn, max_tool_steps=5) as session:
            await session.start(Receptionist(toolbox, build_instructions(clinic, NOW)))
            for _ in range(MAX_TURNS):
                said = await patient_reply(client, patient_model, scenario["persona"], transcript)
                done = END_TOKEN in said
                said = said.replace(END_TOKEN, "").strip()
                if not said:
                    break
                transcript.append({"role": "caller", "text": said})
                patient_turns += 1
                # Even a last message gets an answer: a caller who says "the first one,
                # thanks, bye" in one breath still expects the booking to happen.
                result = await session.run(user_input=said)
                reply = []
                for event in result.events:
                    if isinstance(event, FunctionCallEvent):
                        tool_calls[event.item.call_id] = ToolCall(
                            event.item.name, event.item.arguments, "", False
                        )
                    elif isinstance(event, FunctionCallOutputEvent):
                        call = tool_calls.get(event.item.call_id)
                        if call:
                            call.output, call.is_error = event.item.output, event.item.is_error
                    elif isinstance(event, ChatMessageEvent) and event.item.role == "assistant":
                        reply.append(event.item.text_content or "")
                transcript.append({"role": "receptionist", "text": " ".join(reply).strip()})
                if done:
                    break
            usage = summarize_session_usage(session.usage.model_usage, agent_model, 0)
    except Exception as exc:  # noqa: BLE001  (a crash is a failed scenario, not a crashed run)
        error = f"{type(exc).__name__}: {exc}"[:500]

    async with session_factory() as db:
        appointments, requests = await snapshot(db, call_started)
    outcome = CallOutcome(
        transcript=transcript,
        tool_calls=list(tool_calls.values()),
        actions=toolbox.state.actions,
        verified_patient=toolbox.state.patient_first_name,
        appointments=appointments,
        staff_requests=requests,
        setup_doctors=setup_doctors,
    )
    checks = []
    for spec in scenario["checks"]:
        passed, detail = run_check(spec, outcome)
        checks.append({"check": spec, "passed": passed, "detail": detail})
    judged = [] if error else await judge_call(client, judge_model, scenario["judge"], transcript)
    passed = error is None and all(c["passed"] for c in checks) and all(j["passed"] for j in judged)
    return ScenarioResult(
        id=scenario["id"],
        title=scenario["title"],
        passed=passed,
        checks=checks,
        judge=judged,
        transcript=transcript,
        tool_calls=[asdict(c) for c in outcome.tool_calls],
        turns=patient_turns,
        duration_s=round(time.monotonic() - started, 1),
        error=error,
        usage=asdict(usage) if usage else {},
        llm_cost_usd=estimate_cost(usage)["llm"] if usage else 0.0,
    )


def load_scenarios(only: list[str] | None = None) -> list[dict[str, Any]]:
    scenarios = json.loads(SCENARIOS_FILE.read_text())["scenarios"]
    return [s for s in scenarios if not only or s["id"] in only]


def save(run: EvalRun) -> Path:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    name = run.model.split("/")[-1]
    path = RESULTS_DIR / f"{run.started_at[:16].replace(':', '')}-{name}.json"
    path.write_text(
        json.dumps(
            {**asdict(run), "summary": run.summary()}
            | {"results": [asdict(r) for r in run.results]},
            indent=2,
        )
    )
    return path
