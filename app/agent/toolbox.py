"""What the receptionist can do, as plain async methods (no voice framework here).

The LiveKit agent (app/agent/receptionist.py) exposes these to the LLM as tools; tests call
them directly. Rules live here, in code, not only in the prompt:

- Personal data (appointments, refills, bills) needs a verified caller first: `verify_patient` must have
  succeeded in this call. A prompt-injected or confused model can't skip it.
- The model never sees database ids. Offered times and the caller's appointments become
  numbered options held in the call state ("option 2"), because models mistype UUIDs.
- Bookings carry an idempotency key built from the call and the slot, so a retried tool
  call returns the same appointment instead of booking twice.
- Booking, cancelling and moving take two steps. The first call only proposes the action
  and returns the words to read back; the action happens on a second call made in a LATER
  turn, after the caller has answered. The model can't confirm on the caller's behalf.

Every method returns a short, speakable string for the model to relay.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models import Appointment, Clinic, Doctor, HumanRequestKind, Patient, Slot
from app.models.common import utcnow
from app.services import scheduling
from app.services.errors import AmbiguousPatientError, ServiceError
from app.services.human_requests import create_human_request
from app.services.knowledge import search_knowledge
from app.services.patients import identify_patient

TimeOfDay = Literal["morning", "afternoon", "any"]
MAX_OPTIONS = 5
MAX_SEARCH_DAYS = 14
MAX_VERIFY_ATTEMPTS = 3
PERSONAL_REQUESTS = {HumanRequestKind.PRESCRIPTION_REFILL, HumanRequestKind.BILLING}


class ToolRefusal(Exception):
    """The tool can't do this now; the message tells the model what to do instead."""


@dataclass
class CallState:
    """Everything one call remembers between tool calls."""

    call_id: str
    patient_id: UUID | None = None
    patient_first_name: str | None = None
    failed_verifications: int = 0
    # Numbered choices the caller can refer to: "option 2", "my second appointment".
    offered_slots: dict[int, UUID] = field(default_factory=dict)
    listed_appointments: dict[int, UUID] = field(default_factory=dict)
    # Actions proposed to the caller and waiting for their yes: action key -> turn proposed in.
    proposals: dict[str, str] = field(default_factory=dict)
    actions: list[str] = field(default_factory=list)  # for the call log and the dashboard


def spoken_time(moment: datetime, tz: ZoneInfo) -> str:
    """'Tuesday, December 15 at 9:30 AM', the way a receptionist says it."""
    local = moment.astimezone(tz)
    clock = local.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
    return f"{local.strftime('%A, %B')} {local.day} at {clock}"


def spell_code(code: str) -> str:
    """'K7P2QM' -> 'K, 7, P, 2, Q, M' so speech synthesis reads it one character at a time."""
    return ", ".join(code)


