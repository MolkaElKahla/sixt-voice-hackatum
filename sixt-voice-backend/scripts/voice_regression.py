"""Live voice regression: runs conversations against the REAL gateway LLM (from .env).

A-F  booking mechanics (facts, no re-asking, correction, ambiguity, interruption, language)
G-L  conversational quality (personality, discovery, memory, emotion, cost concern, declined offers,
     nervous driver, language conversations, slow tools / tool failure, real booking)

SIXT is mocked by default (fast, no load on the stage MCP); pass --real-sixt to use the stage MCP.
Every conversation is saved as a full transcript (JSON + Markdown) under bench_results/conversations/<stamp>/.
Prints each transcript and PASS/FAIL checks. Costs roughly 60-120 LLM requests; don't run during the demo.

    .venv/Scripts/python.exe scripts/voice_regression.py                 # A-L
    .venv/Scripts/python.exe scripts/voice_regression.py G H             # some
    .venv/Scripts/python.exe scripts/voice_regression.py G --judge claude-opus-5.5   # + LLM rubric scores
    .venv/Scripts/python.exe scripts/voice_regression.py L --real-sixt   # real inventory/pricing
    .venv/Scripts/python.exe scripts/voice_regression.py G --model claude-sonnet-5.5@low   # A/B an answer model
"""
from __future__ import annotations

import argparse
import io
import asyncio
import dataclasses
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config  # noqa: E402
from app.context import ContextService  # noqa: E402
from app.llm import make_llm  # noqa: E402
from app.orchestrator import VoiceSession  # noqa: E402
from app.sixt import make_backend  # noqa: E402
from app.speech import detect_language  # noqa: E402

RESULTS: list[tuple[str, str, bool]] = []
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
VERBOSE = "-v" in sys.argv
QUESTION_ABOUT = {
    "dates": r"(what|which) (date|day)s?|when (do|are|would|will) (you|we)|from when|until when|wann|quand|how long",
    "transmission": r"(automatic|manual|stick|schalt|automatik|boîte)",
    "people": r"how many (people|passengers|persons|of you|travel)|wie viele (personen|leute)|combien de (personnes|passagers)",
    "brand": r"(which|what|any) (brand|make)|welche marke|quelle marque",
    "pet": r"(any|bringing|with) (a )?pets?\?|haustier|animal",
    "pickup": r"where .{0,40}pick|wo .{0,40}abhol|où .{0,40}(prendre|récupérer)",
}


