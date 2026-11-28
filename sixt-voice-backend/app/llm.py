"""LLM clients. Both implement:  async stream(messages, tools) -> AsyncIterator[LLMEvent]

OpenAICompatLLM  : streaming /chat/completions with tool calls (Sixt gateway).
ScriptedLLM      : deterministic rule-based fake, for testing the plumbing
                   without any network. NOT intelligent; real behavior comes
                   from the gateway model + the system prompt.
"""
from __future__ import annotations

import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import AsyncIterator

import httpx

from .config import Config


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
            base_url=cfg.llm_base_url, headers=headers,
            timeout=httpx.Timeout(connect=5, read=60, write=10, pool=5))

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[LLMEvent]:
        payload = {
            "model": self.cfg.llm_model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "stream": True,
            "temperature": self.cfg.llm_temperature,
        }
        calls: dict[int, dict] = {}
        try:
            async with self.client.stream("POST", "/chat/completions", json=payload) as r:
                if r.status_code >= 400:
                    body = (await r.aread()).decode(errors="replace")[:500]
                    raise LLMError(f"gateway {r.status_code}: {body}")
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if not chunk.get("choices"):
                        continue
                    delta = chunk["choices"][0].get("delta") or {}
                    if delta.get("content"):
                        yield LLMEvent("text", text=delta["content"])
                    for tc in delta.get("tool_calls") or []:
                        slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["arguments"] += fn["arguments"]
        except httpx.HTTPError as e:
            raise LLMError(f"gateway connection problem: {e}") from e
        if calls:
            out = []
            for i in sorted(calls):
                c = calls[i]
                out.append({"id": c["id"] or f"call_{uuid.uuid4().hex[:8]}", "name": c["name"],
                            "arguments": c["arguments"] or "{}"})
            yield LLMEvent("tool_calls", tool_calls=out)

    async def close(self):
        await self.client.aclose()


# --------------------------------------------------------------------------
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
PLACES = ["munich airport", "frankfurt airport", "munich", "frankfurt", "berlin", "hamburg",
          "salzburg", "innsbruck", "stuttgart", "cologne"]


def _next_weekday(name: str, after: datetime) -> datetime:
    delta = (WEEKDAYS.index(name) - after.weekday()) % 7 or 7
    return (after + timedelta(days=delta)).replace(hour=10, minute=0, second=0, microsecond=0)


