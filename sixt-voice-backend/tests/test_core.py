import asyncio
import json

import pytest

from app.config import Config
from app.context import ContextService
from app.llm import ScriptedLLM
from app.mock_mcp import MockSixtMCP
from app.models import BookingDraft
from app.orchestrator import VoiceSession
from app.speech import SpeechChunker
from app.tools import LLM_TOOL_NAMES, TOOL_SCHEMAS, ToolRuntime


def make_session(latency=0.0, llm=None):
    events: list[dict] = []

    async def send(ev):
        events.append(ev)

    cfg = Config(mock_latency=latency)
    s = VoiceSession(llm or ScriptedLLM(latency), MockSixtMCP(latency=latency, weather_mode="snow"), send, cfg)
    return s, events


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- safety
def test_llm_cannot_confirm():
    assert "confirm_booking" not in LLM_TOOL_NAMES
    assert not any("confirm" in n for n in LLM_TOOL_NAMES)
    assert {t["function"]["name"] for t in TOOL_SCHEMAS} == LLM_TOOL_NAMES


def test_confirm_requires_draft_booking():
    async def go():
        s, ev = make_session()
        await s.confirm()
        assert ev[-1]["type"] == "error"
        assert s.draft.status == "collecting"
    run(go())


def test_remote_mcp_tools_are_forwarded_and_dispatched():
    class RemoteMCP:
        called = None

        async def list_tools(self):
            return [{"name": "SuggestLocations", "description": "Find locations.",
                     "schema": {"type": "object", "properties": {"query": {"type": "string"}},
                                "required": ["query"]}}]

        async def call_tool(self, name, args):
            self.called = (name, args)
            return {"locations": []}

    async def go():
        mcp = RemoteMCP()
        tools = ToolRuntime(BookingDraft(), mcp, ContextService(mcp), {})
        schemas = await tools.llm_schemas()
        assert schemas[0]["function"]["name"] == "SuggestLocations"
        assert schemas[0]["function"]["parameters"]["required"] == ["query"]
        assert await tools.call("SuggestLocations", {"query": "Munich"}) == {"locations": []}
        assert mcp.called == ("SuggestLocations", {"query": "Munich"})
        assert "error" in await tools.call("NotARealTool", {})

    run(go())


# ---------------------------------------------------------------- draft
def test_draft_validation_and_order():
    d = BookingDraft()
    r = d.apply({"pickup_at": "not-a-date"})
    assert r["errors"] and d.pickup_at is None
    d.apply({"pickup_at": "2026-12-04T10:00", "dropoff_at": "2026-12-06T10:00"})
    r = d.apply({"dropoff_at": "2026-12-01T10:00"})
    assert r["errors"] and d.dropoff_at == "2026-12-06T10:00"
    assert d.missing() == ["pickup_location"]


def test_change_after_quote_invalidates():
    d = BookingDraft(pickup_location="Munich", pickup_at="2026-12-04T10:00", dropoff_at="2026-12-06T10:00")
    d.status, d.quote, d.draft_booking_id = "awaiting_confirmation", {"quote_id": "q"}, "DRF-1"
    r = d.apply({"dropoff_at": "2026-12-07T10:00"})
    assert r["invalidated"] and d.status == "collecting" and d.quote is None and d.draft_booking_id is None


def test_trip_vibe_does_not_invalidate():
    d = BookingDraft()
    d.status = "quoted"
    r = d.apply({"trip": {"vibe": "relaxed"}})
    assert not r["invalidated"] and d.status == "quoted"


# ---------------------------------------------------------------- chunker
def test_chunker_first_soft_break_then_sentences():
    c = SpeechChunker()
    out = []
    for tok in ["Sure, ", "let me check ", "what's available ", "for you. ", "One ", "moment. ", "Done"]:
        out += c.feed(tok)
    tail = c.flush()
    assert out[0] == "Sure, let me check what's available for you."  # no early cut, comma too short
    assert out[1] == "One moment."
    assert tail == "Done"


def test_chunker_early_comma_when_long_enough():
    c = SpeechChunker()
    out = []
    for tok in "Okay so for a ski weekend in Salzburg, I would go with the quattro. ".split(" "):
        out += c.feed(tok + " ")
    assert out[0].endswith("Salzburg,")  # first chunk released at the comma, before the sentence ends


def test_chunker_strips_markdown_and_keeps_decimals():
    c = SpeechChunker()
    out = c.feed("That is **3.5 hours** away. ")
    assert out == ["That is 3.5 hours away."]


