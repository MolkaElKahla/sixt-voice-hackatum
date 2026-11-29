"""Regression tests for the voice failures seen before the demo (tests A-G + turn merging).

The LLM here is a programmable fake that MISBEHAVES on purpose (invents a pickup place, re-asks known
facts, repeats tool calls...). What is tested is the deterministic code around it: grounding, slot
provenance, turn identity, dedupe, interruption and language handling. The same conversations are run
against the real gateway model by scripts/voice_regression.py.
"""
import asyncio
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.grounding import date_cues, known_slot_question
from app.llm import LLMEvent
from app.prompt import booking_state_block
from app.speech import detect_language
from helpers import make_session, run, spoken


class StepLLM:
    """Plays one scripted step per LLM call. A step is {"text": ..., "tools": [(name, args), ...]}
    or a callable(messages) -> step. Records every call so tests can count LLM executions."""

    def __init__(self, steps, delay=0.0):
        self.steps = list(steps)
        self.calls: list[list[dict]] = []
        self.delay = delay

    async def stream(self, messages, tools, model=None):
        self.calls.append(messages)
        step = self.steps.pop(0) if self.steps else {"text": "Okay."}
        if callable(step):
            step = step(messages)
        for chunk in re.findall(r"\S+\s*", step.get("text", "")):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield LLMEvent("text", text=chunk)
        if step.get("tools"):
            yield LLMEvent("tool_calls", tool_calls=[
                {"id": f"c{len(self.calls)}_{i}", "name": n, "arguments": json.dumps(a)}
                for i, (n, a) in enumerate(step["tools"])])


def session(steps, delay=0.0):
    llm = StepLLM(steps, delay)
    s, ev = make_session(llm=llm, ack_after_ms=0)
    return s, ev, llm


async def turn(s, ev, text, **kw):
    ev.clear()
    await s.start_turn(text, **kw)
    await s.wait_idle()
    return spoken(ev)


def today():
    return datetime.now(ZoneInfo("Europe/Berlin")).date()


def coming(weekday: int, skip_today=False):
    d = today()
    delta = (weekday - d.weekday()) % 7
    if delta == 0 and skip_today:
        delta = 7
    return d + timedelta(days=delta)


def last_user_message(llm):
    return [m for m in llm.calls[-1] if m.get("role") == "user"][-1]["content"]


# ---------------------------------------------------------------- TEST A: complete information
def test_A_complete_information_is_remembered_and_nothing_is_invented():
    fri = coming(4).strftime("%Y-%m-%d")

    async def go():
        s, ev, llm = session([
            {"text": "Got it. ", "tools": [("update_trip", {
                "preferences": {"brands": ["BMW"]}, "passengers": 2, "destination": "Italy",
                "travellers": {"pets": ["dog"]},
                # hallucinations a real model produced: a pickup place and dates nobody said
                "pickup_location": "Munich Airport", "pickup_at": f"{fri}T10:00", "dropoff_at": f"{fri}T18:00",
            })]},
            {"text": "A BMW for the two of you and your dog. How many people are travelling? "
                     "Where would you like to pick it up?"},
        ])
        said = await turn(s, ev, "I need a BMW for two people, travelling to Italy with my dog.")
        t = s.trip
        assert t.preferences.brands == ["BMW"] and t.party_size() == 2
        assert t.destination == "Italy" and t.travellers.pets == ["dog"]
        for slot in ("brands", "passengers", "destination", "pets"):
            assert t.slot_meta[slot]["status"] == "user_provided", slot
        # never invented
        assert t.pickup_location is None and t.pickup_at is None and t.dropoff_at is None
        result = next(e for e in ev if e["type"] == "tool_result" and e["name"] == "update_trip")["result"]
        assert {r["field"] for r in result["rejected"]} == {"pickup_location", "pickup_at", "dropoff_at"}
        # the re-asked passenger question is never spoken; the genuinely missing one is
        joined = " ".join(said).lower()
        assert "how many" not in joined
        assert "where would you like to pick it up" in joined
        assert any(e["type"] == "guard" and e["guard"] == "known_slot_question" for e in ev)
        # and the prompt tells the model exactly what is known and what is missing
        block = booking_state_block(t)
        assert "brand: BMW" in block and "number of people: 2" in block and "pets: dog" in block
        assert "STILL UNKNOWN - needed before searching: pickup place, pickup date and time, return date and time" in block
    run(go())


