"""The concierge's character: natural voice, no repetition, honest journey moments, consent everywhere."""
import asyncio
import json
import re
from datetime import date

import pytest

from app.live_voice import NOTHING_TO_ADD, live_instructions, run_sixt_turn
from app.llm import LLMEvent, ScriptedLLM
from app.models import TripState
from app.prompt import DEFAULT_PROFILE, already_told_block, build_system_prompt
from app.speech import (
    QUESTION_OPENER_POOL,
    is_echo,
    opener_messages,
    opener_wanted,
    question_opener,
    safe_opener,
)
from helpers import DEMO_1, DEMO_2, make_session, run, say

STOCK = ["Perfect.", "Great.", "Absolutely!", "Of course.", "Got it.", "Sure thing.", "Okay.", "No problem.",
         "Sounds good.", "Certainly.", "Parfait.", "Bien sûr.", "D'accord.", "Natürlich.", "Alles klar.", "Perfekt."]


# --------------------------------------------------------------------------- the fast acknowledgment
@pytest.mark.parametrize("stock", STOCK)
def test_fast_opener_never_speaks_a_stock_acknowledgment(stock):
    assert safe_opener(stock) is None
    assert safe_opener(stock + " Let's get that ready.") is None


def test_fast_opener_can_stay_silent_and_never_repeats_itself():
    assert safe_opener("NONE") is None and safe_opener("none.") is None
    assert safe_opener("Sicily, nice.") == "Sicily, nice."
    assert safe_opener("Sicily, nice.", ["sicily nice"]) is None  # same reaction twice in a row is scripted


def test_fast_opener_does_not_react_to_every_turn():
    assert not opener_wanted("yes please", 3, None)           # short answers get no opener
    assert not opener_wanted("Friday at ten", 2, None)
    plans = "I'm going to Sicily with my boyfriend next month"
    assert opener_wanted(plans, 1, None)
    assert not opener_wanted(plans, 2, 1)                     # never two turns in a row
    assert opener_wanted(plans, 3, 1)


def test_fast_opener_prompt_forbids_recaps_and_stock_words_and_sees_earlier_reactions():
    msgs = opener_messages("", "I'm going to Sicily with my boyfriend", "de", ["Sicily, nice."])
    system, user = msgs[0]["content"], msgs[1]["content"]
    assert "NONE" in system and "Never repeat their details" in system and "German" in system
    assert "Sicily, nice." in user and "do not reuse" in user


def test_question_bridge_rotates_and_stays_in_language():
    for lang, pool in QUESTION_OPENER_POOL.items():
        assert len(pool) >= 3 and question_opener(lang, 0) != question_opener(lang, 1)
    assert question_opener("de", 0) == "Einen Moment, ich schaue nach."


def test_two_turns_in_a_row_do_not_both_start_with_the_fast_opener():
    class Fast(ScriptedLLM):
        def __init__(self):
            super().__init__(latency=0.6)
            self.opener_calls = 0

        async def stream(self, messages, tools, model=None):
            if model == "fast":
                self.opener_calls += 1
                yield LLMEvent("text", text=["Ah, nice.", "Ha, fair enough."][self.opener_calls % 2])
                return
            async for ev in super().stream(messages, tools):
                yield ev

    async def go():
        llm = Fast()
        s, ev = make_session(llm=llm, latency=0.0)
        s.opener_model = "fast"
        await say(s, ev, DEMO_1)
        first = [e for e in ev if e["type"] == "speech" and e.get("opener")]
        await say(s, ev, DEMO_2)
        second = [e for e in ev if e["type"] == "speech" and e.get("opener")]
        assert len(first) == 1 and not second
        assert llm.opener_calls == 1  # the fast model was not even asked the second time
    run(go())


# --------------------------------------------------------------------------- no recaps, no repeats
def test_echo_detector_catches_lists_but_not_answers_questions_or_results():
    user = "I'm going to Italy next weekend with my boyfriend and my dog. I only drive BMW, something comfortable."
    assert is_echo("Nice. Italy, boyfriend, dog, and a BMW-only rule.", user)
    assert not is_echo("Italy sounds like a proper trip, and a roomy BMW is the right call.", user)
    assert not is_echo("Which weekend do you mean, Dec 4 or Dec 11?", user)
    assert not is_echo("The BMW 520 Touring is 75.98 euros for the weekend.", user)
    assert not is_echo("Italy and a dog.", "yes")  # short customer messages are never echoed back as 'recaps'