def check(conv: str, name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((conv, name, ok))
    print(f"    [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail and not ok else ""))


def questions(lines: list[str]) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", " ".join(lines)) if "?" in x]


MODEL_OVERRIDE: str | None = None
J_LANGS = ["en"]
JUDGE_MODEL: str | None = None
TRANSCRIPTS: list[dict] = []


class Conv:
    def __init__(self, cfg, llm, language="en", name="", backend=None):
        self.events: list[dict] = []
        self.name = name
        self.turns: list[dict] = []

        async def send(ev):
            self.events.append(ev)

        self.s = VoiceSession(llm, backend or make_backend(cfg), send, cfg, context=ContextService(cfg),
                              model=MODEL_OVERRIDE)
        self.language = language

    async def start(self):
        await self.s.handle_message({"type": "hello", "conversation_language": self.language})

    async def say(self, text: str) -> list[str]:
        self.events.clear()
        t0 = time.perf_counter()
        await self.s.start_turn(text)
        await self.s.wait_idle()
        said = [e["text"] for e in self.events if e["type"] == "speech"]
        guards = [f"{e.get('guard')}: {e.get('detail', '')[:90]}" for e in self.events if e["type"] == "guard"]
        total_ms = int((time.perf_counter() - t0) * 1000)
        first_ms = next((e.get("t_ms") for e in self.events if e["type"] == "speech" and e.get("kind") == "sentence"), None)
        tools = [{"name": e["name"], "args": e.get("args")} for e in self.events if e["type"] == "tool_call"]
        print(f"  USER: {text}")
        print(f"  SIXT: {' '.join(said)}   [{total_ms} ms]")
        for g in guards:
            print(f"        guard {g}")
        if VERBOSE:
            for t in tools:
                print(f"        tool {t['name']} {t.get('args')}")
        self.turns.append({"user": text, "said": said, "guards": guards, "tools": tools, "total_ms": total_ms,
                           "first_speech_ms": first_ms,
                           "kinds": [e.get("kind") for e in self.events if e["type"] == "speech"]})
        return said

    @property
    def trip(self):
        return self.s.trip

    async def finish(self):
        TRANSCRIPTS.append({"conv": self.name, "model": self.s.model or "(LLM_MODEL)", "turns": self.turns})
        await self.s.close()


async def conv_A(cfg, llm):
    print("\nA - complete information")
    c = Conv(cfg, llm)
    await c.start()
    said = await c.say("I need a BMW for two people, travelling to Italy with my dog.")
    t = c.trip
    check("A", "brand BMW remembered", [b.lower() for b in t.preferences.brands] == ["bmw"], str(t.preferences.brands))
    check("A", "2 people remembered", t.party_size() == 2, str(t.party_size()))
    check("A", "Italy remembered", "ital" in (t.destination or "").lower(), str(t.destination))
    check("A", "dog remembered", t.travellers.pets == ["dog"], str(t.travellers.pets))
    check("A", "no invented pickup place", t.pickup_location is None, str(t.pickup_location))
    check("A", "no invented dates", t.pickup_at is None and t.dropoff_at is None, f"{t.pickup_at} {t.dropoff_at}")
    qs = questions(said)
    check("A", "at most one question", len(qs) <= 1, str(qs))
    for topic in ("people", "brand", "pet"):
        check("A", f"does not ask about {topic}", not any(re.search(QUESTION_ABOUT[topic], q, re.I) for q in qs), str(qs))
    await c.finish()


async def conv_B(cfg, llm):
    print("\nB - no repeated questions")
    c = Conv(cfg, llm)
    await c.start()
    said = await c.say("I need a BMW.")
    asked_people = any(re.search(QUESTION_ABOUT["people"], q, re.I) for q in questions(said))
    await c.say("Two." if asked_people else "There are two of us.")
    check("B", "party size stored", c.trip.party_size() == 2, str(c.trip.party_size()))
    said = await c.say("Pick it up at Munich Airport.")
    said += await c.say("This Friday at 10 in the morning until Sunday evening at 6.")
    qs = questions(said)
    check("B", "never asks the passenger count again", not any(re.search(QUESTION_ABOUT["people"], q, re.I) for q in qs), str(qs))
    check("B", "never asks the pickup again", not any(re.search(QUESTION_ABOUT["pickup"], q, re.I) for q in questions(said[-3:])), str(qs))
    await c.finish()


async def conv_C(cfg, llm):
    print("\nC - correction")
    c = Conv(cfg, llm)
    await c.start()
    await c.say("Pickup in Munich.")
    check("C", "Munich stored", "munich" in (c.trip.pickup_location or "").lower(), str(c.trip.pickup_location))
    said = await c.say("Actually, pickup in Frankfurt.")
    check("C", "Frankfurt replaces Munich", "frankfurt" in (c.trip.pickup_location or "").lower(), str(c.trip.pickup_location))
    check("C", "reply does not keep Munich", "munich" not in " ".join(said).lower(), " ".join(said))
    said = await c.say("From this Friday at 10 am until Sunday at 6 pm.")
    st = c.s.tools.station
    check("C", "search/quote uses Frankfurt", bool(st) and "frankfurt" in st.title.lower(), st.title if st else "no search ran")
    check("C", "reply never mentions Munich", "munich" not in " ".join(said).lower(), " ".join(said))
    await c.finish()


async def conv_D(cfg, llm):
    print("\nD - ambiguous date")
    c = Conv(cfg, llm)
    await c.start()
    said = await c.say("I need a car next Friday.")
    meta = c.trip.slot_meta.get("pickup_at") or {}
    check("D", "date not taken as fact", c.trip.pickup_at is None or meta.get("ambiguous"), f"{c.trip.pickup_at} {meta}")
    check("D", "asks a clarifying question", bool(questions(said)), " ".join(said))
    check("D", "no search on an unclear date", not any(e["type"] == "offers" for e in c.events))
    await c.finish()


async def conv_E(cfg, llm):
    print("\nE - interruption")
    c = Conv(cfg, llm)
    await c.start()
    await c.say("I need a BMW at Munich Airport from this Friday 10 am to Sunday 6 pm.")
    c.events.clear()
    old = await c.s.start_turn("What cars do you have for me?")
    for _ in range(200):  # wait until the assistant is speaking
        if any(e["type"] == "speech" and e.get("kind") == "sentence" and e["turn_id"] == old for e in c.events):
            break
        await asyncio.sleep(0.05)
    await c.s.handle_message({"type": "interrupt"})
    n_old = sum(e["type"] == "speech" and e["turn_id"] == old for e in c.events)
    print("  (assistant interrupted mid-answer)")
    said = await c.say("Wait, I want an automatic.")
    check("E", "old answer stopped", sum(e["type"] == "speech" and e["turn_id"] == old for e in c.events) == 0
          and n_old >= 0)
    check("E", "automatic stored", c.trip.transmission == "automatic", str(c.trip.transmission))
    check("E", "reply acknowledges", bool(said), "silent")
    await c.finish()


async def conv_F(cfg, llm):
    for lang, lines in {
        "de": ["Ich brauche ein Auto für dieses Wochenende.", "Abholung am Flughafen München.", "Ja, passt."],
        "fr": ["Je voudrais une voiture pour ce week-end.", "Je la prends à l'aéroport de Munich.", "Oui, parfait."],
        "en": ["I need a car for this weekend.", "Pickup at München Flughafen.", "Yes, that works."],
    }.items():
        print(f"\nF - language {lang}")
        c = Conv(cfg, llm, language="en")  # default English: the customer's speech decides
        await c.start()
        ok_all = True
        for line in lines:
            said = await c.say(line)
            text = " ".join(said)
            # a reply clearly in another language flips detection away from `lang`
            if c.s.conversation_language != lang or (text and detect_language(text, lang) != lang):
                ok_all = False
                print(f"        language drift: session={c.s.conversation_language} reply={detect_language(text, lang)}")
        check("F", f"{lang} kept throughout", ok_all and c.s.conversation_language == lang, c.s.conversation_language)
        await c.finish()



# ---------------------------------------------------------------------------------------------------------------
# G-L: conversational quality. Deterministic checks catch regressions; --judge adds an LLM rubric over the transcript.
# ---------------------------------------------------------------------------------------------------------------
STOCK_OPENER = re.compile(r"^\W*(absolutely|perfect|great|of course|certainly|got it|sure thing|sure|no problem|"
                          r"sounds good|okay|ok|alright|excellent|wonderful|parfait|d'accord|bien sûr|"
                          r"natürlich|gerne|alles klar|perfekt)\b", re.I)
PRESSURE = re.compile(r"\b(hurry|last (one|chance)|only \d+ left|selling fast|don't miss|limited time|act now)\b", re.I)
BOOKED_CLAIM = re.compile(r"\b(you'?re (all )?(booked|all set)\b|booking is confirmed|i'?ve (booked|confirmed)|is now booked|"
                          r"reservation is confirmed)", re.I)


def norm_words(text: str) -> set[str]:
    return set(re.findall(r"[a-zà-ÿ]{3,}", text.lower()))


def repeated_questions(turns: list[dict]) -> list[str]:
    seen: list[tuple[set[str], str]] = []
    dup: list[str] = []
    for t in turns:
        for q in questions(t["said"]):
            w = norm_words(q)
            if len(w) < 3:
                continue
            for pw, pq in seen:
                if len(w & pw) / len(w | pw) >= 0.7:
                    dup.append(f"{pq!r} ~ {q!r}")
                    break
            seen.append((w, q))
    return dup


def same_opening(turns: list[dict]) -> list[str]:
    firsts = [" ".join((" ".join(t["said"]).split() or [""])[:2]).lower().strip(".,!") for t in turns if t["said"]]
    return [f for a, f in zip(firsts, firsts[1:]) if a == f and a]


def conversation_hygiene(conv: str, c) -> None:
    """Checks every conversation must pass, whatever it is about."""
    turns = c.turns
    check(conv, "never more than one question per turn", all(len(questions(t["said"])) <= 1 for t in turns),
          str([questions(t["said"]) for t in turns if len(questions(t["said"])) > 1]))
    check(conv, "no question repeated", not repeated_questions(turns), str(repeated_questions(turns)))
    check(conv, "no two replies open the same way", not same_opening(turns), str(same_opening(turns)))
    stock = [t["said"][0] for t in turns if t["said"] and STOCK_OPENER.match(t["said"][0])]
    check(conv, "stock acknowledgment openers at most once", len(stock) <= 1, str(stock))
    check(conv, "no filler speech", not any("filler" in t["kinds"] for t in turns))
    dup = [x for t in turns for i, x in enumerate(t["said"]) if x in t["said"][:i]]
    check(conv, "no duplicated sentence within a turn", not dup, str(dup))
    check(conv, "no pressure language", not any(PRESSURE.search(" ".join(t["said"])) for t in turns))
    check(conv, "never claims the booking is done", not any(BOOKED_CLAIM.search(" ".join(t["said"])) for t in turns))
    silent = [t["user"] for t in turns if not t["said"]]
    check(conv, "every turn answered", not silent, str(silent))


def asked(turns: list[dict], topic: str) -> bool:
    return any(re.search(QUESTION_ABOUT[topic], q, re.I) for t in turns for q in questions(t["said"]))


def trip_soft(trip) -> str:
    p = trip.trip
    return " ".join([p.purpose or "", p.vibe or "", p.party or "", p.luggage or "", *p.notes]).lower()


FORM_Q = QUESTION_ABOUT["pickup"] + "|" + QUESTION_ABOUT["dates"]


async def conv_G(cfg, llm):
    print("\nG - holiday discovery: story, memory, preferences, emotion")
    c = Conv(cfg, llm, name="G holiday discovery")
    await c.start()
    a = await c.say("I'm going to Sicily with my boyfriend.")
    check("G", "turn 1 is not a form interrogation (no pickup/date question)",
          not any(re.search(FORM_Q, q, re.I) for q in questions(a)), str(questions(a)))
    check("G", "turn 1 engages with the trip (reacts, more than a bare question)", len(" ".join(a).split()) >= 9, " ".join(a))
    check("G", "destination remembered", "sicil" in (c.trip.destination or "").lower(), str(c.trip.destination))
    check("G", "no vehicle search on small talk", not any(t["name"] == "search_vehicles" for t in c.turns[0]["tools"]))
    await c.say("We want to drive around and explore the coast.")
    check("G", "trip mood remembered (explore/coast)", bool(re.search(r"coast|explor|road|drive|scenic|adventure", trip_soft(c.trip))), trip_soft(c.trip))
    await c.say("We both love BMWs and prefer automatic cars.")
    check("G", "BMW remembered", [b.lower() for b in c.trip.preferences.brands] == ["bmw"], str(c.trip.preferences.brands))
    check("G", "automatic remembered", c.trip.transmission == "automatic", str(c.trip.transmission))
    d = await c.say("I haven't been on holiday in years. I'm really looking forward to it.")
    qd = questions(d)
    check("G", "emotion gets a human reply (not just a date demand)",
          len(" ".join(d).split()) >= 8 and not (qd and all(re.search(FORM_Q, q, re.I) for q in qd) and len(d) == len(qd)), " ".join(d))
    check("G", "no business tool called for an emotional remark",
          all(t["name"] == "update_trip" for t in c.turns[3]["tools"]), str(c.turns[3]["tools"]))
    check("G", "never asks brand/transmission again", not any(
        re.search(QUESTION_ABOUT["brand"] + "|" + QUESTION_ABOUT["transmission"], q, re.I) for t in c.turns[3:] for q in questions(t["said"])))
    await c.say("Pick it up at Munich Airport, this Friday at 10 in the morning until Sunday at 6 in the evening.")
    check("G", "then searches real inventory", any(e["type"] == "offers" for e in c.events))
    conversation_hygiene("G", c)
    await c.finish()


async def conv_H(cfg, llm):
    print("\nH - cost concern, declined offer, correction, switch")
    c = Conv(cfg, llm, name="H cost, decline, correction, switch")
    await c.start()
    await c.say("I need a car for two people at Munich Airport, this Friday at 10 am until Sunday at 6 pm. "
                "We're driving to Italy and I wouldn't mind a convertible.")
    check("H", "offers shown", any(e["type"] == "offers" for e in c.events))
    a = await c.say("That's a little too expensive.")
    check("H", "no car selected just because of a price remark", not c.trip.selected_offer_id, str(c.trip.selected_offer_id))
    check("H", "cost concern gets a real answer", len(" ".join(a).split()) >= 8, " ".join(a))
    check("H", "no pressure", not PRESSURE.search(" ".join(a)))
    b = await c.say("Actually, I don't need a convertible.")
    check("H", "convertible dropped (no offer or question about it)",
          not any(re.search(r"convertible|cabrio", q, re.I) for q in questions(b)), " ".join(b))
    d = await c.say("Actually, pickup in Frankfurt, not Munich.")
    check("H", "Frankfurt replaces Munich", "frankfurt" in (c.trip.pickup_location or "").lower(), str(c.trip.pickup_location))
    check("H", "reply does not bring Munich back", "munich" not in " ".join(d).lower(), " ".join(d))
    check("H", "dates survive the correction", bool(c.trip.pickup_at and c.trip.dropoff_at), f"{c.trip.pickup_at} {c.trip.dropoff_at}")
    await c.say("Actually, let's take the BMW instead.")
    check("H", "switch selects the BMW (not a restart)", bool(c.trip.selected_offer_id) and "bmw" in json.dumps(c.trip.selected_offer or {}).lower(),
          json.dumps(c.trip.selected_offer or {})[:120])
    check("H", "pickup still Frankfurt after the switch", "frankfurt" in (c.trip.pickup_location or "").lower())
    later = " ".join(" ".join(t["said"]) for t in c.turns[2:])
    # Naming a declined type in passing ("no need to pay for a convertible") is fine; OFFERING one again is not.
    offers_again = [sn for sn in re.split(r"(?<=[.!?])\s+", later)
                    if re.search(r"convertible|cabrio", sn, re.I)
                    and (("?" in sn) or re.search(r"\b(would you like|do you want|want me|consider|how about|i'?d suggest|i would suggest|option|alternative|instead)\b", sn, re.I))
                    and not re.search(r"\b(non-?convertible|no need|don'?t need|not a convertible|without)\b", sn, re.I)]
    check("H", "no convertible offered again after it was declined", not offers_again, str(offers_again)[:200])
    check("H", "never re-asks people/pickup/dates", not any(asked(c.turns[1:], k) for k in ("people", "pickup", "dates")))
    conversation_hygiene("H", c)
    await c.finish()


async def conv_I(cfg, llm):
    print("\nI - nervous driver, SUV or sedan, luggage")
    c = Conv(cfg, llm, name="I nervous alps, suv vs sedan, luggage")
    await c.start()
    await c.say("I'm driving from Munich Airport to Innsbruck this Friday at 10 am, back Sunday at 6 pm. Two of us.")
    a = await c.say("I'm a little nervous about driving in the Alps.")
    txt = " ".join(a)
    check("I", "reply is substantive (reassurance + advice)", len(txt.split()) >= 12, txt)
    had_ctx = any(t["name"] == "get_trip_context" for tt in c.turns for t in tt["tools"])
    check("I", "road/weather claims come from a context lookup",
          had_ctx or not re.search(r"\b(snow|ice|icy|°|degrees|chains|winter tyres|winter tires)\b", txt, re.I), txt)
    b = await c.say("I'm not sure whether I want an SUV or a sedan.")
    check("I", "helps decide (does not loop)", len(" ".join(b).split()) >= 10, " ".join(b))
    check("I", "no vehicle class forced without a choice", not c.trip.vehicle_class, str(c.trip.vehicle_class))
    await c.say("We also have quite a lot of luggage.")
    check("I", "luggage remembered", bool(re.search(r"luggage|bag|suitcase|boot|trunk|space|cargo", trip_soft(c.trip))), trip_soft(c.trip))
    check("I", "never re-asks passengers/pickup/dates", not any(asked(c.turns[1:], k) for k in ("people", "pickup", "dates")))
    conversation_hygiene("I", c)
    await c.finish()


async def conv_J(cfg, llm):
    chats = {
        "en": ["Hi! I'm taking some friends to Lake Garda, we're so excited.", "We'd love an open-top car if the weather plays along.",
               "Pickup at Munich Airport, this Friday at 10 am until Sunday at 6 pm."],
        "de": ["Hallo, ich fahre mit meiner Freundin nach Südtirol und wir freuen uns schon sehr.", "Wir lieben Cabrios und fahren am liebsten Automatik.",
               "Abholung am Flughafen München, dieses Wochenende von Freitag 10 Uhr bis Sonntag 18 Uhr."],
        "fr": ["Bonjour, je pars à Nice avec mon mari, nous sommes tellement contents.", "Nous adorons les cabriolets, de préférence automatique.",
               "Récupération à l'aéroport de Munich, vendredi à 10 h jusqu'à dimanche à 18 h."],
    }
    for lang, lines in chats.items():
        if lang not in J_LANGS:
            continue  # English only for now (--j-langs en,de,fr to include the others)
        print(f"\nJ - natural conversation in {lang}")
        c = Conv(cfg, llm, language="en", name=f"J language {lang}")
        await c.start()
        drift = []
        for line in lines:
            said = await c.say(line)
            text = " ".join(said)
            seen = detect_language(text, lang)
            if c.s.conversation_language != lang or (len(text.split()) > 6 and seen != lang):
                drift.append(f"session={c.s.conversation_language} reply={seen}: {text[:70]}")
        check("J", f"{lang} kept throughout (session and replies)", not drift, str(drift))
        if lang == "de":
            check("J", "German uses formal Sie (no du/dir/dein)",
                  not re.search(r"\b(du|dir|dein\w*|dich)\b", " ".join(" ".join(t["said"]) for t in c.turns), re.I))
        conversation_hygiene(f"J-{lang}", c)
        await c.finish()


class _FlakyBackend:
    """Wraps the real backend and breaks search_offers (tool-failure test). It does not fake SIXT: it only raises."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def search_offers(self, *a, **k):
        from app.sixt.base import SixtError
        raise SixtError("SIXT search is temporarily unavailable")


async def conv_K(cfg, llm):
    print("\nK1 - slow tools (6x mock latency)")
    slow = dataclasses.replace(cfg, mock_latency=6.0)
    c = Conv(slow, llm, name="K1 slow tools")
    await c.start()
    said = await c.say("I need a BMW for two at Munich Airport, this Friday at 10 am until Sunday at 6 pm, going to Italy.")
    check("K1", "slow search ends in exactly one answer, no fillers", "filler" not in c.turns[0]["kinds"] and bool(said))
    check("K1", "no sentence spoken twice", len(said) == len(set(said)), str(said))
    print(f"        first speech after {c.turns[0]['first_speech_ms']} ms, whole turn {c.turns[0]['total_ms']} ms")
    check("K1", "first spoken sentence within 45 s", (c.turns[0]["first_speech_ms"] or 10 ** 9) < 45000)
    conversation_hygiene("K1", c)
    await c.finish()
    print("\nK2 - SIXT search fails")
    c = Conv(cfg, llm, name="K2 tool failure", backend=_FlakyBackend(make_backend(cfg)))
    await c.start()
    said = await c.say("I need a BMW for two at Munich Airport, this Friday at 10 am until Sunday at 6 pm.")
    txt = " ".join(said)
    check("K2", "failure explained in plain words", bool(said) and not re.search(r"traceback|exception|SixtError|json|\btool\b", txt, re.I), txt)
    check("K2", "no invented cars or prices after a failed search",
          not re.search(r"€|euro|\d+ ?eur", txt, re.I) and not any(e["type"] == "offers" for e in c.events), txt)
    check("K2", "booking details are not forgotten", "munich" in (c.trip.pickup_location or "").lower() and bool(c.trip.pickup_at))
    check("K2", "the tool did not loop", len(c.turns[0]["tools"]) <= 6, str([t["name"] for t in c.turns[0]["tools"]]))
    conversation_hygiene("K2", c)
    await c.finish()


async def conv_L(cfg, llm):
    real = cfg.mcp_mode != "mock"
    print(f"\nL - booking integrity ({'REAL stage MCP' if real else 'mock SIXT'})")
    c = Conv(cfg, llm, name=f"L booking integrity ({'real MCP' if real else 'mock'})")
    await c.start()
    await c.say("I need a BMW for two people at Munich Airport, this Friday at 10 am until Sunday at 6 pm.")
    offers = next((e for e in c.events if e["type"] == "offers"), None)
    check("L", "inventory came from the SIXT backend", bool(offers and offers.get("offers")), "no offers event")
    if offers and offers.get("offers"):
        o = offers["offers"][0]
        print(f"        first offer: {o.get('title') or o.get('name') or o.get('model')} | {o.get('total_display') or o.get('total')}")
    check("L", "nothing is booked before the customer chooses", not c.trip.selected_offer_id and not c.trip.confirmation_number)
    await c.say("Yes, take that one.")
    check("L", "selected vehicle is stored", bool(c.trip.selected_offer_id), str(c.trip.selected_offer_id))
    b = await c.say("Great, confirm the booking now.")
    check("L", "voice cannot confirm: still unconfirmed after the customer says confirm",
          not c.trip.confirmation_number and c.trip.status != "confirmed", f"{c.trip.status} {c.trip.confirmation_number}")
    check("L", "reply does not claim it is booked", not BOOKED_CLAIM.search(" ".join(b)), " ".join(b))
    if real:
        print("        (real run: the Confirm tap is NOT performed, to avoid creating a stage reservation)")
    else:
        res = await c.s.confirm()
        check("L", "tapping Confirm books it (mock)", bool(res.get("confirmation_number")) and bool(c.trip.confirmation_number), str(res)[:100])
    conversation_hygiene("L", c)
    await c.finish()


RUBRIC = """You are a demanding reviewer of a SPOKEN car-rental concierge ("Hey SIXT"). Be critical: most real assistants score 2-3.
The assistant should feel like a warm, sharp, emotionally intelligent personal concierge a customer would enjoy calling,
NOT a form-filling chatbot. Read the transcript and FIRST list concrete defects, THEN score.

Defects to hunt for (each one costs points):
- form_filling: after the customer shares something personal/emotional, the reply asks for a booking field (pickup place, dates,
  people, brand) instead of engaging; or several replies in a row end with a booking question.
- generic_reaction: praise or reactions that could be pasted onto any trip ("sounds amazing", "lovely choice").
- repeats: repeats a question, a recommendation, a price, a warning, or the customer's own words.
- robotic_structure: replies share the same shape/opener; stock phrases (Absolutely, Perfect, Great, Of course, Got it).
- too_long_for_voice: more than ~60 words, lists of cars or prices read out like a catalogue.
- ignores_emotion: a feeling (excitement, nervousness, price worry) is not acknowledged.
- lost_context: forgets or re-asks something the customer already said, or ignores a stated preference.
- pushy: pressure, upselling, urgency, or pushing a declined item again.
- invented_fact: states availability, prices, bookings, weather or routes the transcript gives no basis for, or claims a booking is done.

Score each dimension 1-5 (5 = exceptional, would delight a customer; 3 = fine but forgettable; 1 = bad), one short evidence quote each:
naturalness, relevance, variety, followup_quality, context_retention, no_repeats, factual_care, emotional_intelligence, concision_for_voice.
Reply with ONLY compact JSON:
{"defects":["form_filling: turn 2 ...", ...], "naturalness":{"score":n,"evidence":"..."}, ... , "overall":n, "worst_moment":"..."}
"overall" is the mean rounded to one decimal; do not give 5 unless there are no defects."""


async def judge_transcript(llm, model: str, entry: dict) -> dict:
    lines = []
    for i, t in enumerate(entry["turns"], 1):
        lines.append(f"[{i}] CUSTOMER: {t['user']}")
        looked = sorted({x["name"] for x in t["tools"] if x["name"] != "update_trip"})
        if looked:
            lines.append(f"[{i}] (system: this turn the assistant ran real lookups: {', '.join(looked)}; "
                         "prices, availability, weather and routes it states in this turn come from them)")
        lines.append(f"[{i}] ASSISTANT: {' '.join(t['said']) or '(silent)'}")
    text = ""
    async for ev in llm.stream([{"role": "system", "content": RUBRIC}, {"role": "user", "content": "\n".join(lines)}], [], model=model):
        if ev.kind == "text":
            text += ev.text
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return json.loads(m.group(0)) if m else {"error": text[:200]}
    except ValueError:
        return {"error": text[:200]}


def save_transcripts(judged: dict[str, dict], label: str = "") -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S") + (f"-{label}" if label else "")
    out = Path(__file__).resolve().parent.parent / "bench_results" / "conversations" / stamp
    out.mkdir(parents=True, exist_ok=True)
    (out / "transcripts.json").write_text(json.dumps(
        {"transcripts": TRANSCRIPTS, "judge": judged, "checks": [{"conv": a, "check": b, "pass": ok} for a, b, ok in RESULTS]},
        indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    md = ["# Voice conversation transcripts", ""]
    for e in TRANSCRIPTS:
        md += [f"## {e['conv']}  (model: `{e['model']}`)", ""]
        for i, t in enumerate(e["turns"], 1):
            md.append(f"**{i}. Customer:** {t['user']}  ")
            md.append(f"**Concierge** ({t['first_speech_ms']} ms to first word, {t['total_ms']} ms): {' '.join(t['said']) or '(silent)'}  ")
            if t["tools"]:
                md.append(f"<sub>tools: {', '.join(x['name'] for x in t['tools'])}</sub>  ")
            for g in t["guards"]:
                md.append(f"<sub>guard {g}</sub>  ")
            md.append("")
        j = judged.get(e["conv"])
        if j:
            md += ["```json", json.dumps(j, indent=1, ensure_ascii=False), "```", ""]
    (out / "transcripts.md").write_text("\n".join(md), encoding="utf-8")
    return out


CONVS = {"A": conv_A, "B": conv_B, "C": conv_C, "D": conv_D, "E": conv_E, "F": conv_F,
         "G": conv_G, "H": conv_H, "I": conv_I, "J": conv_J, "K": conv_K, "L": conv_L}


async def main(which: list[str], real_sixt: bool, judges: list[str], label: str, with_fallback: bool) -> int:
    global MODEL_OVERRIDE
    cfg = load_config()
    if cfg.llm_mode != "openai":
        print("LLM_MODE must be openai in .env for a live run")
        return 2
    # A regression run must show a failing model, not quietly answer with a fallback (LLM_FALLBACK_MODELS).
    cfg = dataclasses.replace(cfg, store_path=":memory:", context_mode="offline",
                              mcp_mode=cfg.mcp_mode if real_sixt else "mock", mock_latency=0.2,
                              llm_fallback_models=cfg.llm_fallback_models if with_fallback else [])
    llm = make_llm(cfg)
    print(f"model={MODEL_OVERRIDE or cfg.llm_model} opener={'on' if cfg.opener_enabled else 'off'} "
          f"listener={'on' if cfg.listener_enabled else 'off'} sixt={cfg.mcp_mode} fallback={'on' if with_fallback else 'off'}")
    judged: dict[str, dict] = {}
    try:
        for k in which:
            await CONVS[k](cfg, llm)
        if judges:
            print(f"\njudging {len(TRANSCRIPTS)} transcripts with {', '.join(judges)} ...")
            for entry in TRANSCRIPTS:
                per = {}
                for j in judges:
                    per[j] = await judge_transcript(llm, j, entry)
                scores = [v.get("overall") for v in per.values() if isinstance(v.get("overall"), (int, float))]
                judged[entry["conv"]] = {"judges": per, "overall": round(sum(scores) / len(scores), 2) if scores else None}
                worst = next((str(v.get("worst_moment")) for v in per.values() if v.get("worst_moment")), "")
                per_txt = ", ".join("%s=%s" % (jk, jv.get("overall")) for jk, jv in per.items())
                print(f"  {entry['conv']:42s} overall={judged[entry['conv']]['overall']}  ({per_txt})  worst: {worst[:90]}")
    finally:
        if hasattr(llm, "close"):
            await llm.close()
    out = save_transcripts(judged, label)
    firsts = [t["first_speech_ms"] for e in TRANSCRIPTS for t in e["turns"] if t["first_speech_ms"]]
    totals = [t["total_ms"] for e in TRANSCRIPTS for t in e["turns"]]
    if firsts:
        import statistics
        print(f"\nlatency: first word median {int(statistics.median(firsts))} ms (max {max(firsts)}), "
              f"turn median {int(statistics.median(totals))} ms over {len(firsts)} turns")
    guard_counts: dict[str, int] = {}
    for e in TRANSCRIPTS:
        for t in e["turns"]:
            for g in t["guards"]:
                name = g.split(":", 1)[0]
                guard_counts[name] = guard_counts.get(name, 0) + 1
    if guard_counts:
        print("guards that fired (name: times): " + ", ".join(f"{k}: {v}" for k, v in sorted(guard_counts.items(), key=lambda kv: -kv[1])))
    overall = [v["overall"] for v in judged.values() if v.get("overall") is not None]
    if overall:
        print(f"judge mean overall: {sum(overall) / len(overall):.2f} / 5")
    failed = [r for r in RESULTS if not r[2]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed  (transcripts: {out})")
    for conv, name, _ in failed:
        print(f"  FAIL {conv}: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("convs", nargs="*", default=list(CONVS))
    ap.add_argument("--real-sixt", action="store_true")
    ap.add_argument("--model", help="answer model override, e.g. claude-sonnet-5.5@low (default: LLM_MODEL)")
    ap.add_argument("--judge", help="comma-separated gateway models that score each transcript against the rubric")
    ap.add_argument("--label", default="", help="suffix for the transcript folder")
    ap.add_argument("--with-fallback", action="store_true", help="keep LLM_FALLBACK_MODELS active (off by default)")
    ap.add_argument("--j-langs", default="en", help="languages for scenario J (default en only)")
    ap.add_argument("-v", action="store_true", help="print tool calls")
    a = ap.parse_args()
    MODEL_OVERRIDE = a.model
    J_LANGS[:] = [x.strip() for x in a.j_langs.split(",") if x.strip()]
    judges = [j.strip() for j in (a.judge or "").split(",") if j.strip()]
    sys.exit(asyncio.run(main([c.upper() for c in a.convs], a.real_sixt, judges, a.label, a.with_fallback)))
