"""Background listening agent.

While the customer is still talking, partial STT transcripts arrive. A fast model reads the transcript so far
and extracts trip facts (places, dates, party, pets, brand, budget...). They are written into the TripState
as *provisional* values, which immediately starts the SIXT vehicle search and weather/route lookups in the
background (ToolRuntime.prefetch). When the customer finishes, the main agent already has the facts and the
search results are done or nearly done.

Safety rules:
  - Only fields that are still empty, or that this listener itself set earlier, are touched. Anything the main
    agent or the customer's UI edits is never overwritten.
  - Only while the booking is still being collected (no quote/selection yet) and no turn is running.
  - Best effort: any failure is swallowed; the normal turn works without it.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:  # pragma: no cover
    from .orchestrator import VoiceSession

log = logging.getLogger("listener")

PROMPT = """You extract car-rental trip facts from a live, possibly unfinished speech transcript. Output ONE JSON object and nothing else.
The transcript is noisy speech recognition: repair obvious mishearings from context (someone bringing a "makeup", "cap" or "gat" on a trip almost certainly means a cat; pets can be cat, dog, rabbit...). Include only facts the customer actually said. Never guess, never fill defaults. Omit unknown keys.
Now: {now}. Dates are ISO local like 2026-12-04T17:00. Resolve relative dates against Now ("tomorrow", "next Monday"); if only a day is given use 10:00. "This weekend" = {weekend}. Never output a time in the past.
Keys: destination (where they drive to), pickup_location (SIXT branch/airport/city where they take the car), dropoff_location (only if returned elsewhere), pickup_at, dropoff_at, vehicle_class (SUV|Wagon|Sedan|Convertible|Van|Electric|Premium, only if asked), transmission (automatic|manual), driver_age (int), flight_number, adults (int, including the speaker; "my boyfriend/wife" means 2), children (int), pets (list, e.g. ["dog"]), brands (list, only if they said they want or only drive a brand), comfort (comfortable|sporty|economical|luxury|spacious), budget_total (number, EUR), extras (list: additional_driver|child_seat|cross_border|ski_rack|winter_tyres|gps), purpose, vibe.
Already known (do not repeat unchanged): {known}
Transcript: {text}"""


def _weekend(now: datetime) -> str:
    """Deterministic 'this weekend' so the small model never does calendar maths."""
    from datetime import timedelta
    if now.weekday() >= 4:  # Fri evening .. Sun: start at the next full hour, end Sunday 18:00
        start = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        sunday = now + timedelta(days=(6 - now.weekday()))
        if now.weekday() == 4 and now.hour < 17:
            start = now.replace(hour=17, minute=0, second=0, microsecond=0)
    else:
        start = (now + timedelta(days=4 - now.weekday())).replace(hour=17, minute=0, second=0, microsecond=0)
        sunday = now + timedelta(days=6 - now.weekday())
    end = sunday.replace(hour=18, minute=0, second=0, microsecond=0)
    if end <= start:
        end = start + timedelta(days=1)
    return f"from {start:%Y-%m-%dT%H:%M} to {end:%Y-%m-%dT%H:%M}"


class ListenerAgent:
    MIN_CHARS = 14
    MIN_GAP_S = 0.35

    def __init__(self, session: "VoiceSession"):
        self.s = session
        self.latest = ""
        self.done = ""
        self._worker: asyncio.Task | None = None
        self.owned: dict[str, Any] = {}
        self.runs = 0
        self.last_ms: int | None = None

    @property
    def model(self) -> str | None:
        s = self.s
        if s.cfg.llm_mode != "openai" or s.tools.uses_remote_mcp:
            return None
        return getattr(s.cfg, "listener_model", "") or s.opener_model or None

    def feed(self, text: str) -> bool:
        text = (text or "").strip()
        if len(text) < self.MIN_CHARS or not self.model:
            return False
        if self.s.trip.status != "collecting":
            return False
        t = self.s._task
        if t and not t.done():
            return False  # the main agent is working on a turn
        self.latest = text
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._loop())
        return True

    def cancel(self) -> None:
        if self._worker and not self._worker.done():
            self._worker.cancel()

    def reset(self) -> None:
        self.cancel()
        self.latest = self.done = ""
        self.owned.clear()

    async def _loop(self) -> None:
        try:
            while self.latest != self.done:
                text = self.latest
                self.done = text
                t0 = time.perf_counter()
                fields = await self._extract(text)
                self.last_ms = int((time.perf_counter() - t0) * 1000)
                self.runs += 1
                if fields:
                    await self._apply(fields)
                await asyncio.sleep(self.MIN_GAP_S)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - best effort
            log.info("listener failed: %s", e)

    async def _extract(self, text: str) -> dict:
        s = self.s
        now = datetime.now(ZoneInfo(s.cfg.timezone)).strftime("%A %Y-%m-%d %H:%M")
        known = {k: v for k, v in s.trip.draft_view().items() if v not in (None, "", [], {})}
        prompt = PROMPT.format(now=now, weekend=_weekend(datetime.now(ZoneInfo(s.cfg.timezone))), known=json.dumps(known, ensure_ascii=False)[:600], text=text[-700:])
        out = ""
        async for ev in s.llm.stream([{"role": "user", "content": prompt}], [], model=self.model):
            if ev.kind == "text":
                out += ev.text
        m = re.search(r"\{.*\}", out, re.S)
        if not m:
            return {}
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def _current(self, path: str) -> Any:
        t = self.s.trip
        if path == "adults":
            return t.travellers.adults
        if path == "children":
            return t.travellers.children
        if path == "brands":
            return t.preferences.brands or None
        if path == "comfort":
            return t.preferences.comfort
        if path == "budget_total":
            return t.preferences.budget_total
        return getattr(t, path, None)

    async def _apply(self, data: dict) -> None:
        s, t = self.s, self.s.trip
        if t.status != "collecting" or (s._task and not s._task.done()):
            return
        patch: dict[str, Any] = {}

        def claim(path: str, val: Any) -> bool:
            if val in (None, "", [], {}):
                return False
            cur = self._current(path)
            if cur not in (None, "", [], {}) and cur != self.owned.get(path):
                return False  # set by someone else: hands off
            if cur == val:
                return False
            self.owned[path] = val
            return True

        for k in ("destination", "pickup_location", "dropoff_location", "pickup_at", "dropoff_at", "vehicle_class",
                  "transmission", "driver_age", "flight_number"):
            v = data.get(k)
            if k in ("pickup_at", "dropoff_at") and v:
                try:
                    dt = datetime.fromisoformat(str(v))
                except ValueError:
                    continue
                if dt < datetime.now() - __import__("datetime").timedelta(minutes=5):
                    continue  # never book the past
                v = dt.strftime("%Y-%m-%dT%H:%M")
            if k == "driver_age" and v is not None:
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    continue
            if claim(k, v):
                patch[k] = v
        tv: dict[str, Any] = {}
        for k in ("adults", "children"):
            v = data.get(k)
            try:
                v = int(v) if v is not None else None
            except (TypeError, ValueError):
                v = None
            if claim(k, v):
                tv[k] = v
        pets = [str(p).lower() for p in data.get("pets") or [] if p]
        if pets:
            tv["pets"] = pets
        if tv:
            patch["travellers"] = tv
        pref: dict[str, Any] = {}
        brands = [str(b) for b in data.get("brands") or [] if b]
        if claim("brands", brands):
            pref["brands"] = brands
        if claim("comfort", data.get("comfort")):
            pref["comfort"] = data["comfort"]
        try:
            bt = float(data["budget_total"]) if data.get("budget_total") is not None else None
        except (TypeError, ValueError):
            bt = None
        if claim("budget_total", bt):
            pref["budget_total"] = bt
        if pref:
            patch["preferences"] = pref
        extras = [str(e) for e in data.get("extras") or [] if e]
        if extras:
            patch["add_extras"] = extras
        soft = {k: data[k] for k in ("purpose", "vibe") if data.get(k) and not getattr(t.trip, k, None)}
        if soft:
            patch["trip"] = soft
        if not patch:
            return
        result = await s.tools.call("update_trip", patch)  # also kicks off search + context prefetch
        log.info("listener applied %s -> %s", list(patch), result.get("working_on"))
        await s._send({"type": "listening_update", "fields": list(patch), "working_on": result.get("working_on", []),
                       "model": self.model, "ms": self.last_ms})
        await s._send({"type": "draft", "draft": t.draft_view()})
        await s._send(s.trip_event())
