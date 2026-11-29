"""Live voice regression: runs conversations A-F against the REAL gateway LLM (from .env).

SIXT is mocked by default (fast, no load on the stage MCP); pass --real-sixt to use the stage MCP.
Prints each transcript and PASS/FAIL checks. Costs roughly 40-60 LLM requests; don't run during the demo.

    .venv/Scripts/python.exe scripts/voice_regression.py            # all
    .venv/Scripts/python.exe scripts/voice_regression.py A D        # some
"""
from __future__ import annotations

import argparse
import io
import asyncio
import dataclasses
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


class Conv:
    def __init__(self, cfg, llm, language="en"):
        self.events: list[dict] = []

        async def send(ev):
            self.events.append(ev)

        self.s = VoiceSession(llm, make_backend(cfg), send, cfg, context=ContextService(cfg))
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
        print(f"  USER: {text}")
        print(f"  SIXT: {' '.join(said)}   [{int((time.perf_counter() - t0) * 1000)} ms]")
        for g in guards:
            print(f"        guard {g}")
        if VERBOSE:
            for e in self.events:
                if e["type"] == "tool_call":
                    print(f"        tool {e['name']} {e.get('args')}")
        return said

    @property
    def trip(self):
        return self.s.trip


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
    await c.s.close()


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
    await c.s.close()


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
    await c.s.close()


async def conv_D(cfg, llm):
    print("\nD - ambiguous date")
    c = Conv(cfg, llm)
    await c.start()
    said = await c.say("I need a car next Friday.")
    meta = c.trip.slot_meta.get("pickup_at") or {}
    check("D", "date not taken as fact", c.trip.pickup_at is None or meta.get("ambiguous"), f"{c.trip.pickup_at} {meta}")
    check("D", "asks a clarifying question", bool(questions(said)), " ".join(said))
    check("D", "no search on an unclear date", not any(e["type"] == "offers" for e in c.events))
    await c.s.close()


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
    await c.s.close()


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
        await c.s.close()


CONVS = {"A": conv_A, "B": conv_B, "C": conv_C, "D": conv_D, "E": conv_E, "F": conv_F}


async def main(which: list[str], real_sixt: bool) -> int:
    cfg = load_config()
    if cfg.llm_mode != "openai":
        print("LLM_MODE must be openai in .env for a live run")
        return 2
    cfg = dataclasses.replace(cfg, store_path=":memory:", context_mode="offline",
                              mcp_mode=cfg.mcp_mode if real_sixt else "mock", mock_latency=0.2)
    llm = make_llm(cfg)
    print(f"model={cfg.llm_model} opener={cfg.opener_model or '-'} sixt={cfg.mcp_mode}")
    try:
        for k in which:
            await CONVS[k](cfg, llm)
    finally:
        if hasattr(llm, "close"):
            await llm.close()
    failed = [r for r in RESULTS if not r[2]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    for conv, name, _ in failed:
        print(f"  FAIL {conv}: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("convs", nargs="*", default=list(CONVS))
    ap.add_argument("--real-sixt", action="store_true")
    ap.add_argument("-v", action="store_true", help="print tool calls")
    a = ap.parse_args()
    sys.exit(asyncio.run(main([c.upper() for c in a.convs], a.real_sixt)))
