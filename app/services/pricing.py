"""What a call would cost at list prices. The demo runs on free tiers (actual cost $0); this
estimates the paid cost so the per-call economics are visible.

Prices checked 2026-12-11. Each has its source, and some are uncertain:
- Groq: console.groq.com/docs/models (official; raised on 2026-12-01). It shows no cached-
  input price, so cached tokens are charged as normal input here: a deliberate overestimate.
- Deepgram Nova-3 streaming: deepgram.com/pricing (official), labelled "promo" with no end
  date; the regular price is $0.0077/min.
- Cartesia: docs.cartesia.ai/pricing (official) says ~1 credit per character; the credit price
  ($5 per 100K credits on the Pro plan) is from a third-party summary of cartesia.ai/pricing.
- LiveKit Cloud: 1,000 agent minutes/month free; $0.01/min beyond (third-party figure).
"""

from dataclasses import dataclass
from typing import Any

PRICES_CHECKED = "2026-12-11"

# USD per 1M tokens: (input, output)
LLM_PRICES: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-120b": (0.33, 0.71),
    "openai/gpt-oss-20b": (0.17, 0.36),
    "qwen/qwen3.8-27b": (0.80, 4.00),
}
STT_PER_MINUTE = 0.0048  # Deepgram Nova-3 streaming, pay as you go (promo; regular 0.0077)
TTS_PER_CHARACTER = 5.0 / 100_000  # Cartesia Pro plan: $5 for 100K credits, ~1 credit/char
AGENT_PER_MINUTE = 0.01  # LiveKit Cloud agent session minute, beyond the free allowance


@dataclass(frozen=True)
class CallUsage:
    llm_model: str
    llm_input_tokens: int = 0
    llm_cached_tokens: int = 0  # part of llm_input_tokens
    llm_output_tokens: int = 0
    stt_seconds: float = 0.0
    tts_characters: int = 0
    call_seconds: float = 0.0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CallUsage":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


def estimate_cost(usage: CallUsage) -> dict[str, float]:
    """USD per part and in total, rounded to a hundredth of a cent."""
    input_price, output_price = LLM_PRICES.get(usage.llm_model, (0.0, 0.0))
    parts = {
        "llm": (usage.llm_input_tokens * input_price + usage.llm_output_tokens * output_price)
        / 1_000_000,
        "speech_to_text": usage.stt_seconds / 60 * STT_PER_MINUTE,
        "text_to_speech": usage.tts_characters * TTS_PER_CHARACTER,
        "voice_platform": usage.call_seconds / 60 * AGENT_PER_MINUTE,
    }
    parts = {k: round(v, 4) for k, v in parts.items()}
    return parts | {"total": round(sum(parts.values()), 4)}


def summarize_session_usage(
    model_usage: list[Any], llm_model: str, call_seconds: float
) -> CallUsage:
    """Collapse LiveKit's per-model usage list (AgentSession.usage.model_usage)."""
    totals: dict[str, float] = {
        "llm_input_tokens": 0,
        "llm_cached_tokens": 0,
        "llm_output_tokens": 0,
        "stt_seconds": 0.0,
        "tts_characters": 0,
    }
    for usage in model_usage:
        kind = getattr(usage, "type", "")
        if kind == "llm_usage":
            totals["llm_input_tokens"] += usage.input_tokens
            totals["llm_cached_tokens"] += usage.input_cached_tokens
            totals["llm_output_tokens"] += usage.output_tokens
        elif kind == "stt_usage":
            totals["stt_seconds"] += usage.audio_duration
        elif kind == "tts_usage":
            totals["tts_characters"] += usage.characters_count
    return CallUsage(
        llm_model=llm_model,
        llm_input_tokens=int(totals["llm_input_tokens"]),
        llm_cached_tokens=int(totals["llm_cached_tokens"]),
        llm_output_tokens=int(totals["llm_output_tokens"]),
        stt_seconds=round(totals["stt_seconds"], 1),
        tts_characters=int(totals["tts_characters"]),
        call_seconds=round(call_seconds, 1),
    )
