"""In-process fake of the Sixt MCP server.

It exposes the same interface a real MCP client would: `call_tool(name, args)`.
When you get the real MCP spec, implement the same interface (see real_mcp.py)
and flip MCP_MODE. Nothing else in the codebase changes.

Tools here:
  search_vehicles, get_quote, create_draft_booking, confirm_booking,
  get_weather_forecast, get_road_conditions

`confirm_booking` exists on the MCP side but is NEVER exposed to the LLM.
"""
from __future__ import annotations

import asyncio
import math
import os
import random
import uuid
import zlib
from datetime import date, datetime, timedelta

FLEET = [
    dict(id="golf", cls="Compact", model="VW Golf", transmission="manual", drivetrain="FWD", fuel="petrol", seats=5, bags=2, daily=39),
    dict(id="golf_a", cls="Compact", model="VW Golf", transmission="automatic", drivetrain="FWD", fuel="petrol", seats=5, bags=2, daily=44),
    dict(id="x1", cls="SUV", model="BMW X1", transmission="automatic", drivetrain="FWD", fuel="petrol", seats=5, bags=3, daily=69),
    dict(id="q3", cls="SUV", model="Audi Q3 quattro", transmission="automatic", drivetrain="AWD", fuel="petrol", seats=5, bags=3, daily=79),
    dict(id="tiguan", cls="SUV", model="VW Tiguan 4MOTION", transmission="automatic", drivetrain="AWD", fuel="diesel", seats=5, bags=4, daily=82),
    dict(id="520d", cls="Premium", model="BMW 520d", transmission="automatic", drivetrain="RWD", fuel="diesel", seats=5, bags=3, daily=95),
    dict(id="mini_cab", cls="Convertible", model="Mini Cooper Cabrio", transmission="automatic", drivetrain="FWD", fuel="petrol", seats=4, bags=1, daily=85),
    dict(id="id4", cls="Electric", model="VW ID.4", transmission="automatic", drivetrain="RWD", fuel="electric", seats=5, bags=3, daily=74),
    dict(id="vclass", cls="Van", model="Mercedes V-Class", transmission="automatic", drivetrain="RWD", fuel="diesel", seats=7, bags=5, daily=129),
]

EXTRAS_PER_DAY = {
    "winter_tires": 0.0,  # included Nov-Mar in this mock
    "snow_chains": 7.0,
    "roof_box": 12.0,
    "extra_driver": 6.0,
    "child_seat": 5.0,
    "navigation": 8.0,
    "full_coverage": 18.0,
}

COLD_CITIES = {"munich", "salzburg", "innsbruck", "berlin", "hamburg", "frankfurt", "stuttgart", "cologne"}
ALPINE = {"munich", "salzburg", "innsbruck"}


def city_key(place: str | None) -> str:
    return (place or "").strip().lower().split()[0] if place else ""