# ---------------------------------------------------------------- TEST B: no repeated questions
def test_B_answered_question_is_never_asked_again():
    async def go():
        s, ev, llm = session([
            {"text": "A BMW, sure. ", "tools": [("update_trip", {"preferences": {"brands": ["BMW"]}})]},
            {"text": "How many people are travelling?"},
            {"text": "Two of you, perfect. ", "tools": [("update_trip", {"passengers": 2})]},
            {"text": "And how many passengers will there be?"},          # the bug: asks again
            {"text": "Where would you like to pick it up?"},              # the guard's repair step
        ])
        said1 = await turn(s, ev, "I need a BMW.")
        assert any("how many people" in x.lower() for x in said1)  # legitimate the first time
        said2 = await turn(s, ev, "Two.")
        assert s.trip.party_size() == 2 and s.trip.slot_meta["passengers"]["status"] == "user_provided"
        joined = " ".join(said2).lower()
        assert "how many" not in joined, said2
        assert "where would you like to pick it up" in joined  # replaced by the genuinely missing question
        # history only contains what was actually said
        last = [m for m in s.history if m.get("role") == "assistant"][-1]["content"]
        assert "how many passengers" not in last.lower()
    run(go())


# ---------------------------------------------------------------- TEST C: correction
def test_C_correction_replaces_the_value_everywhere():
    fri, sun = coming(4, skip_today=True), coming(4, skip_today=True) + timedelta(days=2)

    async def go():
        s, ev, llm = session([
            {"text": "Munich it is. ", "tools": [("update_trip", {
                "pickup_location": "Munich", "pickup_at": f"{fri}T10:00", "dropoff_at": f"{sun}T10:00"})]},
            {"text": "Let me look. ", "tools": [("search_vehicles", {})]},
            {"text": "I found a few cars in Munich."},
            {"text": "Frankfurt then. ", "tools": [("update_trip", {"pickup_location": "Frankfurt"})]},
            {"text": "", "tools": [("search_vehicles", {})]},
            {"text": "Here is what Frankfurt has."},
            # later the model "remembers" the old value although the customer never went back to it
            {"text": "", "tools": [("update_trip", {"pickup_location": "Munich"})]},
            {"text": "Okay."},
        ])
        await turn(s, ev, "Pickup in Munich on Friday at 10, back Sunday at 10.")
        assert "Munich" in s.tools.station.title
        old_search_ids = [m["tool_call_id"] for m in s.history if m.get("name") == "search_vehicles"]

        await turn(s, ev, "Actually, pickup in Frankfurt.")
        assert s.trip.pickup_location == "Frankfurt"
        assert "Frankfurt" in s.tools.station.title  # the search really ran for the new branch
        offers = [e for e in ev if e["type"] == "offers"][-1]
        assert "Frankfurt" in offers["station"]["title"]
        # what the model sees: the Munich results are void, the Frankfurt ones are live
        msgs = s._messages("sys")
        old = [m for m in msgs if m.get("tool_call_id") in old_search_ids]
        assert old and all("superseded" in m["content"] for m in old)
        new = [m for m in msgs if m.get("name") == "search_vehicles" and m["tool_call_id"] not in old_search_ids]
        assert new and "superseded" not in new[-1]["content"] and "Frankfurt" in new[-1]["content"]

        await turn(s, ev, "Sounds good.")
        assert s.trip.pickup_location == "Frankfurt"  # the stale value cannot come back by itself
        assert any(e["type"] == "guard" and "pickup_location" in e.get("detail", "") for e in ev)
    run(go())


