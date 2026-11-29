"""LLM clients. Both implement:  async stream(messages, tools) -> AsyncIterator[LLMEvent]

OpenAICompatLLM  : streaming /chat/completions with tool calls (SIXT HackaTUM gateway,
                   OpenAI-compatible; model configured via LLM_MODEL).
ScriptedLLM      : deterministic rule-based fake, for tests and offline demos.
                   NOT intelligent; real behaviour comes from the gateway model + app/prompt.py.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import AsyncIterator

import httpx

from .config import Config


log = logging.getLogger("llm")


@dataclass
class LLMEvent:
    kind: str  # "text" | "tool_calls"
    text: str = ""
    tool_calls: list[dict] = field(default_factory=list)  # [{id, name, arguments(str)}]


class LLMError(Exception):
    pass


# --------------------------------------------------------------------------
class OpenAICompatLLM:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        headers = {"Content-Type": "application/json", **cfg.llm_extra_headers}
        if cfg.llm_api_key:
            scheme = f"{cfg.llm_auth_scheme} " if cfg.llm_auth_scheme else ""
            headers[cfg.llm_auth_header] = f"{scheme}{cfg.llm_api_key}"
        self.client = httpx.AsyncClient(
            base_url=cfg.llm_base_url,
            headers=headers,
            timeout=httpx.Timeout(connect=5, read=60, write=10, pool=5),
        )
        # Per-instance state: models that rejected temperature, and request timestamps for RPM pacing
        self._no_temperature: set[str] = set()
        self._sent: deque[float] = deque()
        self._pace_lock = asyncio.Lock()
        self.last_model: str | None = None  # the model that actually answered the latest request

    async def __aenter__(self) -> "OpenAICompatLLM":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.close()

    @staticmethod
    def parse_model(spec: str) -> tuple[str, str | None]:
        """'gpt-5-mini@minimal' -> ('gpt-5-mini', 'minimal'): optional reasoning effort per model."""
        name, _, effort = (spec or "").partition("@")
        return name, (effort or None)

    def _payload(self, model_spec: str, messages: list[dict], tools: list[dict]) -> dict:
        model, effort = self.parse_model(model_spec)
        effort = effort or self.cfg.llm_reasoning_effort or None
        payload: dict = {"model": model, "messages": messages, "stream": True}
        if tools:
            payload.update(tools=tools, tool_choice="auto")
        if model not in self._no_temperature:
            payload["temperature"] = self.cfg.llm_temperature
        if effort and effort != "default":
            payload["reasoning_effort"] = effort
        return payload

    # ---- client-side pacing: the gateway key allows ~60 requests/min shared by the whole team
    async def _pace(self) -> None:
        rpm = self.cfg.llm_rpm
        if rpm <= 0:
            return
        async with self._pace_lock:
            now = time.monotonic()
            while self._sent and now - self._sent[0] > 60.0:
                self._sent.popleft()
            if len(self._sent) >= rpm:
                wait_s = max(0.0, 60.0 - (now - self._sent[0])) + 0.05
                await asyncio.sleep(wait_s)
                now = time.monotonic()
                while self._sent and now - self._sent[0] > 60.0:
                    self._sent.popleft()
            self._sent.append(time.monotonic())

    async def stream(
        self,
        messages: list[dict],
        tools: list[dict],
        model: str | None = None,
    ) -> AsyncIterator[LLMEvent]:
        """Streams one step. Before any token is out: retries 429 briefly, falls back to
        LLM_FALLBACK_MODELS on 5xx / model errors / connection problems (voice must not go silent)."""
        primary = model or self.cfg.llm_model
        specs = [primary] + [m for m in self.cfg.llm_fallback_models if m and m != primary]
        last_err: Exception | None = None

        for n, spec in enumerate(specs):
            if not spec:
                continue
            if n:
                # A fallback is a quality downgrade nobody asked for: never let it happen silently.
                log.warning("LLM fallback: '%s' failed (%s); answering with '%s'", specs[n - 1], last_err, spec)
            self.last_model = spec
            payload = self._payload(spec, messages, tools)
            started = False
            calls: dict[int, dict] = {}
            try:
                for attempt in range(4):
                    calls.clear()
                    await self._pace()
                    async with self.client.stream("POST", "/chat/completions", json=payload) as r:
                        if r.status_code >= 400:
                            body = (await r.aread()).decode(errors="replace")[:500]
                            if r.status_code == 400 and "temperature" in body and "temperature" in payload:
                                self._no_temperature.add(payload["model"])
                                payload.pop("temperature")
                                continue
                            if r.status_code == 429 and attempt < 2:
                                await asyncio.sleep(1.0 + attempt)
                                continue
                            raise LLMError(f"gateway {r.status_code} ({payload['model']}): {body}")
                        async for ev in self._read(r, calls):
                            started = True
                            yield ev
                        break
            except httpx.HTTPError as e:
                last_err = LLMError(f"gateway connection problem ({payload['model']}): {e}")
                if started:
                    raise last_err from e
                continue
            except LLMError as e:
                last_err = e
                if started:
                    raise
                continue

            if calls:
                out = []
                for i in sorted(calls):
                    c = calls[i]
                    args = c["arguments"]
                    if not isinstance(args, str):
                        args = json.dumps(args)
                    out.append(
                        {
                            "id": c["id"] or f"call_{uuid.uuid4().hex[:8]}",
                            "name": c["name"],
                            "arguments": args or "{}",
                        }
                    )
                yield LLMEvent("tool_calls", tool_calls=out)
            return

        raise last_err or LLMError("no model available")

    @staticmethod
    async def _read(r, calls: dict[int, dict]) -> AsyncIterator[LLMEvent]:
        async for line in r.aiter_lines():
            if not line.startswith("data:"):
                continue
            data = line.removeprefix("data:").strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            if delta.get("content"):
                yield LLMEvent("text", text=delta["content"])
            for tc in delta.get("tool_calls") or []:
                slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["name"] += fn["name"]
                if fn.get("arguments") is not None:
                    arg_chunk = fn["arguments"]
                    slot["arguments"] += arg_chunk if isinstance(arg_chunk, str) else json.dumps(arg_chunk)

    async def close(self) -> None:
        await self.client.aclose()


# --------------------------------------------------------------------------
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
PICKUP_PLACES = [
    "munich airport",
    "frankfurt airport",
    "munich",
    "frankfurt",
    "berlin",
    "hamburg",
    "stuttgart",
    "cologne",
    "salzburg",
    "innsbruck",
]
DEST_PLACES = [
    "florence",
    "milan",
    "rome",
    "venice",
    "verona",
    "lake garda",
    "bologna",
    "salzburg",
    "innsbruck",
    "vienna",
    "zurich",
    "paris",
    "prague",
    "berlin",
    "hamburg",
    "italy",
    "austria",
    "switzerland",
    "france",
    "tuscany",
]
BRANDS = ["bmw", "audi", "mercedes", "vw", "volkswagen", "mini", "porsche", "tesla", "skoda", "volvo"]
YES = r"\s*(yes|yeah|yep|ok|okay|sure|sounds good|go ahead|do it|perfect|great|book it|let's do it)\b.*"
NO = r"\s*(no|nope|no thanks|skip|not needed|without)\b.*"


def _next_weekday(name: str, after: datetime) -> datetime:
    delta = (WEEKDAYS.index(name) - after.weekday()) % 7 or 7
    return (after + timedelta(days=delta)).replace(hour=10, minute=0, second=0, microsecond=0)


def _hour(h: str, m: str | None, ampm: str | None) -> tuple[int, int]:
    hour, minute = int(h), int(m or 0)
    if ampm == "pm" and hour < 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    return hour, minute


class ScriptedLLM:
    """Deterministic, rule-based stand-in that drives the journey tools. NOT intelligent:
    it exists so tests and offline demos exercise the real plumbing. Real behaviour
    comes from the gateway model + app/prompt.py."""

    def __init__(self, latency: float = 1.0):
        self.latency = latency

    async def _say(self, text: str) -> AsyncIterator[LLMEvent]:
        for w in re.findall(r"\S+\s*", text):
            await asyncio.sleep(0.02 * self.latency)
            yield LLMEvent("text", text=w)

    @staticmethod
    def _multi(calls: list[tuple[str, dict]]) -> LLMEvent:
        return LLMEvent(
            "tool_calls",
            tool_calls=[
                {"id": f"call_{uuid.uuid4().hex[:8]}", "name": n, "arguments": json.dumps(a)}
                for n, a in calls
            ],
        )

    # ------------------------------------------------------------------ understanding
    def _parse(self, text: str, trip: dict) -> dict:
        t = text.lower()
        f: dict = {}
        now = datetime.now()

        def first(places: list[str]) -> list[tuple[int, str]]:
            hits = []
            for p in places:
                for m in re.finditer(rf"\b{re.escape(p)}\b", t):
                    hits.append((m.start(), p))
            hits.sort(key=lambda x: (x[0], -len(x[1])))
            out = []
            for pos, p in hits:
                if not any(q <= pos < q + len(pp) for q, pp in out):
                    out.append((pos, p))
            return out

        dest = re.search(
            r"\b(?:to|in|towards|visit(?:ing)?|heading to|going to)\s+(" + "|".join(DEST_PLACES) + r")\b",
            t,
        )
        if dest:
            f["destination"] = dest.group(1).title()
        origin = re.search(
            r"\b(?:from|at|pick(?:ing)? (?:it )?up (?:at|in|from)?)\s*(" + "|".join(PICKUP_PLACES) + r")\b",
            t,
        )
        if origin and not trip.get("pickup_location"):
            f["pickup_location"] = origin.group(1).title()
        elif not trip.get("pickup_location"):
            for pos, p in first(PICKUP_PLACES):
                if dest and dest.start(1) <= pos < dest.end(1):
                    continue
                f["pickup_location"] = p.title()
                break
        drop = re.search(
            r"\b(?:drop(?:ping)?(?: it)?(?: off)?|return(?: it)?) (?:in|at)\s+("
            + "|".join(PICKUP_PLACES + DEST_PLACES)
            + r")\b",
            t,
        )
        if drop:
            f["dropoff_location"] = drop.group(1).title()

        mentions: list[datetime] = []
        for m in re.finditer(
            r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow)\b"
            r"(?:\s+(?:at\s+)?(\d{1,2})(?::(\d\d))?\s*(am|pm)?)?",
            t,
        ):
            day = (
                (now + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
                if m.group(1) == "tomorrow"
                else _next_weekday(m.group(1), now)
            )
            if m.group(2) and (m.group(4) or " at " in m.group(0) or ":" in m.group(0)):
                h, mi = _hour(m.group(2), m.group(3), m.group(4))
                day = day.replace(hour=h, minute=mi)
            mentions.append(day)

        lone = re.search(r"\bat (\d{1,2})(?::(\d\d))?\s*(am|pm)\b", t)
        if lone and mentions and mentions[0].hour == 10:
            h, mi = _hour(lone.group(1), lone.group(2), lone.group(3))
            mentions[0] = mentions[0].replace(hour=h, minute=mi)

        have_pick = trip.get("pickup_at")
        if "weekend" in t and not mentions and not have_pick:
            fri = _next_weekday("friday", now).replace(hour=17)
            mentions = [fri, (fri + timedelta(days=2)).replace(hour=18)]

        if mentions:
            if not have_pick:
                f["pickup_at"] = mentions[0].strftime("%Y-%m-%dT%H:%M")
                if len(mentions) > 1:
                    d1 = mentions[1] if mentions[1] > mentions[0] else mentions[1] + timedelta(days=7)
                    f["dropoff_at"] = d1.strftime("%Y-%m-%dT%H:%M")
            else:
                d1 = mentions[-1]
                p = datetime.fromisoformat(have_pick)
                if d1.date() == p.date() or d1 <= p:
                    d1 += timedelta(days=7)
                if d1.hour == 10 and re.search(r"\b(back|return)", t):
                    d1 = d1.replace(hour=p.hour)
                f["dropoff_at"] = d1.strftime("%Y-%m-%dT%H:%M")

        dur = re.search(r"for (\d+) days?", t)
        if dur and (f.get("pickup_at") or have_pick):
            p = datetime.fromisoformat(f.get("pickup_at") or have_pick)
            f["dropoff_at"] = (p + timedelta(days=int(dur.group(1)))).strftime("%Y-%m-%dT%H:%M")

        travellers: dict = {}
        if re.search(r"\b(boyfriend|girlfriend|wife|husband|partner|friend)\b", t):
            travellers["adults"] = 2
        kids = re.search(r"(\d+) (?:kids|children)", t)
        if kids or re.search(r"\b(kids|children|family)\b", t):
            travellers["children"] = int(kids.group(1)) if kids else 2
            travellers.setdefault("adults", 2)
        pets = [p for p in ("dog", "cat") if re.search(rf"\b{p}s?\b", t)]
        if pets:
            travellers["pets"] = pets
        if travellers:
            f["travellers"] = travellers

        pref: dict = {}
        brands = [b for b in BRANDS if re.search(rf"\b{b}\b", t)]
        if brands:
            pref["brands"] = [b.upper() if len(b) <= 3 else b.title() for b in brands]
        for w, c in (
            ("comfortable", "comfortable"),
            ("comfort", "comfortable"),
            ("sporty", "sporty"),
            ("cheap", "economical"),
            ("luxury", "luxury"),
        ):
            if w in t:
                pref["comfort"] = c
                break
        budget = re.search(r"(?:budget|under|max(?:imum)?)\D{0,10}(\d{2,5})", t)
        if budget:
            pref["budget_total"] = float(budget.group(1))
        if pref:
            f["preferences"] = pref

        fl = re.search(r"\b([A-Z]{2}\s?\d{3,4})\b", text)
        if fl:
            f["flight_number"] = fl.group(1)

        trip_soft: dict = {}
        if "ski" in t or "snowboard" in t:
            trip_soft.update(purpose="ski trip", luggage="ski gear")
        if "business" in t or "meeting" in t:
            trip_soft["purpose"] = "business"
        if pets and travellers.get("adults") == 2:
            trip_soft["party"] = "couple with a " + pets[0]
        if trip_soft:
            f["trip"] = trip_soft

        for cls in ("convertible", "suv", "electric", "wagon", "van"):
            if re.search(rf"\b{cls}\b", t):
                f["vehicle_class"] = {"suv": "SUV"}.get(cls, cls.title())
        if "manual" in t:
            f["transmission"] = "manual"
        return f

    @staticmethod
    def _question(missing: list[str]) -> str:
        m = set(missing)
        if m == {"pickup_location", "pickup_at", "dropoff_at"}:
            return "Where should I have the car ready, and when do you want to pick it up and bring it back?"
        if m == {"pickup_location", "dropoff_at"}:
            return "Where should I have it ready, and when will you bring it back?"
        if m == {"pickup_location", "pickup_at"}:
            return "Where should I have it ready, and when do you want to pick it up?"
        if m == {"pickup_at", "dropoff_at"}:
            return "When do you want to pick it up, and when are you back?"
        if m == {"pickup_location"}:
            return "Where should I have the car ready for you?"
        if m == {"pickup_at"}:
            return "When would you like to pick it up?"
        return "And when will you bring it back?"

    @staticmethod
    def _last_recs(messages: list[dict]) -> list[dict]:
        for m in reversed(messages):
            if m.get("role") == "tool" and m.get("name") in ("select_vehicle", "get_recommendations"):
                try:
                    return json.loads(m["content"]).get("recommendations") or []
                except (json.JSONDecodeError, AttributeError, TypeError):
                    return []
        return []

    @staticmethod
    def _offered(recs: list[dict]) -> list[dict]:
        """The (at most two) paid recommendations the scripted agent actually spoke about."""
        return [
            r
            for r in recs
            if r.get("needs_yes") and (r.get("action") or {}).get("kind") in ("add_addon", "select_mileage")
        ][:2]

    @staticmethod
    def _extract_tag_json(sysmsg: str, tag: str, default: Any) -> Any:
        m = re.search(rf"<{re.escape(tag)}>(.*?)</{re.escape(tag)}>", sysmsg, re.S)
        if not m:
            return default
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            return default

    # ------------------------------------------------------------------ dialogue policy
    async def stream(
        self,
        messages: list[dict],
        tools: list[dict],
        model: str | None = None,
    ) -> AsyncIterator[LLMEvent]:
        await asyncio.sleep(0.15 * self.latency)  # fake time-to-first-token
        sysmsg = (messages[0].get("content") if messages and messages[0].get("role") == "system" else "") or ""
        trip = self._extract_tag_json(sysmsg, "trip", {})
        missing = self._extract_tag_json(sysmsg, "missing", [])

        user_indices = [i for i, m in enumerate(messages) if m.get("role") == "user"]
        if not user_indices:
            async for e in self._say("Okay."):
                yield e
            return
        last_user = user_indices[-1]
        turn = messages[last_user + 1 :]
        user_text = messages[last_user].get("content") or ""
        low = user_text.lower()

        # ---- first step of the turn
        if not turn:
            f = self._parse(user_text, trip)
            recs = self._offered(self._last_recs(messages))
            if trip.get("status") == "quoted":
                if re.fullmatch(YES, low):
                    async for e in self._say("Great, adding that. "):
                        yield e
                    cfg: dict = {}
                    for r in recs:
                        a = r.get("action") or {}
                        if a.get("kind") == "select_mileage":
                            cfg["mileage"] = "unlimited"
                        elif a.get("code"):
                            cfg.setdefault("addons", []).append(a["code"])
                    yield self._multi(
                        [
                            ("update_trip", {"accept_recommendations": [r["id"] for r in recs if r.get("id")]}),
                            ("configure_booking", cfg),
                        ]
                    )
                    return
                if re.fullmatch(NO, low) and not f:
                    async for e in self._say("No problem, leaving those out. "):
                        yield e
                    yield self._multi(
                        [
                            ("update_trip", {"reject_recommendations": [r["id"] for r in recs if r.get("id")]}),
                            ("configure_booking", {}),
                        ]
                    )
                    return
            if trip.get("status") == "awaiting_confirmation" and not f:
                async for e in self._say("Everything's ready. Just tap Confirm when you're happy."):
                    yield e
                return
            if trip.get("status") == "confirmed" and re.search(
                r"\b(pick ?up|where|keys|check.?in|documents|return)\b", low
            ):
                yield self._multi([("get_journey_info", {})])
                return
            if f:
                ack = "Got it. "
                if (f.get("preferences") or {}).get("brands") and (f.get("travellers") or {}).get("pets"):
                    ack = f"Lovely. I'll focus on {f['preferences']['brands'][0]}s with room for everyone and the dog. "
                async for e in self._say(ack):
                    yield e
                calls: list[tuple[str, dict]] = [("update_trip", f)]
                merged_missing = [m for m in missing if not f.get(m)]
                if (
                    f.get("destination")
                    or trip.get("destination")
                    or trip.get("pickup_location")
                    or f.get("pickup_location")
                ):
                    calls.append(("get_trip_context", {}))
                if not merged_missing:
                    calls += [("search_vehicles", {}), ("get_recommendations", {})]
                yield self._multi(calls)
                return
            async for e in self._say(self._question(missing) if missing else "Anything you'd like to change?"):
                yield e
            return

        # ---- follow-up steps (after tool results)
        results: dict[str, dict] = {}
        for m in turn:
            if m.get("role") == "tool" and m.get("name"):
                try:
                    results[m["name"]] = json.loads(m["content"])
                except (json.JSONDecodeError, TypeError):
                    results[m["name"]] = {}
        names = set(results)

        if "configure_booking" in names:
            r = results["configure_booking"]
            if r.get("error"):
                async for e in self._say("Hmm, I couldn't finalise that. Let me know what you'd like to change."):
                    yield e
                return
            total = r.get("total", "the agreed amount")
            async for e in self._say(
                f"Here's the final summary: {total} in total, payment at pickup. Tap Confirm when you're happy."
            ):
                yield e
            return

        if "select_vehicle" in names:
            r = results["select_vehicle"]
            if r.get("error"):
                async for e in self._say("That car just went, let me look again."):
                    yield e
                yield self._multi([("search_vehicles", {})])
                return
            recs = self._offered(r.get("recommendations") or [])
            if recs:
                bits = [f"{x['title'].lower()} for about {round(x.get('cost_delta') or 0)} euros" for x in recs]
                async for e in self._say(
                    "I've held it for you. I'd also suggest " + " and ".join(bits) + ". Shall I add that?"
                ):
                    yield e
                return
            yield self._multi([("configure_booking", {})])
            return

        if "update_trip" in names and "search_vehicles" not in names:
            r = results["update_trip"]
            if r.get("errors") and not r.get("changed"):
                async for e in self._say("Sorry, I didn't catch those dates. Could you say them again?"):
                    yield e
                return
            if r.get("missing"):
                async for e in self._say(self._question(r["missing"])):
                    yield e
                return
            if r.get("invalidated") or "search_vehicles" not in names:
                async for e in self._say("Perfect. Let me see what fits. "):
                    yield e
                yield self._multi([("search_vehicles", {}), ("get_trip_context", {}), ("get_recommendations", {})])
                return

        if "search_vehicles" in names:
            s = results["search_vehicles"]
            offers = s.get("offers") or []
            if s.get("error") or not offers:
                async for e in self._say("I couldn't find anything for those dates. Want to try different ones?"):
                    yield e
                return
            pick = offers[0]
            why = f", {pick['reasons'][0]}" if pick.get("reasons") else ""
            ctx = results.get("get_trip_context") or {}
            route = ctx.get("route") or {}
            lead = (
                f"It's about {route['duration_h']} hours to {route['to']}. "
                if route.get("duration_h") and route.get("to")
                else ""
            )
            async for e in self._say(
                f"{lead}I'd go with the {pick['title']}{why}. That's {round(pick.get('total') or 0)} euros. "
            ):
                yield e
            yield self._multi([("select_vehicle", {"offer_id": pick["offer_id"]})])
            return

        if "get_journey_info" in names:
            j = results["get_journey_info"]
            instruction = ((j.get("pickup") or {}).get("instruction")) if isinstance(j, dict) else None
            async for e in self._say(instruction or "Your pickup details are ready."):
                yield e
            return

        async for e in self._say("Okay."):
            yield e


def make_llm(cfg: Config):
    if cfg.llm_mode == "openai":
        missing = [
            name
            for name, value in (
                ("LLM_BASE_URL", cfg.llm_base_url),
                ("LLM_MODEL", cfg.llm_model),
                ("LLM_API_KEY", cfg.llm_api_key),
            )
            if not value
        ]
        if missing:
            if len(missing) == 1:
                listed = missing[0]
            else:
                listed = ", ".join(missing[:-1]) + ", and " + missing[-1]
            raise SystemExit(f"LLM_MODE=openai needs {listed}")
        return OpenAICompatLLM(cfg)
    return ScriptedLLM(latency=cfg.mock_latency)