class ScriptedLLM:
    """Tiny rule-based stand-in. Reads the draft out of the system prompt."""

    def __init__(self, latency: float = 1.0):
        self.latency = latency

    async def _say(self, text: str) -> AsyncIterator[LLMEvent]:
        for w in re.findall(r"\S+\s*", text):
            await asyncio.sleep(0.02 * self.latency)
            yield LLMEvent("text", text=w)

    @staticmethod
    def _call(name: str, args: dict) -> LLMEvent:
        return LLMEvent("tool_calls", tool_calls=[{"id": f"call_{uuid.uuid4().hex[:8]}", "name": name,
                                                   "arguments": json.dumps(args)}])

    @staticmethod
    def _multi(calls: list[tuple[str, dict]]) -> LLMEvent:
        return LLMEvent("tool_calls", tool_calls=[
            {"id": f"call_{uuid.uuid4().hex[:8]}", "name": n, "arguments": json.dumps(a)} for n, a in calls])

    def _parse(self, text: str, draft: dict) -> dict:
        t = text.lower()
        f: dict = {}
        cities = sorted([(t.find(p), p) for p in PLACES if p in t])
        # drop "munich" if "munich airport" matched at the same spot
        cities = [c for c in cities if not any(o != c and o[0] == c[0] and len(o[1]) > len(c[1]) for o in cities)]
        if cities and not draft.get("pickup_location"):
            f["pickup_location"] = cities[0][1].title()
        m = re.search(r"\b(?:to|drop(?:ping)?(?: it)?(?: off)? (?:in|at))\s+(" + "|".join(PLACES) + r")\b", t)
        if m and m.group(1).title() != (f.get("pickup_location") or draft.get("pickup_location") or "").title():
            f["dropoff_location"] = m.group(1).title()
        elif len(cities) > 1 and cities[1][1] != cities[0][1] and not draft.get("dropoff_location"):
            f["dropoff_location"] = cities[1][1].title()

        now = datetime.now()
        tm = re.search(r"\bat (\d{1,2})(?::(\d\d))?\s*(am|pm)?", t)
        hour, minute = 10, 0
        if tm:
            hour, minute = int(tm.group(1)), int(tm.group(2) or 0)
            if tm.group(3) == "pm" and hour < 12:
                hour += 12
        found = [(t.find(w), w) for w in WEEKDAYS if w in t]
        if "tomorrow" in t:
            found.append((t.find("tomorrow"), "tomorrow"))
        found.sort()
        have_pick = draft.get("pickup_at")
        dates = []
        for _, w in found:
            d = (now + timedelta(days=1)) if w == "tomorrow" else _next_weekday(w, now)
            dates.append(d.replace(hour=hour, minute=minute))
        if "weekend" in t and not dates:
            fri = _next_weekday("friday", now).replace(hour=17)
            dates = [fri, (fri + timedelta(days=2)).replace(hour=18)]
        dur = re.search(r"for (\d+) days?", t)
        if dates:
            if not have_pick:
                f["pickup_at"] = dates[0].strftime("%Y-%m-%dT%H:%M")
                if len(dates) > 1:
                    d1 = dates[1] if dates[1] > dates[0] else dates[1] + timedelta(days=7)
                    f["dropoff_at"] = d1.strftime("%Y-%m-%dT%H:%M")
            else:
                d1 = dates[-1]
                if d1 <= datetime.fromisoformat(have_pick):
                    d1 += timedelta(days=7)
                f["dropoff_at"] = d1.strftime("%Y-%m-%dT%H:%M")
        if dur and (f.get("pickup_at") or have_pick):
            p = datetime.fromisoformat(f.get("pickup_at") or have_pick)
            f["dropoff_at"] = (p + timedelta(days=int(dur.group(1)))).strftime("%Y-%m-%dT%H:%M")

        trip: dict = {}
        if "ski" in t or "snowboard" in t:
            trip.update(purpose="ski trip", luggage="ski gear")
        if "friends" in t:
            trip["party"] = "group of friends"
        if "family" in t or "kids" in t:
            trip["party"] = "family"
        if "business" in t or "meeting" in t:
            trip["purpose"] = "business"
        if trip:
            f["trip"] = trip
        for cls in ("convertible", "suv", "electric", "compact", "premium", "van"):
            if cls in t:
                f["vehicle_class"] = {"suv": "SUV"}.get(cls, cls.title())
        if "manual" in t:
            f["transmission"] = "manual"
        return f

    QUESTIONS = {
        "pickup_location": "Where would you like to pick it up?",
        "pickup_at": "When do you need it?",
        "dropoff_at": "And when will you bring it back?",
    }

    async def stream(self, messages: list[dict], tools: list[dict]) -> AsyncIterator[LLMEvent]:
        await asyncio.sleep(0.15 * self.latency)  # fake time-to-first-token
        sysmsg = messages[0]["content"]
        draft = json.loads(re.search(r"<draft>(.*?)</draft>", sysmsg, re.S).group(1))
        missing = json.loads(re.search(r"<missing>(.*?)</missing>", sysmsg, re.S).group(1))
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        turn = messages[last_user + 1:]
        user_text = messages[last_user]["content"]

        # ---- first step of the turn
        if not turn:
            f = self._parse(user_text, draft)
            if not f and re.fullmatch(r"\s*(yes|yeah|yep|ok|okay|sure|sounds good|go ahead)\W*", user_text.lower()):
                if draft.get("status") == "quoted":
                    async for e in self._say("Great, setting it up."):
                        yield e
                    yield self._call("create_draft_booking", {})
                    return
                if "pickup_location" in missing:
                    f = {"pickup_location": "Munich Airport"}
            if f:
                async for e in self._say("Got it. "):
                    yield e
                yield self._call("update_booking_draft", f)
                return
            if draft.get("status") == "awaiting_confirmation":
                async for e in self._say("Everything's ready. Just tap Confirm when you're happy."):
                    yield e
                return
            q = self.QUESTIONS[missing[0]] if missing else "Anything you'd like to change?"
            async for e in self._say(q):
                yield e
            return

        # ---- follow-up steps (after tool results)
        results = {m["name"]: json.loads(m["content"]) for m in turn if m["role"] == "tool"}
        last = turn[-1]
        name = last.get("name")

        if name == "update_booking_draft":
            r = results["update_booking_draft"]
            if r.get("errors"):
                async for e in self._say("Sorry, I didn't catch those dates. Could you say them again?"):
                    yield e
                return
            if r["missing"]:
                async for e in self._say(self.QUESTIONS[r["missing"][0]]):
                    yield e
                return
            async for e in self._say("Perfect. Let me see what fits that trip. "):
                yield e
            yield self._multi([("get_trip_context", {}), ("search_vehicles", {})])
            return

        if name in ("search_vehicles", "get_trip_context") and "search_vehicles" in results:
            offers = results["search_vehicles"].get("offers", [])
            ctx = results.get("get_trip_context", {})
            weather = (ctx.get("weather") or {}) if isinstance(ctx, dict) else {}
            snow = isinstance(weather, dict) and weather.get("condition") == "snow"
            pick = next((o for o in offers if snow and o["drivetrain"] == "AWD"), offers[0] if offers else None)
            if not pick:
                async for e in self._say("I couldn't find anything for those dates. Want to try different ones?"):
                    yield e
                return
            why = "There's snow in the forecast, so " if snow else ""
            async for e in self._say(f"{why}I'd go with the {pick['model']}. "):
                yield e
            extras = ["snow_chains"] if snow else []
            yield self._call("get_quote", {"offer_id": pick["offer_id"], "extras": extras})
            return

        if name == "get_quote":
            q = results["get_quote"]
            async for e in self._say(f"That comes to about {round(q['total'])} euros with free cancellation. I'll set it up."):
                yield e
            yield self._call("create_draft_booking", {})
            return

        if name == "create_draft_booking":
            async for e in self._say("All set. Take a look and tap Confirm when you're ready."):
                yield e
            return

        async for e in self._say("Okay."):
            yield e


def make_llm(cfg: Config):
    if cfg.llm_mode == "openai":
        missing = [
            name for name, value in (
                ("LLM_BASE_URL", cfg.llm_base_url),
                ("LLM_MODEL", cfg.llm_model),
                ("LLM_API_KEY", cfg.llm_api_key),
            ) if not value
        ]
        if missing:
            if len(missing) == 1:
                listed = missing[0]
            else:
                listed = ", ".join(missing[:-1]) + ", and " + missing[-1]
            raise SystemExit(f"LLM_MODE=openai needs {listed}")
        return OpenAICompatLLM(cfg)
    return ScriptedLLM(latency=cfg.mock_latency)
