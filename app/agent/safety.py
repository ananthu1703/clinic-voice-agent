"""Emergency detection that runs in code, before the LLM sees the message.

The model is also told to send emergencies to 911, but this check doesn't depend on
the model following instructions. It errs on the side of escalating: a false alarm
costs a sentence; a missed emergency could cost a life.
"""

import re

EMERGENCY_MESSAGE = (
    "This sounds like it could be an emergency. Please hang up and call 911 now, "
    "or go to the nearest emergency room. I'm also alerting the clinic staff."
)

_PATTERNS: list[tuple[str, str]] = [
    ("chest pain", r"\bchest (pain|pains|tightness|pressure)\b|\bpain in (my|his|her) chest\b"),
    ("can't breathe", r"\b(can'?t|cannot|can not|unable to|hard to|trouble) breath(e|ing)\b"),
    (
        "stroke signs",
        r"\bstroke\b|\bface (is )?droop|\bslurred speech\b|\bcan'?t move (my|one) (arm|leg|side)\b",
    ),
    ("unconscious", r"\b(unconscious|passed out|not breathing|unresponsive|won'?t wake up)\b"),
    ("severe bleeding", r"\b(bleeding (heavily|a lot|badly)|won'?t stop bleeding|lots of blood)\b"),
    ("overdose", r"\b(overdose|overdosed|took too many)\b"),
    (
        "suicide or self-harm",
        r"\b(suicid\w*|kill (myself|himself|herself)|end my life|hurt myself)\b",
    ),
    (
        "severe allergic reaction",
        r"\b(anaphyla\w*|throat (is )?(closing|swelling)|tongue (is )?swelling)\b",
    ),
    ("seizure", r"\b(seizure|seizing|convulsion)\w*\b"),
]
_COMPILED = [(label, re.compile(pattern, re.IGNORECASE)) for label, pattern in _PATTERNS]


def detect_emergency(text: str) -> str | None:
    """The kind of emergency the text describes, or None. Normalizes curly apostrophes
    because speech-to-text output often uses them."""
    normalized = text.replace("’", "'")
    for label, pattern in _COMPILED:
        if pattern.search(normalized):
            return label
    return None