# ---------------------------------------------------------------- TEST D: ambiguous date
def test_D_next_friday_is_clarified_not_invented():
    nf = coming(4, skip_today=True)

    async def go():
        s, ev, llm = session([
            {"text": "", "tools": [("update_trip", {"pickup_at": f"{nf}T10:00"})]},
            {"text": "Do you mean this coming Friday or the one after?"},
            {"text": "", "tools": [("update_trip", {"pickup_at": f"{nf + timedelta(days=1)}T10:00"})]},  # wrong weekday
            {"text": "Okay."},
        ])
        await turn(s, ev, "I need a car next Friday.")
        meta = s.trip.slot_meta["pickup_at"]
        assert meta["ambiguous"] and meta["status"] == "inferred"
        assert "pickup_at" in s.trip.missing()  # blocks the search until clarified
        assert "error" in await s.tools.call("search_vehicles", {})
        assert "UNCLEAR" in booking_state_block(s.trip) and "next friday" in booking_state_block(s.trip).lower()

        await turn(s, ev, "Hmm, Friday.")
        assert s.trip.pickup_at.startswith(str(nf))  # the model's Saturday for "Friday" is corrected to the Friday
        res = next(e for e in ev if e["type"] == "tool_result")["result"]
        assert res["corrected"]["pickup_at"].startswith(str(nf))

    run(go())


def test_D_weekday_slip_is_corrected_and_far_off_dates_rejected():
    fri = coming(4)

    async def go():
        s, ev, llm = session([
            # seen live: gpt-5-mini wrote Thursday/Saturday for "this Friday ... Sunday"
            {"text": "", "tools": [("update_trip", {"pickup_location": "Frankfurt",
                                                    "pickup_at": f"{fri - timedelta(days=1)}T10:00",
                                                    "dropoff_at": f"{fri + timedelta(days=1)}T18:00"})]},
            {"text": "Okay."},
            {"text": "", "tools": [("update_trip", {"dropoff_at": f"{fri + timedelta(days=20)}T18:00"})]},
            {"text": "Okay."},
        ])
        await turn(s, ev, "Pickup in Frankfurt this Friday at 10 am until Sunday at 6 pm.")
        assert s.trip.pickup_at == f"{fri}T10:00" and s.trip.dropoff_at == f"{fri + timedelta(days=2)}T18:00"
        assert s.trip.slot_meta["pickup_at"]["status"] == "user_provided"
        await turn(s, ev, "Okay, and keep Sunday.")
        assert s.trip.dropoff_at == f"{fri + timedelta(days=2)}T18:00"  # 20 days off: not a slip, rejected
    run(go())


def test_D_unclear_date_is_flagged_from_the_customers_words_even_if_not_recorded():
    async def go():
        s, ev, llm = session([{"text": "Where would you like to pick it up?"}])
        await turn(s, ev, "I need a car next Friday.")
        assert "UNCLEAR" in llm.calls[0][0]["content"] and "next friday" in llm.calls[0][0]["content"].lower()
    run(go())


def test_D_dates_nobody_said_are_rejected_and_explicit_ones_resolve():
    c = date_cues("I need a car", today())
    assert not c.any
    c = date_cues("pick it up on the 11th of December at 9 am", today())
    assert c.has_time and any(d.day == 11 and d.month == 12 for d in c.resolved)
    c = date_cues("next Friday", today())
    assert c.ambiguous and len(c.candidates) == 2

    async def go():
        s, ev, llm = session([
            {"text": "", "tools": [("update_trip", {"pickup_at": f"{coming(4, True)}T10:00"})]},
            {"text": "When would you like to pick it up?"},
        ])
        await turn(s, ev, "I need a car.")
        assert s.trip.pickup_at is None
    run(go())


