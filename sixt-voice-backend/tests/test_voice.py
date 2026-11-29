"""Two-model voice: fast opener + main model."""
import asyncio

from app.llm import LLMEvent, ScriptedLLM
from app.speech import safe_opener
from helpers import DEMO_1, make_session, run


def test_safe_opener_blocks_anything_factual():
    assert safe_opener("Lovely, a comfortable BMW for the two of you and your dog.") == \
        "Lovely, a comfortable BMW for the two of you and your dog."
    assert safe_opener('"Sicily, nice." Then more text.') == "Sicily, nice."
    for bad in ("It's only 76 euros!", "Great, it's available.", "Done, I've booked it.", "Shall I book it?",
                "€13 more.", "One two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen."):
        assert safe_opener(bad) is None, bad


def test_language_contract_defaults_switches_and_preserves():
    from app.speech import STT_LOCALES, TTS_LOCALES, detect_language

    assert detect_language("I'm going to Munich", "en") == "en"
    assert detect_language("Sprich bitte auf Deutsch", "en") == "de"
    assert detect_language("Répondez en français, s'il vous plaît", "de") == "fr"
    assert detect_language("Please continue in English", "fr") == "en"
    assert STT_LOCALES == {"en": "en-US", "de": "de-DE", "fr": "fr-FR"}
    assert TTS_LOCALES == {"en": "en-US", "de": "de-DE", "fr": "fr-FR"}

    async def go():
        s, ev = make_session(llm=TwoModelLLM(), latency=0.0)
        s.opener_model = "fast"
        s.update_language("fr", "en-US", "de-DE")
        assert s.stt_locale == "fr-FR" and s.tts_locale == "fr-FR"
        await s.start_turn("Sprich bitte auf Deutsch")
        await s.wait_idle()
        assert s.conversation_language == "de"
        assert s.stt_locale == "de-DE"
        assert s.tts_locale == "de-DE"
        assert s.client_context["conversation_language"] == "de"
        await s.start_turn("Please continue in English")
        await s.wait_idle()
        assert s.conversation_language == "en"
        assert s.stt_locale == "en-US"
        assert s.tts_locale == "en-US"
    run(go())


def test_hello_uses_nested_locale_contract_and_emits_explicit_switch_event():
    async def go():
        s, ev = make_session(latency=0.0)
        await s.handle_message({
            "type": "hello",
            "client_context": {"device_locale": "de-DE", "conversation_language": "fr",
                               "stt_locale": "de-DE", "tts_locale": "de-DE"},
        })
        assert s.conversation_language == "fr"
        assert s.stt_locale == s.tts_locale == "fr-FR"
        ready = ev[-1]
        assert ready["type"] == "ready" and ready["conversation_language"] == "fr"

        await s.handle_message({"type": "set_language", "conversation_language": "de", "stt_locale": "fr-FR"})
        assert s.conversation_language == "de"
        assert s.stt_locale == s.tts_locale == "de-DE"
        assert ev[-1] == {**ev[-1], "type": "language", "conversation_language": "de",
                           "stt_locale": "de-DE", "tts_locale": "de-DE"}
    run(go())


def test_language_detection_is_conservative_but_switches_real_sentences():
    from app.speech import detect_language

    assert detect_language("merci", "en") == "en"  # one borrowed word is not a language switch
    assert detect_language("Je voudrais une voiture avec un chien", "en") == "fr"
    assert detect_language("Ich möchte ein Auto mit Hund mieten", "fr") == "de"


def test_default_prompt_does_not_invent_customer_name():
    from app.models import TripState
    from app.prompt import DEFAULT_PROFILE, build_system_prompt

    prompt = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin")
    assert "Alex" not in prompt
    assert "Never call the customer by a name unless it was explicitly supplied" in prompt


def test_restoring_legacy_demo_profile_drops_seeded_name():
    from app.config import Config
    from app.context import ContextService
    from app.llm import ScriptedLLM
    from app.orchestrator import VoiceSession
    from app.sixt import MockSixtBackend

    session = VoiceSession(ScriptedLLM(0), MockSixtBackend(), None, Config(context_mode="offline"),
                           context=ContextService(live=False))
    state = session.to_state()
    state["profile"] = {**state["profile"], "name": "Alex"}
    session.load_state(state)
    assert "name" not in session.profile


class TwoModelLLM:
    """Fast model answers instantly; main model is the scripted agent (slower)."""

    def __init__(self):
        self.main = ScriptedLLM(latency=2.0)
        self.system_prompts = []

    async def stream(self, messages, tools, model=None):
        if model == "fast":
            await asyncio.sleep(0.05)
            yield LLMEvent("text", text="Lovely, a comfortable BMW for you two and the dog.")
            return
        self.system_prompts.append(messages[0]["content"])
        async for ev in self.main.stream(messages, tools):
            yield ev


def test_opener_speaks_first_and_is_recorded_once():
    async def go():
        llm = TwoModelLLM()
        s, ev = make_session(llm=llm, latency=0.0)
        s.opener_model = "fast"
        await s.start_turn(DEMO_1)
        await s.wait_idle()
        speech = [e for e in ev if e["type"] == "speech"]
        assert speech[0].get("opener") and speech[0]["text"].startswith("Lovely")
        assert "ALREADY been spoken" in llm.system_prompts[0]  # main model told not to re-acknowledge
        said = " ".join(m.get("content") or "" for m in s.history if m["role"] == "assistant")
        assert said.count("Lovely, a comfortable BMW for you two") == 1
        done = next(e for e in ev if e["type"] == "turn_done")["metrics"]
        assert done["opener_ms"] < done["total_ms"]
    run(go())


def test_opener_is_dropped_when_main_model_already_spoke():
    class SlowOpener(TwoModelLLM):
        async def stream(self, messages, tools, model=None):
            if model == "fast":
                await asyncio.sleep(1.0)
                yield LLMEvent("text", text="Lovely.")
                return
            async for ev in self.main.stream(messages, tools):
                yield ev

    async def go():
        llm = SlowOpener()
        llm.main = ScriptedLLM(latency=0.0)
        s, ev = make_session(llm=llm)
        s.opener_model = "fast"
        await s.start_turn(DEMO_1)
        await s.wait_idle()
        assert not any(e.get("opener") for e in ev if e["type"] == "speech")
    run(go())


def test_questions_get_a_canned_opener_never_a_guessed_answer():
    from app.speech import is_question

    assert is_question("What do I need to bring to the counter?") and is_question("where are the keys")
    assert not is_question("I'm going to Italy with my dog")

    async def go():
        llm = TwoModelLLM()
        s, ev = make_session(llm=llm)
        s.opener_model = "fast"
        await s.start_turn("What do I need to bring to the counter?")
        await s.wait_idle()
        first = next(e for e in ev if e["type"] == "speech")
        assert first.get("opener") and first["text"] == "Let me check that for you."
    run(go())