class MockSixtMCP:
    known_places = [
        "Munich Airport", "Munich", "Frankfurt Airport", "Frankfurt", "Berlin", "Hamburg",
        "Salzburg", "Innsbruck", "Stuttgart", "Cologne",
    ]

    def __init__(self, latency: float = 1.0, weather_mode: str | None = None):
        self.latency = latency
        self.weather_mode = weather_mode or os.environ.get("MOCK_WEATHER", "auto")
        self._offers: dict[str, dict] = {}
        self._quotes: dict[str, dict] = {}
        self._drafts: dict[str, dict] = {}

    async def _lat(self, seconds: float) -> None:
        if self.latency > 0:
            await asyncio.sleep(seconds * self.latency)

    async def list_tools(self) -> list[dict]:
        return [{"name": n} for n in (
            "search_vehicles", "get_quote", "create_draft_booking", "confirm_booking",
            "get_weather_forecast", "get_road_conditions")]

    async def call_tool(self, name: str, args: dict) -> dict:
        fn = getattr(self, f"_tool_{name}", None)
        if fn is None:
            return {"error": f"unknown MCP tool: {name}"}
        return await fn(**args)

    async def close(self) -> None:
        pass

    # ------------------------------------------------------------------ tools
    async def _tool_search_vehicles(self, pickup_location, pickup_at, dropoff_at, dropoff_location=None,
                                    vehicle_class=None, preferred_class=None, transmission=None,
                                    driver_age=None, **_):
        await self._lat(0.45)
        start, end = datetime.fromisoformat(pickup_at), datetime.fromisoformat(dropoff_at)
        days = max(1, math.ceil((end - start).total_seconds() / 86400))
        one_way = city_key(dropoff_location) not in ("", city_key(pickup_location))
        winter = start.month in (11, 12, 1, 2, 3)

        cars = list(FLEET)
        if vehicle_class:
            cars = [c for c in cars if c["cls"].lower() == vehicle_class.lower()] or cars
        if transmission == "automatic":
            cars = [c for c in cars if c["transmission"] == "automatic"]

        def rank(c):
            return (0 if preferred_class and c["cls"].lower() == preferred_class.lower() else 1, c["daily"])

        offers = []
        for c in sorted(cars, key=rank)[:5]:
            oid = f"OFF-{c['id']}-{days}d-{uuid.uuid4().hex[:4]}"
            total = c["daily"] * days + (49 if one_way else 0)
            feats = ["unlimited km"] + (["winter tires included"] if winter else [])
            offer = dict(offer_id=oid, model=c["model"], vehicle_class=c["cls"], transmission=c["transmission"],
                         drivetrain=c["drivetrain"], fuel=c["fuel"], seats=c["seats"], bags=c["bags"],
                         price_per_day=c["daily"], days=days, base_total=total, currency="EUR",
                         one_way_fee_included=one_way, features=feats)
            self._offers[oid] = dict(offer, pickup_location=pickup_location, dropoff_location=dropoff_location,
                                     pickup_at=pickup_at, dropoff_at=dropoff_at)
            offers.append(offer)
        return {"offers": offers, "pickup_branch": pickup_location, "days": days}

    async def _tool_get_quote(self, offer_id, extras=None, **_):
        await self._lat(0.3)
        offer = self._offers.get(offer_id)
        if not offer:
            return {"error": f"unknown or expired offer_id {offer_id}; search again"}
        extras = extras or []
        lines = [{"label": f"{offer['model']} x {offer['days']} days", "amount": offer["price_per_day"] * offer["days"]}]
        if offer["one_way_fee_included"]:
            lines.append({"label": "one-way fee", "amount": 49.0})
        for e in extras:
            if e not in EXTRAS_PER_DAY:
                return {"error": f"unknown extra '{e}'. valid: {sorted(EXTRAS_PER_DAY)}"}
            lines.append({"label": e.replace("_", " "), "amount": round(EXTRAS_PER_DAY[e] * offer["days"], 2)})
        net = sum(l["amount"] for l in lines)
        vat = round(net * 0.19, 2)
        qid = f"Q-{uuid.uuid4().hex[:8]}"
        quote = dict(quote_id=qid, offer_id=offer_id, currency="EUR", lines=lines, vat=vat,
                     total=round(net + vat, 2), free_cancellation=True,
                     offer_summary=f"{offer['model']} ({offer['transmission']}, {offer['drivetrain']}), {offer['days']} days",
                     extras=extras)
        self._quotes[qid] = quote
        return quote

    async def _tool_create_draft_booking(self, quote_id, driver_age=None, **_):
        await self._lat(0.3)
        if quote_id not in self._quotes:
            return {"error": f"unknown quote_id {quote_id}"}
        did = f"DRF-{uuid.uuid4().hex[:6].upper()}"
        self._drafts[did] = {"quote_id": quote_id, "status": "draft"}
        return {"draft_booking_id": did, "status": "draft", "requires_user_confirmation": True, "expires_in_minutes": 15}

    async def _tool_confirm_booking(self, draft_booking_id, **_):
        await self._lat(0.5)
        if draft_booking_id not in self._drafts:
            return {"error": "unknown draft"}
        self._drafts[draft_booking_id]["status"] = "confirmed"
        return {"status": "confirmed", "confirmation_number": f"SX-{random.randint(100000, 999999)}"}

    async def _tool_get_weather_forecast(self, city, **_):
        await self._lat(0.4)
        key = city_key(city)
        today = date.today()
        days = []
        for i in range(0, 14):
            d = today + timedelta(days=i)
            days.append(self._weather_for(key, d))
        return {"city": city, "forecast": days}

    async def _tool_get_road_conditions(self, origin, destination, depart_at=None, **_):
        await self._lat(0.35)
        when = datetime.fromisoformat(depart_at) if depart_at else datetime.now()
        heavy = when.weekday() in (4, 6) and 14 <= when.hour <= 19
        o, d = city_key(origin), city_key(destination)
        route = "A8 Munich-Salzburg" if {o, d} == {"munich", "salzburg"} else (
            "A8/A12 towards Innsbruck" if "innsbruck" in {o, d} else "main motorway")
        if heavy:
            return {"route": route, "status": "heavy", "extra_delay_min": 30,
                    "advice": "Heavy traffic expected in that window; leaving 2 hours earlier or later saves about 30 minutes."}
        return {"route": route, "status": "normal", "extra_delay_min": 0, "advice": "Roads look normal."}

    # ------------------------------------------------------------------ helpers
    def _weather_for(self, key: str, d: date) -> dict:
        mode = self.weather_mode
        if mode in ("snow", "sunny", "rain"):
            cond = mode
        else:
            r = zlib.crc32(f"{key}{d.isoformat()}".encode()) % 10
            if d.month in (11, 12, 1, 2, 3) and key in COLD_CITIES:
                cond = "snow" if (key in ALPINE and r < 5) else ("overcast" if r < 8 else "rain")
            elif d.month in (6, 7, 8):
                cond = "sunny" if r < 8 else "rain"
            else:
                cond = ["sunny", "overcast", "rain"][r % 3]
        temp = {"snow": -2, "sunny": 24 if d.month in (5, 6, 7, 8, 9) else 9, "rain": 8, "overcast": 6}[cond]
        return {"date": d.isoformat(), "condition": cond, "temp_c": temp,
                "precip_mm": {"snow": 12, "rain": 8}.get(cond, 0)}