# ---------------------------------------------------------------- TEST E: interruption
def test_E_interruption_stops_old_answer_and_captures_the_correction():
    async def go():
        s, ev, llm = session([
            {"text": "Here are three great options. The first one is a lovely BMW sedan with plenty of room. "
                     "The second one is an estate. The third one is a convertible for sunny days."},
            {"text": "Automatic, noted. ", "tools": [("update_trip", {"transmission": "automatic"})]},
            {"text": "I'll only show automatics."},
        ], delay=0.02)
        ev.clear()
        old_turn = await s.start_turn("What do you have?")
        for _ in range(200):  # the assistant is mid-answer: at least one sentence out, more to come
            if any(e["type"] == "speech" and e["turn_id"] == old_turn for e in ev):
                break
            await asyncio.sleep(0.01)
        await s.handle_message({"type": "interrupt"})
        n_old = len([e for e in ev if e["type"] == "speech" and e["turn_id"] == old_turn])
        await s.start_turn("Wait, I want an automatic.")
        await s.wait_idle()
        assert any(e["type"] == "interrupted" and e["turn_id"] == old_turn for e in ev)
        # nothing of the old answer is emitted after the interruption
        assert len([e for e in ev if e["type"] == "speech" and e["turn_id"] == old_turn]) == n_old
        assert s.trip.transmission == "automatic" and s.trip.slot_meta["transmission"]["status"] == "user_provided"
        cut = [m for m in s.history if m.get("role") == "assistant" and "[interrupted by user]" in (m.get("content") or "")]
        assert cut, "the cut-off answer is recorded as interrupted"
        assert "third one" not in cut[0]["content"]
    run(go())


# ---------------------------------------------------------------- TEST F: language
def test_F_language_is_kept_per_conversation():
    assert detect_language("Pickup at München Flughafen please", "en") == "en"   # place names don't switch
    assert detect_language("Hallo", "en") == "en"                                 # STT's spelling of hello
    assert detect_language("Ich brauche ein Auto für das Wochenende", "en") == "de"
    assert detect_language("BMW", "de") == "de" and detect_language("Okay", "de") == "de"
    assert detect_language("Je voudrais une voiture pour demain", "en") == "fr"
    assert detect_language("Oui", "fr") == "fr" and detect_language("BMW, deux personnes", "fr") == "fr"
    assert detect_language("Please continue in English", "de") == "en"            # explicit switch

    async def go():
        for lang, lines in {
            "en": ["I need a car tomorrow.", "Munich Airport.", "Hallo, yes."],
            "de": ["Ich brauche morgen ein Auto.", "Flughafen München.", "Ja, genau."],
            "fr": ["Je voudrais une voiture pour demain.", "Aéroport de Munich.", "Oui."],
        }.items():
            s, ev, llm = session([{"text": "Ok."}] * 10)
            await s.handle_message({"type": "hello", "conversation_language": lang if lang != "en" else None})
            for line in lines:
                await turn(s, ev, line)
                assert s.conversation_language == lang, (lang, line)
                sys_prompt = llm.calls[-1][0]["content"]
                name = {"en": "English", "de": "German", "fr": "French"}[lang]
                assert f"reply ONLY in {name}" in sys_prompt
                assert all(e.get("conversation_language") == lang for e in ev if e["type"] == "speech")
            # a reconnect (hello from a client with a stale stored language) must not reset it
            await s.handle_message({"type": "hello", "conversation_language": "en" if lang != "en" else "de"})
            assert s.conversation_language == lang
    run(go())


# ---------------------------------------------------------------- TEST G: duplicate prevention
def test_G_same_final_transcript_and_replayed_event_make_one_turn():
    async def go():
        s, ev, llm = session([{"text": "Where would you like to pick it up?"}, {"text": "SECOND ANSWER"}])
        ev.clear()
        msg = {"type": "user_text", "text": "I need a BMW.", "client_turn_id": "c1"}
        await s.handle_message(msg)
        await s.handle_message(dict(msg))                                   # replayed event
        await s.handle_message({**msg, "client_turn_id": "c2"})             # same final re-committed by STT
        await s.wait_idle()
        assert len(llm.calls) == 1                                          # one LLM execution
        assert len([e for e in ev if e["type"] == "turn_started"]) == 1     # one user turn
        assert spoken(ev) == ["Where would you like to pick it up?"]        # one spoken response
        assert len([m for m in s.history if m.get("role") == "user"]) == 1
        assert sum(e["type"] == "duplicate_turn" for e in ev) == 2
    run(go())


