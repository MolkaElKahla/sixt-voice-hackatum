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


def test_instructions_forbid_inventing_facts():
    text = live_instructions("en")
    assert "ask_sixt" in text and "Never invent" in text and "confirms in the app" in text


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
