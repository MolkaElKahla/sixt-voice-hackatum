"""Context engine: weather, route, terrain, road rules, traffic, flight, calendar.

Everything is memoized as shielded asyncio tasks, so:
  * partial transcripts ("...to Florence") start geocoding + forecast before
    the user finishes the sentence (`on_partial`), and the later tool call
    awaits the very same task (prefetch_hits counts reuse);
  * a barge-in that cancels the turn never cancels shared background work.

Every fact carries its `source` (open-meteo, osrm, gazetteer, simulated,
offline estimate, demo override) so the agent can be honest about evidence.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Optional

from . import flight as flight_mod
from . import geo, routing, rules, traffic, weather
from .geo import Place

log = logging.getLogger("context")
WINTER_MONTHS = (11, 12, 1, 2, 3, 4)


def _d(iso: Optional[str]) -> Optional[date]:
    return datetime.fromisoformat(iso).date() if iso else None


class ContextService:
    def __init__(self, cfg=None, *, live: Optional[bool] = None, weather_override: Optional[str] = None,
                 mock_weather: Optional[str] = None, client=None):
        self.live = live if live is not None else bool(cfg and cfg.context_mode == "live")
        self.override = (weather_override if weather_override is not None
                         else (cfg.weather_override if cfg else "")) or ""
        self.mock_weather = mock_weather or (cfg.mock_weather if cfg else "auto")
        self._client = client
        self._tasks: dict[str, asyncio.Task] = {}
        self._prefetched: set[str] = set()
        self.prefetch_hits = 0
        self.flights = flight_mod.SimulatedFlightProvider()

    # ------------------------------------------------------------------ infra
    def client(self):
        if self._client is None and self.live:
            import httpx

            self._client = httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=4.0),
                                             headers={"User-Agent": "sixt-journey-os-hackathon/1.0"})
        return self._client

    async def close(self) -> None:
        for t in self._tasks.values():
            if not t.done():
                t.cancel()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _memo(self, key: str, factory) -> asyncio.Future:
        t = self._tasks.get(key)
        if t is None or (t.done() and (t.cancelled() or t.exception() is not None)):
            t = asyncio.ensure_future(factory())
            self._tasks[key] = t
        return asyncio.shield(t)

    # ------------------------------------------------------------------ primitives
    async def place(self, name: Optional[str]) -> Optional[Place]:
        if not name:
            return None
        return await self._memo(f"geo:{name.lower()}", lambda: geo.geocode(self.client(), name, self.live))

    async def _window(self, p: Place) -> dict:
        """Forecast for today..+15d at a place (one fetch, sliced per question)."""
        today = date.today()
        end = today + timedelta(days=weather.MAX_FORECAST_DAYS)
        if self.live:
            try:
                return (await weather.live_points(self.client(), [(p.lat, p.lon)], today, end))[0]
            except Exception as e:  # noqa: BLE001
                log.warning("live weather failed for %s: %s", p.name, e)
        pt = weather.offline_point(p.name.lower(), p.country, routing.offline_elevation(p.lat, p.lon), today, end,
                                   self.mock_weather)
        if self.live:
            pt["source"] = "offline estimate (live weather unavailable)"
        return pt

    async def current_weather(self, name: str = "Munich") -> Optional[dict]:
        """Real current conditions for the UI's decorative weather atmosphere.

        Live mode only: offline mode returns None so the UI shows no effect rather than a made-up one.
        The WEATHER_OVERRIDE demo knob is deliberately NOT applied here (it is not real weather)."""
        if not self.live:
            return None
        import time as _time
        p = await self.place(name)
        if p is None:
            return None
        bucket = int(_time.time() // 600)  # refresh at most every 10 minutes
        try:
            cur = await self._memo(f"wxnow:{name.lower()}:{bucket}",
                                   lambda: weather.live_current(self.client(), p.lat, p.lon))
        except Exception as e:  # noqa: BLE001
            log.info("current weather unavailable for %s: %s", name, e)
            return None
        return {**cur, "location": name, "label": weather.condition(cur["weather_code"]).capitalize()}

    async def weather_at(self, p: Place, start: date, end: date) -> dict:
        full = await self._memo(f"wx:{p.name.lower()}", lambda: self._window(p))
        if not weather.in_forecast_range(start, end):
            return {"available": False, "reason": "beyond the 16-day forecast range", "source": full["source"]}
        days = [d for d in full["days"] if start.isoformat() <= d["date"] <= end.isoformat()]
        pt = weather.apply_override({**full, "days": days}, self.override)
        return {**weather.summarize(pt["days"]), "days": pt["days"], "source": pt["source"]}

    async def _route(self, a: Place, b: Place, travel: date) -> dict:
        r = None
        if self.live:
            try:
                r = await routing.live_route(self.client(), a, b)
            except Exception as e:  # noqa: BLE001
                log.warning("OSRM failed: %s", e)
        if r is None:
            r = routing.offline_route(a, b)
        samples = r.pop("samples")
        pts = None
        if self.live and weather.in_forecast_range(travel, travel):
            try:
                pts = await weather.live_points(self.client(), samples, travel, travel)
            except Exception as e:  # noqa: BLE001
                log.warning("route weather failed: %s", e)
        if pts is None:
            pts = []
            for i, (lat, lon) in enumerate(samples):
                elev = routing.offline_elevation(lat, lon)
                cc = geo.offline_country(lat, lon)
                pt = weather.offline_point(f"route{i}{lat:.1f}", cc, elev, travel, travel, self.mock_weather)
                pt["country"] = cc
                pts.append(pt)
        along = []
        for (lat, lon), pt in zip(samples, pts):
            pt = weather.apply_override(pt, self.override)
            day = pt["days"][0] if pt["days"] else {}
            cc = pt.get("country") or geo.TZ_COUNTRY.get(pt.get("timezone") or "")
            along.append({"lat": round(lat, 3), "lon": round(lon, 3), "elevation_m": pt.get("elevation_m"),
                          "country": cc, "condition": day.get("condition"), "snow_cm": day.get("snow_cm"),
                          "temp_max_c": day.get("temp_max_c")})
        countries = []
        for cc in [a.country] + [x["country"] for x in along] + [b.country]:
            if cc and cc not in countries:
                countries.append(cc)
        elevs = [x["elevation_m"] for x in along if x["elevation_m"] is not None]
        snow_pts = [x for x in along if x["condition"] == "snow" or (x["snow_cm"] or 0) > 0]
        return {**r, "from": a.name, "to": b.name, "duration_h": round(r["duration_min"] / 60, 1),
                "round_trip_km": r["distance_km"] * 2, "countries": countries,
                "max_elevation_m": round(max(elevs)) if elevs else None,
                "mountain_pass": bool(elevs and max(elevs) >= 1000),
                "snow_on_route": bool(snow_pts),
                "snow_at": [{"lat": x["lat"], "lon": x["lon"], "elevation_m": x["elevation_m"]} for x in snow_pts[:3]],
                "weather_source": " + ".join(x for x in ((pts[0].get("source") if pts else None),
                                                         (f"demo override ({self.override})" if self.override else None)) if x),
                "samples": along}

    async def route(self, a: Place, b: Place, travel: date) -> dict:
        return await self._memo(f"route:{a.name}>{b.name}@{travel}", lambda: self._route(a, b, travel))

    # ------------------------------------------------------------------ speculative prefetch
    def detect_places(self, text: str) -> list[str]:
        return geo.detect_places(text)

    def prefetch(self, name: str) -> None:
        async def go():
            p = await self.place(name)
            if p:
                await self._memo(f"wx:{p.name.lower()}", lambda: self._window(p))
            return p
        self._prefetched.add(name.lower())
        self._memo(f"prefetch:{name.lower()}", go)

    def on_partial(self, text: str) -> list[str]:
        places = self.detect_places(text)
        for p in places:
            self.prefetch(p)
        return places

    # ------------------------------------------------------------------ the tool
    async def trip_context(self, trip, client_context: Optional[dict] = None, pickup_hint=None) -> dict:
        cc = client_context or {}
        start = _d(trip.pickup_at) or date.today()
        end = _d(trip.dropoff_at) or start
        if trip.destination and trip.destination.lower() in self._prefetched:
            self.prefetch_hits += 1
        pickup_name = trip.pickup_location or cc.get("city")
        pickup_p, dest_p = await asyncio.gather(self.place(pickup_name), self.place(trip.destination))
        if pickup_p is None and pickup_hint is not None and pickup_hint.lat is not None:
            pickup_p = Place(name=pickup_hint.title, lat=pickup_hint.lat, lon=pickup_hint.lon, kind="airport",
                             source=pickup_hint.source)
        out: dict = {"dates": {"from": start.isoformat(), "to": end.isoformat()}}
        hints: list[str] = []

        jobs = {}
        if pickup_p:
            jobs["pickup_wx"] = self.weather_at(pickup_p, start, start)
        if dest_p:
            jobs["dest_wx"] = self.weather_at(dest_p, start, end)
        far = pickup_p and dest_p and geo.haversine_km((pickup_p.lat, pickup_p.lon), (dest_p.lat, dest_p.lon)) > 15
        if far:
            jobs["route"] = self.route(pickup_p, dest_p, start)
        res = dict(zip(jobs, await asyncio.gather(*jobs.values(), return_exceptions=True)))
        for k, v in list(res.items()):
            if isinstance(v, BaseException):
                log.warning("context %s failed: %s", k, v)
                res[k] = None

        if pickup_p:
            out["pickup"] = {"place": pickup_p.name, "weather": res.get("pickup_wx")}
        if dest_p:
            out["destination"] = {"place": dest_p.name, "country": dest_p.country, "weather": res.get("dest_wx")}
            if dest_p.assumed:
                out["destination"]["assumed"] = True
                hints.append(f"destination is only a country; context uses {dest_p.name} as a stand-in. "
                             f"Ask where exactly only if it matters for the recommendation.")
        route = res.get("route")
        if route:
            out["route"] = {k: v for k, v in route.items() if k != "samples"}
            hints.append(f"drive {route['from']} to {route['to']}: about {route['distance_km']} km, "
                         f"{route['duration_h']} h, through {', '.join(geo.COUNTRY_NAMES.get(c, c) for c in route['countries'])}")
            if route["snow_on_route"]:
                hints.append(f"snow forecast along the route on {start.isoformat()} (up to "
                             f"{route['max_elevation_m']} m elevation)")
            elif route["mountain_pass"] and start.month in WINTER_MONTHS:
                hints.append(f"route crosses mountains up to {route['max_elevation_m']} m in winter")

        dw = res.get("dest_wx") or {}
        if dw.get("available"):
            if dw.get("sunny_days") and (dw.get("max_temp_c") or 0) >= 18:
                hints.append(f"sunny at the destination on {dw['sunny_days']} day(s), up to {dw['max_temp_c']} C")
            if dw.get("snow_days"):
                hints.append(f"snow at the destination on {dw['snow_days']} day(s)")

        countries = route["countries"] if route else [c for c in (pickup_p and pickup_p.country,
                                                                  dest_p and dest_p.country) if c]
        crosses = len(set(countries)) > 1
        out["rules"] = rules.for_trip(countries, start, end, destination_city=dest_p.name if dest_p else None,
                                      crosses_border=crosses, pets=bool(trip.travellers.pets))

        if route and trip.pickup_at:
            tr = traffic.simulated(trip.pickup_at, route["duration_min"])
            if tr:
                out["traffic"] = tr
                if tr.get("advice"):
                    hints.append(f"traffic (simulated): {tr['reason']}; {tr['advice']}")
            if trip.dropoff_at:
                drive = route["duration_min"]
                breaks = 30 if drive > 240 else 0
                leave = datetime.fromisoformat(trip.dropoff_at) - timedelta(minutes=drive + breaks + 30)
                leave -= timedelta(minutes=leave.minute % 15)  # round down to a quarter hour
                out["return_plan"] = {"drive_min": drive, "breaks_min": breaks, "buffer_min": 30,
                                      "leave_destination_by": leave.strftime("%Y-%m-%dT%H:%M"),
                                      "source": f"{route['source']} typical duration"}

        fl = trip.flight_number or cc.get("flight_number")
        if fl and trip.pickup_at:
            out["flight"] = self.flights.status(fl, trip.pickup_at, cc.get("flight_scheduled_arrival"))
            if out["flight"] and out["flight"].get("pickup_conflict"):
                hints.append(f"flight {fl} lands {out['flight']['expected_arrival']}; pickup should move to "
                             f"{out['flight']['suggested_pickup_at']} (flight data simulated)")

        conflicts = calendar_conflicts(cc.get("calendar_events") or [], trip, route)
        if conflicts:
            out["calendar"] = conflicts
            hints.extend(c["note"] for c in conflicts)

        out["hints"] = hints
        out["sources"] = {
            "weather": (dw or res.get("pickup_wx") or {}).get("source"),
            "route": route["source"] if route else None,
            "traffic": "simulated" if out.get("traffic") else None,
            "flight": "simulated" if out.get("flight") else None,
            "rules": "curated public sources (see each rule)",
        }
        return out


def calendar_conflicts(events: list[dict], trip, route: Optional[dict]) -> list[dict]:
    """Client-provided EventKit events (iOS) vs pickup/return times."""
    out = []
    p = datetime.fromisoformat(trip.pickup_at) if trip.pickup_at else None
    r = datetime.fromisoformat(trip.dropoff_at) if trip.dropoff_at else None
    for ev in events:
        try:
            s = datetime.fromisoformat(str(ev.get("start"))[:16])
            e = datetime.fromisoformat(str(ev.get("end") or ev.get("start"))[:16])
        except ValueError:
            continue
        title = ev.get("title") or "an event"
        if p and s - timedelta(hours=1) <= p <= e + timedelta(hours=1):
            out.append({"event": title, "start": s.isoformat(), "kind": "pickup_overlap",
                        "note": f"pickup overlaps with '{title}' at {s:%a %H:%M}", "source": "device calendar"})
        if r and s - timedelta(hours=1) <= r <= e:
            out.append({"event": title, "start": s.isoformat(), "kind": "return_overlap",
                        "note": f"return time clashes with '{title}' at {s:%a %H:%M}", "source": "device calendar"})
        if route and p and p < s and (r is None or s < r) and ev.get("location"):
            loc = str(ev["location"]).lower()
            if route["to"].lower() in loc:
                latest = s - timedelta(minutes=route["duration_min"] + 30)
                out.append({"event": title, "start": s.isoformat(), "kind": "arrival_deadline",
                            "latest_departure": latest.strftime("%Y-%m-%dT%H:%M"),
                            "note": f"'{title}' in {route['to']} at {s:%a %H:%M}: leave by {latest:%a %H:%M}",
                            "source": "device calendar + route"})
    return out