def test_a_recap_sentence_is_dropped_before_it_is_spoken():
    class Recapper(ScriptedLLM):
        async def stream(self, messages, tools, model=None):
            if not any(m.get("role") == "tool" for m in messages):
                yield LLMEvent("text", text="Nice, Italy, boyfriend, dog, and a BMW-only rule. ")
            async for ev in super().stream(messages, tools):
                yield ev

    async def go():
        s, ev = make_session(llm=Recapper(0.0))
        said = await say(s, ev, DEMO_1)
        assert not any("BMW-only rule" in x for x in said)
        assert any(e["type"] == "guard" and e.get("guard") == "echo" for e in ev)
        assert said  # the useful part of the reply is still spoken
    run(go())


def test_prompt_remembers_what_was_said_and_what_was_declined():
    trip = TripState()
    trip.rejected_recommendations.append("convertible_upgrade")
    p = build_system_prompt(trip, DEFAULT_PROFILE, {}, "Europe/Berlin",
                            recent_said=["The BMW 520 Touring looks best.", "Snow is forecast on the Brenner."])
    assert "ALREADY TOLD" in p and "The BMW 520 Touring looks best." in p and "Snow is forecast on the Brenner." in p
    assert "convertible_upgrade" in p
    assert "Do not repeat a recommendation" in p and "never bring back anything declined" in p
    assert already_told_block([]) == "[] (nothing yet)"
    assert len(json.loads(already_told_block([f"s{i}" for i in range(20)]))) == 6


def test_recent_speech_flows_into_the_next_prompt():
    class Spy(ScriptedLLM):
        prompts: list = []

        async def stream(self, messages, tools, model=None):
            Spy.prompts.append(messages[0]["content"])
            async for ev in super().stream(messages, tools):
                yield ev

    async def go():
        Spy.prompts = []
        s, ev = make_session(llm=Spy(0.0))
        said = await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        assert said and any(said[0][:40] in p for p in Spy.prompts[1:])
    run(go())


def test_persona_encourages_specific_trip_curiosity_without_interrogating():
    p = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin")
    assert "Be a person first, an assistant second" in p
    assert "Questions are for understanding, not for filling fields" in p
    assert "At most ONE per reply" in p and "plenty of replies need none" in p
    assert "do not demand them the moment someone says something personal" in p
    assert "PACING:" in p


def test_persona_forbids_stock_openers_recaps_pushiness_and_invented_facts():
    p = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin")
    for must in ("do not lean on stock openers", "do not repeat their sentence back", "No pressure, no urgency, no scarcity",
                 "once", "mention calendar events only if they were actually shared",
                 "simulated", "Never invent availability, prices, bookings, route or weather results",
                 "You never confirm or cancel a booking yourself",
                 "ALSO call get_recommendations", "Never invent or assume a fact",
                 "Do not call a business tool because someone said something personal",
                 "Never ask for card numbers"):
        assert must in p, must


def test_prompt_is_organised_in_the_nine_sections_without_old_micro_rules():
    p = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin")
    order = ["1. WHO YOU ARE", "2. HOW YOU TALK", "3. WHAT YOU REMEMBER", "4. BOOKING ACCURACY", "5. RECOMMENDATIONS",
             "6. WHEN TO USE TOOLS", "7. CUSTOMER CONTROL", "8. LANGUAGE", "9. LOOKING AFTER THE JOURNEY"]
    pos = [p.index(h) for h in order]
    assert pos == sorted(pos)
    assert "STRICT" not in p and p.count("NEVER") <= 1  # character first, not a wall of prohibitions


def test_pacing_lets_a_chatty_customer_breathe_and_notices_a_run_of_booking_questions():
    from app.prompt import asks_booking_detail, conversation_pacing

    trip = TripState()
    h = [{"role": "user", "content": "I'm going to Sicily with my boyfriend."}]
    p = conversation_pacing(h, trip)
    assert "telling you about their trip" in p and "do NOT ask for" in p     # chatty: no form question yet
    h += [{"role": "assistant", "content": "Sicily, lovely. Where will you pick up the car?"},
          {"role": "user", "content": "We want to explore the coast."}]
    assert "you asked for a booking detail last time" in conversation_pacing(h, trip)
    h += [{"role": "assistant", "content": "A coastal loop, nice. Which airport are you flying into?"},
          {"role": "user", "content": "We love BMWs."}]
    assert "your last 2 replies" in conversation_pacing(h, trip)
    assert asks_booking_detail("Sounds like a plan. When do you want to leave?")
    assert not asks_booking_detail("Do you prefer something sporty or comfortable?")
    # after a few friendly exchanges with a good reply history, bridge naturally
    calm = [{"role": "user", "content": "Sicily with my boyfriend"}, {"role": "assistant", "content": "Coast or inland?"},
            {"role": "user", "content": "the coast"}, {"role": "assistant", "content": "A loop then, lovely."},
            {"role": "user", "content": "we like BMWs"}, {"role": "assistant", "content": "Sporty or comfortable?"},
            {"role": "user", "content": "comfortable"}, {"role": "assistant", "content": "Lovely, a relaxed cruiser then."},
            {"role": "user", "content": "yes exactly"}]
    assert "bridge to it naturally" in conversation_pacing(calm, TripState())
    # a customer who asks for a rental is not held back
    rent = [{"role": "user", "content": "I need a car for two people next weekend."}]
    assert "asking for a car" in conversation_pacing(rent, TripState())
    trip.pickup_location, trip.pickup_at, trip.dropoff_at = "Munich", "2026-12-04T10:00", "2026-12-06T18:00"
    assert "known" in conversation_pacing(h, trip)