# ---------------------------------------------------------------- full flow
def test_full_flow_reaches_confirmation_without_repeating_questions():
    async def go():
        s, ev = make_session()
        await s.start_turn("I need an SUV from Munich Airport to Salzburg this Friday for a ski weekend")
        await s.wait_idle()
        spoken = [e["text"] for e in ev if e["type"] == "speech"]
        assert any("bring it back" in t for t in spoken)  # asks only the one missing thing
        assert not any("Where" in t or "pick it up" in t for t in spoken)  # never re-asks known slots
        ev.clear()
        await s.start_turn("back on sunday")
        await s.wait_idle()
        assert s.draft.status == "awaiting_confirmation"
        assert s.draft.trip.purpose == "ski trip"
        # snow -> AWD car selected
        assert "quattro" in s.draft.quote["offer_summary"] or "4MOTION" in s.draft.quote["offer_summary"]
        assert any(e["type"] == "turn_done" for e in ev)
        await s.confirm()
        assert s.draft.status == "confirmed" and s.draft.confirmation_number
    run(go())


def test_changing_dates_after_draft_resets_status():
    async def go():
        s, ev = make_session()
        await s.start_turn("SUV from Munich to Salzburg this friday back on sunday")
        await s.wait_idle()
        assert s.draft.status == "awaiting_confirmation"
        res = await s.tools.call("update_booking_draft", {"dropoff_at": "2026-12-20T10:00"})
        assert res["invalidated"] and s.draft.status == "collecting"
        assert (await s.tools.call("create_draft_booking", {}))["error"]
    run(go())


# ---------------------------------------------------------------- barge-in / prefetch / errors
def test_barge_in_cancels_turn_and_keeps_history_valid():
    async def go():
        s, ev = make_session(latency=1.0)
        await s.start_turn("SUV from Munich to Salzburg this friday back on sunday")
        await asyncio.sleep(0.9)  # mid tool-chain
        await s.start_turn("actually make it Monday")
        await s.wait_idle()
        # no dangling assistant tool_calls without tool responses
        for i, m in enumerate(s.history):
            if m["role"] == "assistant" and m.get("tool_calls"):
                ids = {c["id"] for c in m["tool_calls"]}
                following = {x.get("tool_call_id") for x in s.history[i + 1:i + 1 + len(ids)]}
                assert ids == following
        assert any(e["type"] == "turn_done" and e["turn_id"] == 2 for e in ev)
    run(go())


def test_partial_prefetch_is_reused():
    async def go():
        s, _ = make_session(latency=0.2)
        assert s.on_partial("I need a car to Salzburg") == ["Salzburg"]
        await s.tools.call("update_booking_draft", {"pickup_location": "Munich", "dropoff_location": "Salzburg",
                                                    "pickup_at": "2026-12-04T10:00", "dropoff_at": "2026-12-06T10:00"})
        before = s.context.prefetch_hits
        r = await s.tools.call("get_trip_context", {})
        assert s.context.prefetch_hits == before + 1
        assert r["weather"]["condition"] == "snow" and r["hints"]
    run(go())


def test_llm_failure_speaks_fallback():
    class Boom:
        async def stream(self, messages, tools):
            from app.llm import LLMError
            raise LLMError("gateway down")
            yield

    async def go():
        s, ev = make_session(llm=Boom())
        await s.start_turn("hello")
        await s.wait_idle()
        assert any(e["type"] == "error" for e in ev)
        assert any(e["type"] == "speech" and "Sorry" in e["text"] for e in ev)
        assert ev[-1]["type"] == "state" and ev[-1]["state"] == "listening"
    run(go())


def test_bad_tool_args_return_error_not_crash():
    async def go():
        s, _ = make_session()
        r = await s.tools.call("get_quote", {"wrong": 1})
        assert "error" in r
        r = await s.tools.call("delete_everything", {})
        assert "error" in r
    run(go())


# ---------------------------------------------------------------- websocket
def test_websocket_roundtrip(monkeypatch):
    monkeypatch.setenv("LLM_MODE", "mock")
    monkeypatch.setenv("MOCK_LATENCY", "0")
    from starlette.testclient import TestClient
    from app.server import app

    with TestClient(app) as client:
        assert client.get("/health").json()["ok"]
        page = client.get("/")
        assert page.status_code == 200
        assert "Hey Sixt" in page.text
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "hello", "client_context": {}})
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_text", "text": "SUV from Munich to Salzburg this friday back on sunday"})
            seen = []
            while True:
                e = ws.receive_json()
                seen.append(e["type"])
                if e["type"] == "turn_done":
                    break
            assert "speech" in seen and "draft" in seen
            ws.send_json({"type": "confirm"})
            types = []
            while "confirmed" not in types:
                types.append(ws.receive_json()["type"])
