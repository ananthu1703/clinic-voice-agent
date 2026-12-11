from types import SimpleNamespace

from app.services.pricing import CallUsage, estimate_cost, summarize_session_usage


def test_cost_adds_up_each_part_of_a_call() -> None:
    usage = CallUsage(
        llm_model="openai/gpt-oss-120b",
        llm_input_tokens=1_000_000,
        llm_output_tokens=100_000,
        stt_seconds=120,
        tts_characters=2_000,
        call_seconds=180,
    )

    cost = estimate_cost(usage)

    assert cost["llm"] == round(0.33 + 0.071, 4)
    assert cost["speech_to_text"] == round(2 * 0.0048, 4)
    assert cost["text_to_speech"] == 0.1
    assert cost["voice_platform"] == 0.03
    assert cost["total"] == round(0.401 + 0.0096 + 0.1 + 0.03, 4)


def test_unknown_model_costs_nothing_rather_than_crashing() -> None:
    assert estimate_cost(CallUsage(llm_model="someone/else", llm_input_tokens=10))["llm"] == 0


def test_session_usage_is_collapsed_per_kind() -> None:
    model_usage = [
        SimpleNamespace(
            type="llm_usage", input_tokens=900, input_cached_tokens=600, output_tokens=80
        ),
        SimpleNamespace(
            type="llm_usage", input_tokens=100, input_cached_tokens=0, output_tokens=20
        ),
        SimpleNamespace(type="stt_usage", audio_duration=42.04),
        SimpleNamespace(type="tts_usage", characters_count=350),
        SimpleNamespace(type="eot_usage", total_requests=5),
    ]

    usage = summarize_session_usage(model_usage, "openai/gpt-oss-120b", call_seconds=61.27)

    assert (usage.llm_input_tokens, usage.llm_cached_tokens, usage.llm_output_tokens) == (
        1000,
        600,
        100,
    )
    assert (usage.stt_seconds, usage.tts_characters, usage.call_seconds) == (42.0, 350, 61.3)