def test_G_duplicate_tool_calls_run_once():
    async def go():
        s, ev, llm = session([
            {"text": "", "tools": [("update_trip", {"preferences": {"brands": ["BMW"]}}),
                                   ("update_trip", {"preferences": {"brands": ["BMW"]}})]},
            {"text": "", "tools": [("update_trip", {"preferences": {"brands": ["BMW"]}})]},
            {"text": "A BMW it is."},
        ])
        await turn(s, ev, "I want a BMW")
        assert len([e for e in ev if e["type"] == "tool_call"]) == 1
        assert spoken(ev) == ["A BMW it is."]
    run(go())


def test_noise_transcripts_never_reach_the_llm():
    async def go():
        s, ev, llm = session([{"text": "Hi"}])
        for noise in ["", "...", "uh", "Hmm.", "Thank you.", "um uh"]:
            await s.handle_message({"type": "user_text", "text": noise})
        await s.wait_idle()
        assert llm.calls == [] and not s.history
        assert any(e["type"] == "transcript_ignored" for e in ev)
    run(go())


# ---------------------------------------------------------------- split utterance (pause mid-sentence)
def test_a_pause_mid_sentence_is_one_turn_not_two():
    async def go():
        s, ev, llm = session([
            {"text": "This answer is for the first fragment only and should never finish."},
            {"text": "Got it, a BMW for two. Where would you like to pick it up?"},
        ], delay=0.05)
        ev.clear()
        await s.start_turn("I need a BMW")
        await asyncio.sleep(0.02)  # VAD committed early; the model has not said anything yet
        await s.start_turn("for two people.")
        await s.wait_idle()
        users = [m["content"] for m in s.history if m.get("role") == "user"]
        assert users == ["I need a BMW for two people."]
        assert last_user_message(llm) == "I need a BMW for two people."
        started = [e for e in ev if e["type"] == "turn_started"]
        assert started[-1]["merged_from"] == started[0]["turn_id"]
        assert not any("first fragment" in x for x in spoken(ev))
    run(go())


def test_a_new_utterance_after_a_real_answer_is_a_new_turn():
    async def go():
        s, ev, llm = session([{"text": "Where would you like to pick it up?"}, {"text": "Munich, lovely."}])
        await turn(s, ev, "I need a BMW.")
        await turn(s, ev, "Munich.")
        users = [m["content"] for m in s.history if m.get("role") == "user"]
        assert users == ["I need a BMW.", "Munich."]
    run(go())


# ---------------------------------------------------------------- system speech gets its own turn
def test_confirmation_speech_has_its_own_turn_and_seq():
    from helpers import DEMO_1, DEMO_2, say

    async def go():
        s, ev = make_session()
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        await say(s, ev, "yes")
        last_user_turn = s._turn_id
        ev.clear()
        await s.confirm()
        started = [e for e in ev if e["type"] == "turn_started"]
        speech = [e for e in ev if e["type"] == "speech"]
        assert started and started[0]["origin"] == "system" and started[0]["turn_id"] == last_user_turn + 1
        assert speech and speech[0]["turn_id"] == started[0]["turn_id"] and speech[0]["seq"] == 0
    run(go())


def test_events_carry_an_epoch_so_clients_reset_after_a_restart():
    async def go():
        s, ev, llm = session([{"text": "Hi."}])
        await s.handle_message({"type": "hello"})
        assert ev[-1]["epoch"] == s.epoch and ev[-1]["eid"] == 1
    run(go())


def test_known_slot_question_detector():
    from app.models import TripState
    t = TripState(passengers=2, pickup_location="Munich")
    t.travellers.adults = 2
    assert known_slot_question("How many people are travelling?", t) == "passengers"
    assert known_slot_question("Wie viele Personen reisen mit?", t) == "passengers"
    assert known_slot_question("Où souhaitez-vous prendre la voiture ?", t) == "pickup_location"
    assert known_slot_question("When would you like to pick it up?", t) is None   # genuinely unknown
    assert known_slot_question("How many people are travelling.", t) is None      # not a question
