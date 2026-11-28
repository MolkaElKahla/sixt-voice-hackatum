"""Context providers: weather + road conditions, with prefetch.

`prefetch(city)` is called from *partial* speech transcripts: as soon as the
user says "...to Salzburg", the forecast request is in flight, long before they
finish the sentence and the LLM asks for it. `trip_context()` then awaits the
same task, so the work is never duplicated.
"""
from __future__ import annotations

import asyncio
import logging
import re

log = logging.getLogger("context")


def _key(city: str) -> str:
    return city.strip().lower().split()[0]


class ContextService:
    def __init__(self, mcp):
        self.mcp = mcp
        self._forecasts: dict[str, asyncio.Task] = {}
        self.prefetch_hits = 0

    # -------- speculative prefetch from partial transcripts
    def detect_places(self, text: str) -> list[str]:
        places = getattr(self.mcp, "known_places", [])
        found = []
        for p in sorted(places, key=len, reverse=True):
            if re.search(rf"\b{re.escape(p.lower())}\b", text.lower()):
                found.append(p)
        return found

    def prefetch(self, city: str) -> None:
        k = _key(city)
        if not k:
            return
        t = self._forecasts.get(k)
        dead = t is not None and t.done() and (t.cancelled() or t.exception() is not None)
        if t is None or dead:
            self._forecasts[k] = asyncio.create_task(
                self.mcp.call_tool("get_weather_forecast", {"city": city}))

    async def _forecast(self, city: str) -> dict:
        self.prefetch(city)
        # shield: if the *turn* is cancelled (barge-in) the shared prefetch task must survive
        return await asyncio.shield(self._forecasts[_key(city)])

    def on_partial(self, text: str) -> list[str]:
        places = self.detect_places(text)
        for p in places:
            self.prefetch(p)
        return places

    # -------- used by the get_trip_context tool
    async def trip_context(self, destination: str, date_iso: str, origin: str | None = None,
                           depart_at: str | None = None) -> dict:
        k = _key(destination)
        if k in self._forecasts:
            self.prefetch_hits += 1
        road_coro = (self.mcp.call_tool("get_road_conditions",
                                        {"origin": origin, "destination": destination, "depart_at": depart_at})
                     if origin else None)
        try:
            forecast_res, road = await asyncio.gather(
                self._forecast(destination), road_coro if road_coro else asyncio.sleep(0, result=None))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self._forecasts.pop(k, None)
            log.warning("context fetch failed: %s", e)
            return {"error": "context unavailable right now"}
        day = next((d for d in forecast_res.get("forecast", []) if d["date"] == date_iso[:10]), None)
        out = {"destination": destination, "date": date_iso[:10], "weather": day or "no forecast for that date yet"}
        if road:
            out["road"] = road
        hints = []
        if isinstance(day, dict) and day["condition"] == "snow":
            hints.append("snow expected: AWD and winter tires strongly advisable")
        if isinstance(day, dict) and day["condition"] == "sunny" and day["temp_c"] >= 20:
            hints.append("warm and sunny: a convertible would be fun")
        if road and road.get("status") == "heavy":
            hints.append("heavy traffic at that time: suggest shifting pickup")
        if hints:
            out["hints"] = hints
        return out