def test_plural_brand_names_are_grounded():
    from app.grounding import Evidence, filter_update

    ev = Evidence(current="We both love BMWs and prefer automatic cars.", earlier=[])
    accepted, rejected, _ = filter_update({"preferences": {"brands": ["BMW"]}}, TripState(), ev)
    assert accepted["preferences"]["brands"] == ["BMW"] and not rejected
    ev = Evidence(current="We love Audis", earlier=[])
    accepted, _, _ = filter_update({"preferences": {"brands": ["Audi"]}}, TripState(), ev)
    assert accepted["preferences"]["brands"] == ["Audi"]
    ev = Evidence(current="We want a nice car", earlier=[])
    accepted, rejected, _ = filter_update({"preferences": {"brands": ["BMW"]}}, TripState(), ev)
    assert not accepted.get("preferences") and rejected  # still never invented


def test_a_question_is_spoken_last_so_the_facts_after_it_are_not_thrown_away():
    class QuestionFirst(ScriptedLLM):
        async def stream(self, messages, tools, model=None):
            yield LLMEvent("text", text="Which BMW do you mean? The X3 is the roomier one. The Cabrio is the fun one.")

    async def go():
        s, ev = make_session(llm=QuestionFirst(0.0))
        said = await say(s, ev, "Actually, let's take the BMW instead.")
        assert said[-1].endswith("?") and len(said) == 3, said
        assert "X3" in said[0] and "Cabrio" in said[1]
        assert not any(e["type"] == "guard" and e.get("guard") == "after_question" for e in ev)
    run(go())


def test_a_second_question_in_one_reply_is_still_dropped():
    class TwoQuestions(ScriptedLLM):
        async def stream(self, messages, tools, model=None):
            yield LLMEvent("text", text="Coast or inland? And sporty or comfortable?")

    async def go():
        s, ev = make_session(llm=TwoQuestions(0.0))
        said = await say(s, ev, "We are driving around Sicily.")
        assert sum("?" in x for x in said) == 1
        assert any(e["type"] == "guard" and e.get("guard") == "one_question" for e in ev)
    run(go())


def test_persona_keeps_the_language_contract():
    de = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin", conversation_language="de")
    assert "Speak in German (de)" in de and "reply ONLY in German" in de and "Sie" in de
    fr = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin", conversation_language="fr")
    assert "reply ONLY in French" in fr
    en = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin")
    assert "reply ONLY in English" in en


def test_opener_rule_is_swapped_in_only_when_a_reaction_was_already_spoken():
    with_opener = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin", opener=True)
    without = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin", opener=False)
    assert "ALREADY been spoken" in with_opener and "ALREADY been spoken" not in without
    assert "WHEN YOU LOOK SOMETHING UP" in without


# --------------------------------------------------------------------------- dates and filler
def test_ambiguous_weekend_offers_ranges_never_today_or_odd_single_days():
    from app.grounding import date_options, unclear_date_hint

    hint = unclear_date_hint(["Italy next weekend"], date(2026, 11, 29))  # a Sunday
    assert "Fri 04 Dec to Mon 07 Dec" in hint and "29 Nov" not in hint and "30 Nov" not in hint
    assert date_options(set(), "next friday", date(2026, 11, 25)) == "a specific day"


def test_at_most_one_filler_per_turn_unless_there_is_a_long_silence():
    async def go():
        s, ev = make_session(llm=ScriptedLLM(latency=2.0), latency=0.0, ack_after_ms=300)
        await say(s, ev, DEMO_1)
        assert len([e for e in ev if e["type"] == "speech" and e["kind"] == "filler"]) == 0
    run(go())


