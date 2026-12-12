"""The voice receptionist: a LiveKit Agent whose tools are thin wrappers over ClinicToolbox.

Tool arguments are simple types (strings, ints) because every LLM provider handles them
reliably; dates arrive as YYYY-MM-DD and are parsed here, with a clear error the model can
recover from.
"""

import logging
from collections.abc import AsyncIterable
from datetime import date
from typing import Literal

from livekit.agents import Agent, ModelSettings, RunContext, ToolError, function_tool, llm

from app.agent.safety import EMERGENCY_MESSAGE, detect_emergency
from app.agent.toolbox import ClinicToolbox, ToolRefusal
from app.models import HumanRequestKind

logger = logging.getLogger("receptionist")


def _parse_date(value: str | None, field: str) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ToolError(f"{field} must be a date like 2026-12-14, got {value!r}.") from exc


def _new_user_text(chat_ctx: llm.ChatContext) -> str | None:
    """The caller's message, if the conversation ends with one (a fresh turn, not a
    follow-up step after a tool call)."""
    last = chat_ctx.items[-1] if chat_ctx.items else None
    if isinstance(last, llm.ChatMessage) and last.role == "user":
        return last.text_content or None
    return None


class Receptionist(Agent):
    def __init__(self, toolbox: ClinicToolbox, instructions: str) -> None:
        super().__init__(instructions=instructions)
        self.toolbox = toolbox
        self._reported_emergencies: set[str] = set()

    async def llm_node(  # type: ignore[override]
        self,
        chat_ctx: llm.ChatContext,
        tools: list[llm.Tool],
        model_settings: ModelSettings,
    ) -> AsyncIterable[llm.ChatChunk | str]:
        """Every reply passes through here (voice, text, preemptive generation), so the
        emergency check can't be skipped and doesn't depend on the model's judgment: if the
        caller's new message sounds like an emergency, the fixed 911 message is said and the
        staff are alerted, and the LLM isn't called at all."""
        if model_settings.tool_choice == "none":
            # The framework says "no more tools this turn" (the step limit was reached). Some
            # models call a tool anyway, the API rejects that, and the call fails. Offering no
            # tools at all makes a spoken answer the only possible output.
            tools = []
        text = _new_user_text(chat_ctx)
        kind = detect_emergency(text) if text else None
        if kind is None:
            async for chunk in Agent.default.llm_node(self, chat_ctx, tools, model_settings):
                yield chunk
            return
        # Preemptive generation can run this twice for one turn: alert the staff once.
        if text not in self._reported_emergencies:
            self._reported_emergencies.add(text)
            logger.warning("emergency detected: %s", kind)
            await self.toolbox.request_staff_follow_up(
                HumanRequestKind.URGENT_SYMPTOMS,
                f"Possible emergency ({kind}). Caller said: {text}",
            )
        yield EMERGENCY_MESSAGE

    async def _run(self, coro):  # type: ignore[no-untyped-def]
        try:
            return await coro
        except ToolRefusal as exc:
            raise ToolError(str(exc)) from exc

    @function_tool
    async def verify_patient(
        self, context: RunContext, last_name: str, date_of_birth: str, first_name: str = ""
    ) -> str:
        """Verify the caller's identity. Required before any appointment action.

        Args:
            last_name: The patient's last name, as the caller spelled or said it.
            date_of_birth: The patient's date of birth, formatted YYYY-MM-DD.
            first_name: Only if asked for it (when two patients match). Otherwise empty.
        """
        dob = _parse_date(date_of_birth, "date_of_birth")
        if dob is None:
            raise ToolError("Ask the caller for their date of birth before verifying.")
        return await self._run(self.toolbox.verify_patient(last_name, dob, first_name or None))

    @function_tool
    async def find_available_times(
        self,
        context: RunContext,
        from_date: str = "",
        to_date: str = "",
        doctor_name: str = "",
        time_of_day: Literal["morning", "afternoon", "any"] = "any",
    ) -> str:
        """Find open appointment times. Returns numbered options to offer the caller.

        Args:
            from_date: First day to search, YYYY-MM-DD. Empty means today.
            to_date: Last day to search, YYYY-MM-DD. Empty means a week after from_date.
            doctor_name: A doctor's name if the caller wants someone specific, else empty.
            time_of_day: "morning", "afternoon" or "any".
        """
        return await self._run(
            self.toolbox.find_available_times(
                _parse_date(from_date, "from_date"),
                _parse_date(to_date, "to_date"),
                doctor_name or None,
                time_of_day,
            )
        )

    @function_tool
    async def book_appointment(
        self, context: RunContext, option_number: int, reason: str = ""
    ) -> str:
        """Book one of the options from find_available_times. The first call returns the
        question to read back; call again with the same option after the caller says yes.

        Args:
            option_number: The option number from find_available_times.
            reason: The reason for the visit in a few words, if the caller gave one.
        """
        return await self._run(
            self.toolbox.book_appointment(
                option_number, reason or None, turn=context.speech_handle.id
            )
        )

    @function_tool
    async def list_my_appointments(self, context: RunContext) -> str:
        """List the verified patient's upcoming appointments, numbered."""
        return await self._run(self.toolbox.list_my_appointments())

    @function_tool
    async def cancel_appointment(self, context: RunContext, appointment_number: int) -> str:
        """Cancel one of the patient's appointments. The first call returns the question to
        read back; call again after the caller says yes.

        Args:
            appointment_number: The number from list_my_appointments.
        """
        return await self._run(
            self.toolbox.cancel_appointment(appointment_number, turn=context.speech_handle.id)
        )

    @function_tool
    async def reschedule_appointment(
        self, context: RunContext, appointment_number: int, option_number: int
    ) -> str:
        """Move an appointment to a new time. The first call returns the question to read
        back; call again with the same choice after the caller says yes.

        Args:
            appointment_number: The number from list_my_appointments.
            option_number: The new time's option number from find_available_times.
        """
        return await self._run(
            self.toolbox.reschedule_appointment(
                appointment_number, option_number, turn=context.speech_handle.id
            )
        )

    @function_tool
    async def search_clinic_info(self, context: RunContext, question: str) -> str:
        """Look up clinic information: hours, location, parking, insurance, prices,
        policies, services. Use it for every factual question about the clinic.

        Args:
            question: The caller's question in your own words.
        """
        return await self._run(self.toolbox.search_clinic_info(question))

    @function_tool
    async def request_staff_follow_up(
        self,
        context: RunContext,
        kind: Literal["prescription_refill", "billing", "other"],
        summary: str,
    ) -> str:
        """Pass a request to the clinic staff, who will follow up. Use for prescription
        refills, billing questions, and anything you can't handle yourself.

        Args:
            kind: "prescription_refill", "billing" or "other".
            summary: One or two sentences with the details (medication, bill, callback need).
        """
        return await self._run(
            self.toolbox.request_staff_follow_up(HumanRequestKind(kind), summary)
        )