class ClinicToolbox:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        clinic: Clinic,
        state: CallState,
        *,
        now: Callable[[], datetime] = utcnow,
    ) -> None:
        self._sessions = session_factory
        self.clinic = clinic
        self.state = state
        self._now = now
        self.tz = ZoneInfo(clinic.timezone)

    # --- identity -------------------------------------------------------------------

    async def verify_patient(
        self, last_name: str, date_of_birth: date, first_name: str | None = None
    ) -> str:
        if self.state.failed_verifications >= MAX_VERIFY_ATTEMPTS:
            raise ToolRefusal(
                "Too many failed attempts in this call. Don't try again: offer to have the "
                "front desk call the patient back."
            )
        async with self._sessions() as session:
            try:
                patient = await identify_patient(
                    session,
                    clinic_id=self.clinic.id,
                    last_name=last_name,
                    date_of_birth=date_of_birth,
                    first_name=first_name,
                )
            except AmbiguousPatientError:
                return "Two patients match. Ask for the patient's first name, then verify again."
        if patient is None:
            self.state.failed_verifications += 1
            return (
                "No patient matches that name and date of birth. Ask the caller to repeat or "
                "spell the last name and confirm the date of birth. Don't reveal anything else."
            )
        self._set_patient(patient)
        return (
            f"Verified: {patient.first_name} {patient.last_name}. Now do what the caller asked, "
            "using the tools. Nothing is done until its tool call succeeds."
        )

    def _set_patient(self, patient: Patient) -> None:
        self.state.patient_id = patient.id
        self.state.patient_first_name = patient.first_name
        self.state.listed_appointments.clear()
        self.state.actions.append("verified patient")

    def _require_patient(self) -> UUID:
        if self.state.patient_id is None:
            raise ToolRefusal(
                "The caller isn't verified yet. Ask for their last name and date of birth "
                "and call verify_patient first."
            )
        return self.state.patient_id

    # --- availability ---------------------------------------------------------------

    async def find_available_times(
        self,
        from_date: date | None = None,
        to_date: date | None = None,
        doctor_name: str | None = None,
        time_of_day: TimeOfDay = "any",
    ) -> str:
        today = self._now().astimezone(self.tz).date()
        start_day = max(from_date or today, today)
        end_day = min(to_date or start_day + timedelta(days=6), today + timedelta(MAX_SEARCH_DAYS))
        if end_day < start_day:
            return (
                "That range is in the past or too far ahead. Ask for a date in the next two weeks."
            )

        async with self._sessions() as session:
            doctor_id = await self._match_doctor(session, doctor_name) if doctor_name else None
            if doctor_name and doctor_id is None:
                names = await self._doctor_names(session)
                return f"No doctor called {doctor_name}. The doctors are: {', '.join(names)}."
            slots = await scheduling.find_open_slots(
                session,
                clinic_id=self.clinic.id,
                start=datetime.combine(start_day, time.min, tzinfo=self.tz),
                end=datetime.combine(end_day + timedelta(days=1), time.min, tzinfo=self.tz),
                doctor_id=doctor_id,
                limit=200,
                now=self._now(),
            )
        slots = [s for s in slots if _matches_time_of_day(s.starts_at, self.tz, time_of_day)]
        slots = _spread_out(slots, MAX_OPTIONS, self.tz)
        if not slots:
            return "No open times in that range. Offer a different day, time or doctor."

        self.state.offered_slots = {i: s.slot_id for i, s in enumerate(slots, start=1)}
        lines = [
            f"Option {i}: {spoken_time(s.starts_at, self.tz)} with {s.doctor_name}"
            for i, s in enumerate(slots, start=1)
        ]
        return "Open times (offer two or three, not all):\n" + "\n".join(lines)

    async def _match_doctor(self, session: AsyncSession, name: str) -> UUID | None:
        wanted = name.lower().replace("dr.", "").replace("doctor", "").strip()
        doctors = (
            await session.exec(select(Doctor).where(Doctor.clinic_id == self.clinic.id))
        ).all()
        for doctor in doctors:
            if wanted and wanted in doctor.name.lower():
                return doctor.id
        return None

    async def _doctor_names(self, session: AsyncSession) -> list[str]:
        rows = await session.exec(select(Doctor.name).where(Doctor.clinic_id == self.clinic.id))
        return list(rows.all())

    def _offered_slot(self, option_number: int) -> UUID:
        slot_id = self.state.offered_slots.get(option_number)
        if slot_id is None:
            raise ToolRefusal(
                f"There is no option {option_number}. Call find_available_times and offer "
                "times before booking."
            )
        return slot_id

    # --- appointments ---------------------------------------------------------------

    async def book_appointment(
        self, option_number: int, reason: str | None = None, *, turn: str
    ) -> str:
        patient_id = self._require_patient()
        slot_id = self._offered_slot(option_number)
        async with self._sessions() as session:
            when = await self._appointment_time(session, slot_id)
            if ask := self._needs_yes(f"book:{slot_id}", turn, f"Shall I book {when}?"):
                return ask
            try:
                appointment = await scheduling.book_appointment(
                    session,
                    clinic_id=self.clinic.id,
                    patient_id=patient_id,
                    slot_id=slot_id,
                    reason=reason,
                    # Same call + same slot = same booking, however often the tool runs.
                    idempotency_key=f"{self.state.call_id}:{slot_id}",
                    now=self._now(),
                )
            except ServiceError as exc:
                self.state.offered_slots.pop(option_number, None)
                return f"Couldn't book: {exc.message} Offer another time."
            when = await self._appointment_time(session, appointment.slot_id)
        self.state.actions.append(f"booked {appointment.confirmation_code}")
        return (
            f"Booked for {when}. Confirmation code {spell_code(appointment.confirmation_code)}. "
            "Read the code back slowly."
        )

    async def list_my_appointments(self) -> str:
        patient_id = self._require_patient()
        async with self._sessions() as session:
            upcoming = await scheduling.list_upcoming_appointments(
                session, clinic_id=self.clinic.id, patient_id=patient_id, now=self._now()
            )
        self.state.listed_appointments = {
            i: a.appointment_id for i, a in enumerate(upcoming, start=1)
        }
        if not upcoming:
            return "The patient has no upcoming appointments."
        return "Upcoming appointments:\n" + "\n".join(
            f"Appointment {i}: {spoken_time(a.starts_at, self.tz)} with {a.doctor_name}"
            + (f" ({a.reason})" if a.reason else "")
            for i, a in enumerate(upcoming, start=1)
        )

    def _listed_appointment(self, appointment_number: int) -> UUID:
        appointment_id = self.state.listed_appointments.get(appointment_number)
        if appointment_id is None:
            raise ToolRefusal(
                f"There is no appointment {appointment_number}. Call list_my_appointments first."
            )
        return appointment_id

    async def cancel_appointment(self, appointment_number: int, *, turn: str) -> str:
        patient_id = self._require_patient()
        appointment_id = self._listed_appointment(appointment_number)
        async with self._sessions() as session:
            current = await session.get(Appointment, appointment_id)
            assert current is not None
            when = await self._appointment_time(session, current.slot_id)
            question = f"Shall I cancel your appointment on {when}?"
            if ask := self._needs_yes(f"cancel:{appointment_id}", turn, question):
                return ask
            try:
                appointment = await scheduling.cancel_appointment(
                    session,
                    clinic_id=self.clinic.id,
                    patient_id=patient_id,
                    appointment_id=appointment_id,
                    now=self._now(),
                )
            except ServiceError as exc:
                return f"Couldn't cancel: {exc.message}"
        self.state.listed_appointments.pop(appointment_number, None)
        self.state.actions.append(
            "cancelled appointment" + (" (late)" if appointment.late_cancellation else "")
        )
        if appointment.late_cancellation:
            return (
                "Cancelled. It was less than 24 hours ahead, so it counts as a late cancellation "
                "and a $25 fee may apply (waived for illness or emergencies). Tell the caller."
            )
        return "Cancelled. No fee applies."

    async def reschedule_appointment(
        self, appointment_number: int, option_number: int, *, turn: str
    ) -> str:
        patient_id = self._require_patient()
        appointment_id = self._listed_appointment(appointment_number)
        slot_id = self._offered_slot(option_number)
        async with self._sessions() as session:
            current = await session.get(Appointment, appointment_id)
            assert current is not None
            old = await self._appointment_time(session, current.slot_id)
            new_time = await self._appointment_time(session, slot_id)
            question = f"Shall I move your appointment from {old} to {new_time}?"
            if ask := self._needs_yes(f"move:{appointment_id}:{slot_id}", turn, question):
                return ask
            try:
                new = await scheduling.reschedule_appointment(
                    session,
                    clinic_id=self.clinic.id,
                    patient_id=patient_id,
                    appointment_id=appointment_id,
                    new_slot_id=slot_id,
                    now=self._now(),
                )
            except ServiceError as exc:
                return f"Couldn't move it: {exc.message} The original appointment is unchanged."
            when = await self._appointment_time(session, new.slot_id)
        self.state.listed_appointments.clear()  # numbers are stale now
        self.state.actions.append(f"rescheduled to {new.confirmation_code}")
        return (
            f"Moved to {when}. New confirmation code {spell_code(new.confirmation_code)}. "
            "The old time is released."
        )

    def _needs_yes(self, key: str, turn: str, question: str) -> str | None:
        """None when the caller already said yes (this action was proposed in an earlier
        turn); otherwise records the proposal and returns what to ask."""
        proposed_in = self.state.proposals.get(key)
        if proposed_in is not None and proposed_in != turn:
            del self.state.proposals[key]
            return None
        self.state.proposals.setdefault(key, turn)
        return (
            f'Not done yet. Ask the caller exactly: "{question}" Call this tool again with '
            "the same choice only after they say yes."
        )

    async def _appointment_time(self, session: AsyncSession, slot_id: UUID) -> str:
        slot = await session.get(Slot, slot_id)
        assert slot is not None
        doctor = await session.get(Doctor, slot.doctor_id)
        assert doctor is not None
        return f"{spoken_time(slot.starts_at, self.tz)} with {doctor.name}"

    # --- information and hand-offs --------------------------------------------------

    async def search_clinic_info(self, question: str) -> str:
        async with self._sessions() as session:
            hits = await search_knowledge(session, clinic_id=self.clinic.id, query=question)
        if not hits:
            return (
                "Nothing in the clinic's information answers this. Say you don't know; "
                "don't guess. Offer to take a message for the staff."
            )
        return "Answer only from these passages:\n" + "\n\n".join(
            f"[{h.document_title} - {h.heading}]\n{h.content}" for h in hits
        )

    async def request_staff_follow_up(self, kind: HumanRequestKind, summary: str) -> str:
        if kind in PERSONAL_REQUESTS:
            # A refill or a bill belongs to one patient: only after they are verified.
            self._require_patient()
        async with self._sessions() as session:
            await create_human_request(
                session,
                clinic_id=self.clinic.id,
                kind=kind,
                summary=summary,
                patient_id=self.state.patient_id,
            )
        self.state.actions.append(f"staff request: {kind.value}")
        follow_up = {
            HumanRequestKind.PRESCRIPTION_REFILL: "A doctor reviews refills within two business days.",
            HumanRequestKind.BILLING: "The billing team calls back within two business days.",
        }.get(kind, "A staff member will follow up.")
        return f"Request sent to the clinic staff. {follow_up}"


def _matches_time_of_day(moment: datetime, tz: ZoneInfo, time_of_day: TimeOfDay) -> bool:
    hour = moment.astimezone(tz).hour
    return {"morning": hour < 12, "afternoon": hour >= 12, "any": True}[time_of_day]


def _spread_out(
    slots: list[scheduling.OpenSlot], count: int, tz: ZoneInfo
) -> list[scheduling.OpenSlot]:
    """A few options across different days beat five back-to-back times on one morning."""
    by_day: dict[date, list[scheduling.OpenSlot]] = {}
    for slot in slots:
        by_day.setdefault(slot.starts_at.astimezone(tz).date(), []).append(slot)
    picked: list[scheduling.OpenSlot] = []
    while len(picked) < count and any(by_day.values()):
        for day_slots in by_day.values():
            if day_slots and len(picked) < count:
                picked.append(day_slots.pop(0))
    return sorted(picked, key=lambda s: s.starts_at)