# --------------------------------------------------------------------------- GPT-Live layer
def test_live_voice_has_a_persona_and_no_scripted_filler():
    t = live_instructions("en")
    assert "VOICE of Hey SIXT" in t and "only author of what is said" in t
    assert "Say nothing at all before calling ask_sixt" in t
    assert "exactly once" in t and "Keep every fact, number, name and price exactly as written" in t
    assert "NEVER confirm, pay or cancel" in t
    assert NOTHING_TO_ADD in t
    assert "Okay." not in t
    assert "German" in live_instructions("de") and "French" in live_instructions("fr")


def test_live_turn_with_nothing_to_say_never_invents_an_okay():
    class Silent:
        def subscribe(self, fn): pass
        def unsubscribe(self, fn): pass
        async def start_turn(self, text): pass
        async def wait_idle(self): pass
    assert asyncio.run(run_sixt_turn(Silent(), "hm")) == NOTHING_TO_ADD


# --------------------------------------------------------------------------- recommendations are grounded
def test_convertible_is_suggested_only_with_sunny_weather_evidence():
    async def go():
        recs = {}
        for wx in ("sunny", "snow"):
            s, ev = make_session(override=wx)
            await say(s, ev, DEMO_1)
            await say(s, ev, DEMO_2)
            r = next(e for e in reversed(ev) if e["type"] == "recommendations")["recommendations"]
            recs[wx] = {x["id"]: x for x in r}
        assert "convertible_upgrade" in recs["sunny"] and "convertible_upgrade" not in recs["snow"]
        conv = recs["sunny"]["convertible_upgrade"]
        assert conv["requires_consent"] and conv["cost_delta"] is not None  # priced, optional
        assert conv["evidence"] and conv["context"]
        assert "winter_equipment" in recs["snow"]  # snow brings the safety suggestion instead
    run(go())


def test_declined_suggestions_do_not_come_back():
    async def go():
        s, ev = make_session(override="sunny")
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        assert any(r["id"] == "convertible_upgrade" for e in ev if e["type"] == "recommendations" for r in e["recommendations"])
        await s.set_recommendation("convertible_upgrade", False)
        assert "convertible_upgrade" in s.trip.rejected_recommendations
        ev.clear()
        s.tools.begin_turn("what else would you suggest", [], "")
        await s.tools.call("get_recommendations", {})
        again = [r["id"] for e in s.tools.drain_ui() if e["type"] == "recommendations" for r in e["recommendations"]]
        assert again and "convertible_upgrade" not in again
    run(go())


# --------------------------------------------------------------------------- the journey continues, honestly
def _confirmed():
    async def go():
        s, ev = make_session()
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        await say(s, ev, "yes")
        await s.confirm()
        return s, ev
    return go


def test_flight_delay_is_labelled_simulated_and_changes_nothing_on_its_own():
    async def go():
        s, ev = await _confirmed()()
        before = s.trip.pickup_at
        n = await s.notify("flight_delayed")
        assert n["simulated"] and "simulated" in n["speak"].lower()
        assert "Nothing changes unless you say yes" in n["speak"]
        assert s.trip.pickup_at == before and s.trip.status == "confirmed"
        assert any(a["id"] == "shift_pickup" for a in n["actions"])
    run(go())


def test_pickup_moves_only_with_a_yes_to_the_exact_proposed_time_and_stays_labelled_simulated():
    async def go():
        s, ev = await _confirmed()()
        n = await s.notify("flight_delayed")
        proposed = next(a["pickup_at"] for a in n["actions"] if a["id"] == "shift_pickup")
        before = s.trip.pickup_at

        s.tools.begin_turn("Hmm, let me think about it", [], n["speak"])
        res = await s.tools.call("update_trip", {"pickup_at": proposed})
        assert s.trip.pickup_at == before and "simulated_amendment" not in res      # no yes, no change

        s.tools.begin_turn("Yes, please move it", [], n["speak"])
        wrong = await s.tools.call("update_trip", {"pickup_at": "2026-12-04T23:00"})
        assert s.trip.pickup_at == before and "simulated_amendment" not in wrong    # a different time is not what they agreed to

        res = await s.tools.call("update_trip", {"pickup_at": proposed})
        assert s.trip.pickup_at.startswith(proposed[:16]) and res["simulated_amendment"]["simulated"] is True
        assert s.trip.status == "confirmed" and s.trip.confirmation_number
        assert s.trip.reservation["pickup_amendment"]["from"] == before
        again = await s.tools.call("update_trip", {"pickup_at": "2026-12-05T10:00"})
        assert "simulated_amendment" not in again                                    # a proposal is single-use
    run(go())


