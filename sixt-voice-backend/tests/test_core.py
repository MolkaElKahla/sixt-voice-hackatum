"""Conversation + orchestration: the critical voice flows."""
import asyncio
import json

from app.config import Config
from app.models import TripState
from app.speech import SpeechChunker
from app.tools import LLM_TOOL_NAMES, TOOL_SCHEMAS, ToolRuntime
from helpers import DEMO_1, DEMO_2, make_session, run, say, spoken


# ---------------------------------------------------------------- safety
def test_llm_cannot_confirm_or_cancel():
    assert not any("confirm" in n or "cancel" in n for n in LLM_TOOL_NAMES)
    assert {t["function"]["name"] for t in TOOL_SCHEMAS} == LLM_TOOL_NAMES


def test_confirm_requires_final_summary():
    async def go():
        s, ev = make_session()
        res = await s.confirm()
        assert "error" in res and ev[-1]["type"] == "error"
        assert s.trip.status == "collecting"
    run(go())


def test_raw_mcp_debug_toolset_forwards_tools():
    class RawMCP:
        called = None

        async def list_tools(self):
            return [{"name": "SuggestLocations", "description": "Find locations.",
                     "schema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}]

        async def call_tool(self, name, args):
            self.called = (name, args)
            return {"locations": []}

    class Backend:
        source = "x"
        mcp = RawMCP()

    async def go():
        from app.context import ContextService
        tools = ToolRuntime(TripState(), Backend(), ContextService(live=False), {}, Config(agent_toolset="raw_mcp"))
        schemas = await tools.llm_schemas()
        assert schemas[0]["function"]["parameters"]["required"] == ["query"]
        assert await tools.call("SuggestLocations", {"query": "Munich"}) == {"locations": []}
        assert "error" in await tools.call("NotARealTool", {})
    run(go())


# ---------------------------------------------------------------- chunker
def test_chunker_first_soft_break_then_sentences():
    c = SpeechChunker()
    out = []
    for tok in ["Sure, ", "let me check ", "what's available ", "for you. ", "One ", "moment. ", "Done"]:
        out += c.feed(tok)
    assert out[0] == "Sure, let me check what's available for you."
    assert out[1] == "One moment."
    assert c.flush() == "Done"


def test_chunker_early_comma_when_long_enough():
    c = SpeechChunker()
    out = []
    for tok in "Okay so for a ski weekend in Salzburg, I would go with the quattro. ".split(" "):
        out += c.feed(tok + " ")
    assert out[0].endswith("Salzburg,")


def test_chunker_strips_markdown_and_keeps_decimals():
    assert SpeechChunker().feed("That is **3.5 hours** away. ") == ["That is 3.5 hours away."]


def test_tts_normalizes_language_units_and_prices():
    from app.speech import for_tts

    assert for_tts("The 689 km trip costs 82.81 EUR.", "en") == \
        "The 689 kilometres trip costs 82 euros 81."
    assert for_tts("Die Strecke 689 km kostet 82.81 EUR.", "de") == \
        "Die Strecke 689 Kilometer kostet 82 Euro 81."
    assert for_tts("Le trajet fait 689 km et coûte 82.81 EUR.", "fr") == \
        "Le trajet fait 689 kilomètres et coûte 82 euros 81."


# ---------------------------------------------------------------- the demo journey
def test_demo_flow_extracts_everything_and_asks_only_whats_missing():
    async def go():
        s, ev = make_session()
        said = await say(s, ev, DEMO_1)
        t = s.trip
        assert t.destination == "Italy" and t.travellers.adults == 2 and t.travellers.pets == ["dog"]
        assert t.preferences.brands == ["BMW"] and t.preferences.comfort == "comfortable"
        assert t.pickup_at and t.dropoff_at  # "this weekend" resolved, not asked
        assert t.missing() == ["pickup_location"]
        question = " ".join(said).lower()
        assert "where" in question  # the one essential question
        for known in ("dog", "brand", "how many", "when", "weekend"):
            assert known not in question.split("where")[-1]  # never re-asks known facts
        # context work started before the customer answered
        assert any(e["type"] == "tool_call" and e["name"] == "get_trip_context" for e in ev)
    run(go())


def test_demo_flow_reaches_confirmation_with_evidence_based_extras():
    async def go():
        s, ev = make_session()
        await say(s, ev, DEMO_1)
        said = await say(s, ev, DEMO_2)
        assert not any("where" in x.lower() for x in said)
        assert s.trip.status == "quoted"
        assert s.trip.selected_offer["title"].startswith("BMW")
        assert s.trip.selected_offer["bags"] >= 4  # room for luggage + dog
        types = {e["type"] for e in ev}
        assert {"offers", "context", "recommendations", "booking_options"} <= types
        rec_ids = {r["id"] for r in next(e for e in reversed(ev) if e["type"] == "recommendations")["recommendations"]}
        assert {"cross_border", "unlimited_mileage", "additional_driver"} <= rec_ids

        await say(s, ev, "yes")
        assert s.trip.status == "awaiting_confirmation"
        summary = next(e for e in ev if e["type"] == "booking_summary")
        assert summary["requires_approval"] and summary["price_check"]["matches"]
        assert "Cross-border driving" in s.trip.summary["add_ons"]
        assert s.trip.summary["mileage"] == "Unlimited kilometers"
        assert set(s.trip.accepted_recommendations) == {"cross_border", "unlimited_mileage"}

        res = await s.confirm()
        assert s.trip.status == "confirmed" and s.trip.confirmation_number == res["confirmation_number"]
        assert not res["simulated"]
        call = s.backend.confirm_calls[-1]
        assert call["agreed_total"] == s.trip.summary["total_display"]  # the exact total the user saw
        assert s.trip.stage == "preparation"
    run(go())


def test_client_can_edit_booking_options_and_get_updated_review_before_confirm():
    async def go():
        s, ev = make_session(latency=0.0)
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        assert s.trip.draft_booking_id and s.trip.status == "quoted"

        ev.clear()
        await s.handle_message({
            "type": "configure_booking",
            "mileage": "unlimited",
            "addons": ["cross_border"],
            "remove_addons": [],
            "user_requested": True,
        })
        assert any(e["type"] == "booking_options" for e in ev)
        summary = next(e for e in ev if e["type"] == "booking_summary")
        assert summary["summary"]["mileage"] == "Unlimited kilometers"
        assert "Cross-border driving" in summary["summary"]["add_ons"]
        assert summary["summary"]["total_display"]
        assert summary["summary"]["lines"]
        assert s.trip.status == "awaiting_confirmation"
        assert not any(e["type"] == "confirmed" for e in ev)

        ev.clear()
        await s.handle_message({
            "type": "configure_booking",
            "mileage": "included",
            "addons": [],
            "remove_addons": ["cross_border"],
            "user_requested": True,
        })
        updated = next(e for e in ev if e["type"] == "booking_summary")["summary"]
        assert updated["mileage"] != "Unlimited kilometers"
        assert "Cross-border driving" not in updated["add_ons"]
        assert updated["total"] < summary["summary"]["total"]
        assert not any(e["type"] == "confirmed" for e in ev)

        ev.clear()
        await s.handle_message({"type": "hello", "conversation_language": "en"})
        types = [e["type"] for e in ev]
        assert "ready" in types
        assert "booking_options" in types
        assert "booking_summary" in types
    run(go())


def test_declining_recommendations_is_remembered():
    async def go():
        s, ev = make_session()
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        await say(s, ev, "no thanks")
        assert s.trip.status == "awaiting_confirmation"
        assert {"cross_border", "unlimited_mileage"} <= set(s.trip.rejected_recommendations)
        assert s.trip.summary["add_ons"] == []
        recs = await s.tools.call("get_recommendations", {})
        assert not {"cross_border", "unlimited_mileage"} & {r["id"] for r in recs["recommendations"]}
        # and the gate holds even if the model tries to add a declined item
        res = await s.tools.call("configure_booking", {"addons": ["cross_border"]})
        assert "declined" in res["error"]
        res = await s.tools.call("configure_booking", {"addons": ["cross_border"], "user_requested": True})
        assert "Cross-border driving" in res["extras"]
    run(go())


def test_changing_dates_after_summary_discards_booking():
    async def go():
        s, ev = make_session()
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        await say(s, ev, "yes")
        assert s.trip.status == "awaiting_confirmation"
        from datetime import datetime, timedelta
        new = datetime.fromisoformat(s.trip.pickup_at) + timedelta(days=10)
        s.tools.begin_turn(f"Actually I'll bring it back on {new:%d %B} at 10 am")  # the customer says it
        res = await s.tools.call("update_trip", {"dropoff_at": new.strftime("%Y-%m-%dT10:00")})
        assert res["invalidated"] and s.trip.status == "collecting" and s.trip.draft_booking_id is None
        assert "error" in await s.tools.call("configure_booking", {})
        assert "error" in await s.confirm()
    run(go())


def test_tools_run_writes_first_then_reads_in_parallel():
    async def go():
        s, ev = make_session(latency=0.2)
        await say(s, ev, "BMW from Munich Airport to Florence this friday back on sunday")
        names = [e["name"] for e in ev if e["type"] == "tool_result"]
        assert names[0] == "update_trip"
        reads = [n for n in names[1:4]]
        assert set(reads) == {"get_trip_context", "search_vehicles", "get_recommendations"}
        m = next(e for e in ev if e["type"] == "turn_done")["metrics"]
        assert m["first_speech_ms"] is not None and m["first_speech_ms"] < m["total_ms"]
    run(go())


def test_update_trip_starts_background_search():
    async def go():
        s, _ = make_session(latency=0.5)
        res = await s.tools.call("update_trip", {"pickup_location": "Munich Airport", "destination": "Florence",
                                                 "pickup_at": "2031-07-04T10:00", "dropoff_at": "2031-07-06T10:00"})
        assert set(res["working_on"]) == {"vehicle search", "weather and route"}
        assert any(not t.done() for t in s.tools._bg.values())  # already running before anyone asked
        out = await s.tools.call("search_vehicles", {})
        assert out["offers"]
    run(go())


# ---------------------------------------------------------------- barge-in / prefetch / errors
def test_barge_in_cancels_turn_and_keeps_history_valid():
    async def go():
        s, ev = make_session(latency=1.0)
        await s.start_turn("BMW from Munich Airport to Florence this friday back on sunday")
        await asyncio.sleep(0.9)  # mid tool-chain
        await s.start_turn("actually make it Monday")
        await s.wait_idle()
        for i, m in enumerate(s.history):
            if m["role"] == "assistant" and m.get("tool_calls"):
                ids = {c["id"] for c in m["tool_calls"]}
                following = {x.get("tool_call_id") for x in s.history[i + 1:i + 1 + len(ids)]}
                assert ids == following
        assert any(e["type"] == "turn_done" and e["turn_id"] == 2 for e in ev)
    run(go())


def test_interrupt_event_is_immediate_and_tagged():
    async def go():
        s, ev = make_session(latency=1.0)
        await s.start_turn("BMW from Munich Airport to Florence")
        await asyncio.sleep(0.05)
        await s.interrupt()
        interrupted = [e for e in ev if e["type"] == "interrupted"]
        assert interrupted
        assert interrupted[-1]["turn_id"] == s._turn_id
        assert interrupted[-1]["interruption_ms"] >= 0
    run(go())


def test_partial_prefetch_is_reused():
    async def go():
        s, _ = make_session(latency=0.2)
        assert s.on_partial("we're driving to Florence") == ["Florence"]
        await s.tools.call("update_trip", {"pickup_location": "Munich Airport", "destination": "Florence",
                                           "pickup_at": "2031-12-04T10:00", "dropoff_at": "2031-12-06T10:00"})
        before = s.context.prefetch_hits
        await s.tools.call("get_trip_context", {})
        assert s.context.prefetch_hits == before + 1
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
        assert any("Sorry" in t for t in spoken(ev))
        assert ev[-1]["type"] == "state" and ev[-1]["state"] == "listening"
    run(go())


def test_bad_tool_args_return_error_not_crash():
    async def go():
        s, _ = make_session()
        assert "error" in await s.tools.call("select_vehicle", {"wrong": 1})
        assert "error" in await s.tools.call("select_vehicle", {"offer_id": "made-up"})
        assert "error" in await s.tools.call("delete_everything", {})
        assert "error" in await s.tools.call("search_vehicles", {})  # nothing known yet
    run(go())


# ---------------------------------------------------------------- confirmation edge cases
def _ready_session(**kw):
    async def go():
        s, ev = make_session(**kw)
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        await say(s, ev, "yes")
        return s, ev
    return go


def test_confirm_rejects_a_different_total():
    async def go():
        s, _ = await _ready_session()()
        res = await s.confirm(agreed_total="1.00 EUR")
        assert "changed" in res["error"] and s.trip.status == "awaiting_confirmation"
    run(go())


def test_confirm_requires_explicit_required_terms():
    async def go():
        from app.sixt.base import Term

        s, _ = await _ready_session()()
        s.tools.summary.terms = [Term(consent_id="REQUIRED_TERMS", required=True)]

        rejected = await s.confirm(consent_ids=[])
        assert "REQUIRED_TERMS" in rejected["error"]
        assert s.trip.status == "awaiting_confirmation"
        assert not s.backend.confirm_calls

        accepted = await s.confirm(consent_ids=["REQUIRED_TERMS"])
        assert accepted["confirmation_number"]
        assert len(s.backend.confirm_calls) == 1
    run(go())


def test_concurrent_confirm_requests_only_confirm_once():
    async def go():
        s, _ = await _ready_session(latency=0.1)()
        first, second = await asyncio.gather(s.confirm(), s.confirm())
        assert first["confirmation_number"]
        assert "error" in second
        assert len(s.backend.confirm_calls) == 1
    run(go())


def test_changing_brand_after_summary_discards_old_booking():
    async def go():
        s, _ = await _ready_session()()
        s.tools.begin_turn("Actually, make it an Audi instead")
        result = await s.tools.call("update_trip", {"preferences": {"brands": ["Audi"]}})
        assert result["invalidated"]
        assert s.trip.status == "collecting"
        assert s.trip.draft_booking_id is None
        assert "error" in await s.confirm()
    run(go())


def test_stale_offer_cannot_be_selected_after_brand_preference_changes():
    async def go():
        s, _ = make_session()
        await s.tools.call("update_trip", {
            "pickup_location": "Munich Airport",
            "destination": "Florence",
            "pickup_at": "2099-12-05T10:00",
            "dropoff_at": "2099-12-07T18:00",
            "preferences": {"brands": ["BMW"]},
        })
        results = await s.tools.call("search_vehicles", {})
        stale_id = results["offers"][0]["offer_id"]
        await s.tools.call("update_trip", {"preferences": {"brands": ["Porsche"]}})

        selected = await s.tools.call("select_vehicle", {"offer_id": stale_id})
        assert "error" in selected
        assert s.trip.selected_offer_id is None
        assert s.tools.ranked["requires_brand_permission"]
        await s.tools.call("update_trip", {"preferences": {"brands": []}})
        broader = await s.tools.call("search_vehicles", {})
        assert broader["offers"]
        await s.close()
    run(go())


def test_confirm_falls_back_to_simulated_when_sixt_rejects():
    async def go():
        s, ev = await _ready_session()()
        s.backend.fail_confirm = "driver details missing"
        res = await s.confirm()
        assert res["simulated"] and res["confirmation_number"].startswith("SIM-")
        assert s.trip.reservation["simulated"] is True
        confirmed = next(e for e in ev if e["type"] == "confirmed")
        assert confirmed["simulated"]
    run(go())


def test_confirm_event_includes_reservation_source():
    async def go():
        s, ev = await _ready_session()()
        await s.confirm()
        confirmed = next(e for e in ev if e["type"] == "confirmed")
        assert confirmed["source"] == "mock"
    run(go())


def test_confirm_real_mode_surfaces_error():
    async def go():
        s, _ = await _ready_session(confirm_mode="real")()
        s.backend.fail_confirm = "station closed"
        res = await s.confirm()
        assert res["error"] == "station closed" and s.trip.status == "awaiting_confirmation"
    run(go())


def test_proactive_notifications_after_booking():
    async def go():
        s, ev = await _ready_session()()
        await s.confirm()
        n = await s.notify("day_before")
        assert "check-in" in n["speak"]
        n = await s.notify("flight_delayed")
        assert n["simulated"] and "move" in n["speak"].lower()
        n = await s.notify("arrived")
        assert s.trip.stage == "pickup" and "spot" in n["speak"] and n["data"]["assignment"]["simulated"]
        n = await s.notify("return_eve")
        assert "leave around" in n["speak"]
        assert any(e["type"] == "speech" and e["kind"] == "notification" for e in ev)
        assert len(s.notifications) == 4
    run(go())


def test_tts_normalization_for_device_voices():
    from app.speech import for_tts
    assert for_tts("The total is 82.81 EUR.") == "The total is 82 euros 81."
    assert for_tts("Total 75,00 €") == "Total 75 euros"
    assert for_tts("€13 more") == "13 euros more"
    assert for_tts("689 km, 7.5 h, 1370 m") == "689 kilometres, 7.5 hours, 1370 metres"
    assert for_tts("Unlimited km") == "Unlimited kilometres"
    assert for_tts("Reservation 9447712782.") == "Reservation 9 4 4 7 7 1 2 7 8 2."


def test_chunker_never_splits_a_streaming_price():
    c = SpeechChunker()
    out = []
    for tok in ["The total is 82", ".", "81 EUR", " with unlimited km. ", "Tap Confirm."]:
        out += c.feed(tok)
    assert out == ["The total is 82 euros 81 with unlimited kilometres."] and c.flush() == "Tap Confirm."


def test_chunker_bounds_a_long_punctuation_free_tts_response():
    c = SpeechChunker(max_chars=100)
    words = " ".join(["comfortable"] * 40)
    chunks = c.feed(words)
    tail = c.flush()
    assert len(chunks) >= 3
    assert all(len(chunk) <= 101 for chunk in chunks)
    assert " ".join(chunks + [tail]) == words
