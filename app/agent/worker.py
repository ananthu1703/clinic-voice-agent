"""The voice worker: joins a LiveKit room and runs the receptionist for one call.

    uv run python -m app.agent.worker download-files   # once: VAD + turn detector models
    uv run python -m app.agent.worker console           # talk to it in this terminal
    uv run python -m app.agent.worker dev               # serve browser calls (frontend)

Pipeline: Silero VAD (is someone speaking?) -> Deepgram Nova-3 (speech to text) ->
LiveKit's turn detector (have they *finished* their thought, not just paused?) ->
the LLM with clinic tools -> Cartesia Sonic-3 (text to speech). Interruptions are on: if
the caller talks over Maya, her speech and the pending generation are cancelled.
"""

import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from dotenv import load_dotenv
from livekit.agents import (
    AgentServer,
    AgentSession,
    ConversationItemAddedEvent,
    JobContext,
    JobProcess,
    cli,
    llm,
)
from livekit.plugins import cartesia, deepgram, groq, silero
from livekit.plugins.turn_detector.english import EnglishModel
from sqlmodel import select

from app.agent.prompt import GREETING, build_instructions
from app.agent.receptionist import Receptionist
from app.agent.toolbox import CallState, ClinicToolbox
from app.config import Settings, get_settings
from app.db import create_engine, create_session_factory
from app.models import Clinic
from app.models.common import utcnow
from app.services import calls, embeddings
from app.services.pricing import summarize_session_usage

load_dotenv()  # LiveKit plugins read their API keys from the environment
logger = logging.getLogger("receptionist")


@dataclass
class TurnLatency:
    """Where the time went in one exchange, in seconds (None if not measured)."""

    end_of_turn: float | None = None  # caller stopped talking -> turn judged complete
    transcription: float | None = None  # speech end -> final transcript
    llm_first_token: float | None = None
    tts_first_audio: float | None = None
    total: float | None = None  # caller stopped talking -> Maya starts speaking


@dataclass
class CallMetrics:
    turns: list[TurnLatency] = field(default_factory=list)
    transcript: list[dict[str, Any]] = field(default_factory=list)
    _pending: TurnLatency = field(default_factory=TurnLatency)

    def on_item(self, item: llm.ChatMessage) -> None:
        if item.role in ("user", "assistant") and item.text_content:
            self.transcript.append(
                {
                    "role": item.role,
                    "text": item.text_content,
                    "at": datetime.fromtimestamp(item.created_at, UTC).isoformat(),
                    "interrupted": item.interrupted,
                }
            )
        m = item.metrics
        if item.role == "user":
            self._pending = TurnLatency(
                end_of_turn=m.get("end_of_turn_delay"),
                transcription=m.get("transcription_delay"),
            )
        elif item.role == "assistant":
            turn = self._pending
            turn.llm_first_token = m.get("llm_node_ttft")
            turn.tts_first_audio = m.get("tts_node_ttfb")
            turn.total = m.get("e2e_latency")
            self.turns.append(turn)
            self._pending = TurnLatency()
            logger.info(
                "turn latency: total=%s eot=%s stt=%s llm_ttft=%s tts_ttfb=%s",
                *(
                    _ms(v)
                    for v in (
                        turn.total,
                        turn.end_of_turn,
                        turn.transcription,
                        turn.llm_first_token,
                        turn.tts_first_audio,
                    )
                ),
            )


def _ms(seconds: float | None) -> str:
    return "-" if seconds is None else f"{seconds * 1000:.0f}ms"


def build_llm(settings: Settings) -> llm.LLM:
    if settings.llm_provider == "claude":
        from livekit.plugins import anthropic  # optional extra: livekit-agents[anthropic]

        return anthropic.LLM(model=settings.claude_model)
    return groq.LLM(model=settings.groq_model, temperature=0.3)


def prewarm(proc: JobProcess) -> None:
    """Runs once per worker process, before any call: load models so the first caller
    doesn't wait for them."""
    proc.userdata["vad"] = silero.VAD.load()
    embeddings.load_models()


server = AgentServer(setup_fnc=prewarm)


@server.rtc_session(agent_name="receptionist")
async def entrypoint(ctx: JobContext) -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    session_factory = create_session_factory(engine)

    async with session_factory() as db:
        clinic = (await db.exec(select(Clinic).order_by(Clinic.created_at))).first()
    if clinic is None:
        raise RuntimeError("No clinic in the database. Run: uv run python -m app.seed")

    state = CallState(call_id=f"{ctx.room.name}:{uuid4().hex[:8]}")
    call_started = datetime.now(UTC)
    llm_model = settings.claude_model if settings.llm_provider == "claude" else settings.groq_model
    async with session_factory() as db:
        await calls.start_call(
            db,
            clinic_id=clinic.id,
            call_id=state.call_id,
            room_name=ctx.room.name,
            llm_model=llm_model,
        )
    toolbox = ClinicToolbox(session_factory, clinic, state)
    metrics = CallMetrics()

    session = AgentSession(
        vad=ctx.proc.userdata["vad"],
        stt=deepgram.STT(model="nova-3", language="en-US"),
        llm=build_llm(settings),
        tts=cartesia.TTS(model="sonic-3"),
        turn_handling={
            "turn_detection": EnglishModel(),
            "interruption": {"enabled": True},
        },
        max_tool_steps=5,
    )

    @session.on("conversation_item_added")
    def _on_item(event: ConversationItemAddedEvent) -> None:
        if isinstance(event.item, llm.ChatMessage):
            metrics.on_item(event.item)

    async def _save_call() -> None:
        """Runs when the call ends (caller hung up or the job stopped)."""
        totals = sorted(t.total for t in metrics.turns if t.total is not None)
        if totals:
            p50 = totals[len(totals) // 2]
            p95 = totals[min(len(totals) - 1, int(len(totals) * 0.95))]
            logger.info(
                "call %s: %d turns, p50=%s p95=%s, actions=%s",
                state.call_id,
                len(totals),
                _ms(p50),
                _ms(p95),
                state.actions,
            )
        async with session_factory() as db:
            await calls.end_call(
                db,
                call_id=state.call_id,
                transcript=metrics.transcript,
                actions=state.actions,
                turn_latencies=[asdict(t) for t in metrics.turns],
                patient_id=state.patient_id,
                emergency=any(a == "staff request: urgent_symptoms" for a in state.actions),
                usage=asdict(
                    summarize_session_usage(
                        session.usage.model_usage,
                        llm_model,
                        (datetime.now(UTC) - call_started).total_seconds(),
                    )
                ),
            )

    async def _on_shutdown() -> None:
        # LiveKit runs shutdown callbacks concurrently, so ordering lives in one callback:
        # the connection pool must outlive the save.
        try:
            await _save_call()
        finally:
            await engine.dispose()

    ctx.add_shutdown_callback(_on_shutdown)

    await session.start(
        agent=Receptionist(toolbox, build_instructions(clinic, utcnow())), room=ctx.room
    )
    await session.generate_reply(instructions=GREETING.format(clinic_name=clinic.name))


if __name__ == "__main__":
    cli.run_app(server)