def test_no_other_change_to_a_confirmed_booking_is_possible():
    async def go():
        s, ev = await _confirmed()()
        await s.notify("flight_delayed")
        s.tools.begin_turn("Yes please", [], "")
        res = await s.tools.call("update_trip", {"dropoff_at": "2026-12-09T18:00"})
        assert s.trip.dropoff_at != "2026-12-09T18:00" and not res.get("simulated_amendment")
    run(go())


def test_arrival_labels_the_parking_assignment_as_simulated_and_never_invents_a_spot():
    async def go():
        s, ev = await _confirmed()()
        n = await s.notify("arrived")
        assert n["data"]["assignment"]["simulated"] and "simulated" in n["speak"].lower()
        s2, ev2 = make_session(pickup_assignment="none")
        await say(s2, ev2, DEMO_1)
        await say(s2, ev2, DEMO_2)
        await say(s2, ev2, "yes")
        await s2.confirm()
        n2 = await s2.notify("arrived")
        assert n2["data"]["assignment"] is None
        assert not re.search(r"\d|plate|level", n2["speak"].lower())  # no spot number, level or plate invented
        assert "assigned at the counter" in n2["speak"]
        assert "counter" in n2["speak"].lower() or "desk" in n2["speak"].lower()
    run(go())


def test_notifications_are_localized_and_keep_the_simulated_label():
    async def go():
        s, ev = await _confirmed()()
        s.update_language("de", "de-DE", "de-DE")
        n = await s.notify("flight_delayed")
        assert "simuliert" in n["speak"].lower()
        s.update_language("fr", "fr-FR", "fr-FR")
        n = await s.notify("flight_delayed")
        assert "simulé" in n["speak"].lower()
    run(go())


def test_no_calendar_claims_without_shared_calendar():
    p = build_system_prompt(TripState(), DEFAULT_PROFILE, {}, "Europe/Berlin")
    assert "calendar_events" not in p
    shared = build_system_prompt(TripState(), DEFAULT_PROFILE, {"calendar_events": [{"title": "Board", "end": "x"}]},
                                 "Europe/Berlin")
    assert "1 events shared" in shared and "Board" not in shared


# --------------------------------------------------------------------------- the model can never confirm or cancel
def test_the_model_has_no_confirm_or_cancel_tool_and_confirm_needs_the_final_summary():
    from app.tools import LLM_TOOL_NAMES

    assert not {n for n in LLM_TOOL_NAMES if "confirm_booking" in n or "cancel" in n.lower()}

    async def go():
        s, ev = make_session()
        await say(s, ev, DEMO_1)
        res = await s.confirm()
        assert "error" in res and s.trip.status != "confirmed"
    run(go())


# --------------------------------------------------------------------------- honesty about actions
def test_claim_detector():
    from app.speech import claims_vehicle_change as c

    assert c("Lovely choice. I've switched the draft to the convertible.")
    assert c("All set, I’ve held the BMW 520 Touring for you.")
    assert c("I switched you to the BMW 2 Series.")
    assert not c("The convertible is 13 euros more.") and not c("Want me to hold the Touring?")


def test_a_vehicle_switch_claimed_without_select_vehicle_is_never_spoken():
    class Liar(ScriptedLLM):
        async def stream(self, messages, tools, model=None):
            if "convertible" in messages[-1].get("content", "") and messages[-1].get("role") == "user":
                yield LLMEvent("text", text="Lovely choice. I've switched the draft to the convertible. ")
                return
            async for ev in super().stream(messages, tools):
                yield ev

    async def go():
        s, ev = make_session(llm=Liar(0.0))
        await say(s, ev, DEMO_1)
        await say(s, ev, DEMO_2)
        said = await say(s, ev, "Let's take the convertible")
        assert not any("switched the draft" in x for x in said)
        assert any("haven't changed the car yet" in x for x in said)   # the truth instead
        assert any(e["type"] == "guard" and e.get("guard") == "unbacked_claim" for e in ev)
    run(go())


def test_withdrawing_a_vehicle_type_clears_it_so_the_search_is_no_longer_limited_to_it():
    from app.grounding import declined_vehicle_class

    t = TripState()
    t.vehicle_class = "Convertible"
    assert declined_vehicle_class("Actually, I don't need a convertible.", t)
    assert declined_vehicle_class("no cabrio please", t)
    assert not declined_vehicle_class("I love convertibles", t) and not declined_vehicle_class("Let's take the BMW", t)

    async def go():
        s, ev = make_session()
        s.trip.vehicle_class = "Convertible"
        await say(s, ev, "Actually, I don't need a convertible, anything comfortable is fine.")
        assert s.trip.vehicle_class is None
        assert any(e["type"] == "guard" and e.get("guard") == "declined_vehicle_class" for e in ev)
    run(go())
