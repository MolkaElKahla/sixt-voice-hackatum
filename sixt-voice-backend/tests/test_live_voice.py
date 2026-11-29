import asyncio
import json

import pytest

from app import live_voice
from app.live_voice import extract_tool_call, live_instructions, run_sixt_turn, session_body, voice_engine


def test_engine_defaults_to_browser(monkeypatch):
    monkeypatch.delenv("VOICE_ENGINE", raising=False)
    assert voice_engine()[0] == "browser"


def test_live_needs_an_openai_key(monkeypatch):
    monkeypatch.setenv("VOICE_ENGINE", "live")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    engine, reason = voice_engine()
    assert engine == "browser" and "OPENAI_API_KEY" in reason
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert voice_engine() == ("live", "")


def test_session_body_matches_the_documented_shape(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    body = session_body("v=0 offer", "de")
    assert body["transport"] == {"type": "webrtc", "sdp": "v=0 offer"}
    sess = body["session"]
    assert sess["model"] == "gpt-live-1.1"
    assert sess["audio"]["output"]["voice"] == "marin"
    assert "German" in sess["instructions"]
    deleg = sess["delegation"]
    assert deleg["type"] == "responses"
    tool = deleg["responses"]["tools"][0]
    assert tool["name"] == "ask_sixt" and tool["parameters"]["required"] == ["utterance"]
    assert "sk-test" not in json.dumps(body)  # the key is never part of what the browser could see


def test_the_voice_adds_no_second_personality_and_delegates_everything():
    text = live_instructions("en")
    assert "ask_sixt" in text and "confirms in the app" in text
    assert "Never answer from your own knowledge" in text
    assert "greetings, thanks, feelings" in text           # nothing is answered by the voice itself
    assert "exactly once" in text and "(nothing to add)" in text
    assert "no acknowledgment, no filler" in text
    assert "Absolutely" not in text                        # no competing stock phrases
    assert "warm, confident, naturally expressive" in text  # the voice direction


def test_delegate_and_voice_do_not_conflict():
    body = live_voice.session_body("sdp", "en")
    d = body["session"]["delegation"]["responses"]
    assert d["tool_choice"] == "required" and d["parallel_tool_calls"] is False
    assert "exactly once for each customer turn" in d["instructions"] and "verbatim" in d["instructions"]
    assert "answer" not in d["instructions"].split("never summarise")[0].lower().replace("answer them yourself", "")
    optional_off = live_voice.session_body("sdp", "en", optional=False)["session"]["delegation"]["responses"]
    assert "parallel_tool_calls" not in optional_off


def test_voice_is_chosen_from_the_environment_at_session_creation(monkeypatch):
    monkeypatch.setenv("OPENAI_LIVE_VOICE", "cedar")
    assert live_voice.session_body("sdp", "en")["session"]["audio"]["output"]["voice"] == "cedar"
    monkeypatch.delenv("OPENAI_LIVE_VOICE")
    assert live_voice.session_body("sdp", "en")["session"]["audio"]["output"]["voice"] == "marin"
    monkeypatch.setenv("OPENAI_LIVE_VOICE_DIRECTION", "Whisper like a librarian.")
    assert "Whisper like a librarian." in live_instructions("en")


def test_exhausted_credits_send_the_page_to_the_fallback_voice_and_recover(monkeypatch):
    monkeypatch.setenv("VOICE_ENGINE", "live")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setitem(live_voice._UNAVAILABLE, "until", 0.0)
    assert voice_engine() == ("live", "")
    live_voice.mark_live_unavailable('{"code":"credit_balance_exhausted","message":"You have no credits remaining"}')
    engine, reason = voice_engine()
    assert engine == "browser" and "no credits" in reason
    monkeypatch.setitem(live_voice._UNAVAILABLE, "until", 0.0)  # TTL passed: Live is tried again
    assert voice_engine()[0] == "live"


def test_a_concurrent_second_delegated_call_does_not_produce_a_second_answer():
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, raw):
            self.sent.append(json.loads(raw))

    class Slow(FakeSession):
        session_id = "s1"
        conversation_language = "de"

        async def start_turn(self, text):
            await asyncio.sleep(0.05)
            for fn in list(self.subs):
                await fn({"type": "speech", "kind": "sentence", "text": "Das BMW 520 passt gut."})

    async def go():
        bridge, ws, sess = live_voice.LiveBridge(), WS(), Slow()
        await asyncio.gather(bridge._answer(ws, sess, {"call_id": "a", "utterance": "ein BMW"}),
                             bridge._answer(ws, sess, {"call_id": "b", "utterance": "ein BMW"}))
        outs = {m["item"]["call_id"]: json.loads(m["item"]["output"])["text"]
                for m in ws.sent if m["type"] == "response.item.create"}
        assert sorted(outs.values()) == sorted(["Das BMW 520 passt gut.", "(nothing to add)"])
        # empty utterance: localized, never English to a German customer
        ws2, sess2 = WS(), Slow()
        await bridge._answer(ws2, sess2, {"call_id": "c", "utterance": ""})
        assert "Entschuldigung" in json.loads(ws2.sent[0]["item"]["output"])["text"]
    asyncio.run(go())


CALL = {"type": "function_call", "name": "ask_sixt", "call_id": "call_1", "arguments": json.dumps({"utterance": " a BMW "})}


def test_extracts_call_from_envelope_and_bare_event():
    inner = {"type": "response.output_item.done", "item": CALL}
    assert extract_tool_call({"type": "response.event", "delegation_id": "d", "event": inner}) == \
        {"call_id": "call_1", "utterance": "a BMW"}
    assert extract_tool_call(inner)["call_id"] == "call_1"


@pytest.mark.parametrize("msg", [
    {"type": "session.started"},
    {"type": "response.event", "event": {"type": "response.completed"}},
    {"type": "response.output_item.done", "item": {**CALL, "name": "other_tool"}},
    {"type": "response.output_item.done", "item": {**CALL, "call_id": ""}},
    {"type": "response.output_item.done", "item": {"type": "message"}},
])
def test_ignores_everything_else(msg):
    assert extract_tool_call(msg) is None


def test_bad_arguments_give_empty_utterance():
    msg = {"type": "response.output_item.done", "item": {**CALL, "arguments": "{not json"}}
    assert extract_tool_call(msg)["utterance"] == ""


class FakeSession:
    def __init__(self):
        self.subs = []

    def subscribe(self, fn):
        self.subs.append(fn)

    def unsubscribe(self, fn):
        self.subs.remove(fn)

    async def start_turn(self, text):
        for fn in list(self.subs):
            await fn({"type": "speech", "kind": "filler", "text": "One moment."})
            await fn({"type": "speech", "kind": "sentence", "text": "I found a BMW."})
            await fn({"type": "tool_result"})
            await fn({"type": "speech", "kind": "sentence", "text": "Shall I book it?"})

    async def wait_idle(self):
        return None


def test_delegated_turn_returns_spoken_sentences_without_fillers():
    s = FakeSession()
    assert asyncio.run(run_sixt_turn(s, "I want a BMW")) == "I found a BMW. Shall I book it?"
    assert s.subs == []  # collector always unsubscribed


def test_live_settings_read_env(monkeypatch):
    monkeypatch.setenv("OPENAI_LIVE_MODEL", "gpt-live-1")
    assert live_voice.live_settings()["model"] == "gpt-live-1"
