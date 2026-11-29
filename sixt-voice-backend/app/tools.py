"""LLM-facing tools for the journey agent.

Design rules:
  * TripState is the source of truth. Search/context tools take NO slot
    arguments: they read the trip, so the model can't mis-copy anything.
  * Work starts before it is asked for: `update_trip` kicks off vehicle search
    and context retrieval as shielded background tasks; the later tool calls
    await the very same tasks (or get them instantly).
  * Deterministic code decides prices, eligibility and ranking; the LLM explains.
  * There is NO confirm/cancel tool. Confirmation is a client action
    (VoiceSession.confirm) carrying the exact total the user saw.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from datetime import datetime
from typing import Awaitable, Callable, Optional

from . import pricing, recommender, vehicles
from . import grounding
from .context import ContextService
from .journey import JourneyService
from .models import SEARCH_AFFECTING, TripState
from .sixt.base import BookingOptions, Location, Offer, Reservation, SixtError, Summary

log = logging.getLogger("tools")

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "update_trip",
        "description": (
            "Record what the CUSTOMER explicitly said into the trip. Call it FIRST, in the same step as any "
            "lookups, whenever the customer gives or corrects trip information. Only include new or changed "
            "fields. Never include values the customer did not say (no guessed places, dates, times, extras or "
            "brands; nothing from your own suggestions unless they just said yes to it). Every value is checked "
            "against the customer's words; unsupported values come back in 'rejected' and are NOT stored. "
            "Dates are ISO 8601 local time like 2026-12-04T17:00. This also starts the vehicle search and the "
            "weather/route checks in the background."),
        "parameters": {"type": "object", "properties": {
            "destination": {"type": "string", "description": "Where they are driving to (city or country). Not the return branch."},
            "pickup_location": {"type": "string", "description": "SIXT branch, airport or city, exactly as the customer said it. Never guess or default it; ask if unknown."},
            "dropoff_location": {"type": "string", "description": "Only if the car is returned somewhere else"},
            "pickup_at": {"type": "string"}, "dropoff_at": {"type": "string"},
            "vehicle_class": {"type": "string", "description": "Only if they asked for one: SUV, Wagon, Sedan, Convertible, Van, Electric, Premium"},
            "transmission": {"type": "string", "enum": ["automatic", "manual"]},
            "driver_age": {"type": "integer"},
            "flight_number": {"type": "string", "description": "If they arrive by plane, e.g. 'LH 1839'"},
            "travellers": {"type": "object", "properties": {
                "adults": {"type": "integer", "description": "Including the customer"},
                "children": {"type": "integer"}, "child_ages": {"type": "array", "items": {"type": "integer"}},
                "pets": {"type": "array", "items": {"type": "string"}, "description": "e.g. ['dog']"}}},
            "preferences": {"type": "object", "properties": {
                "brands": {"type": "array", "items": {"type": "string"}, "description": "Hard filter, e.g. ['BMW'] for 'I only drive BMW'"},
                "comfort": {"type": "string", "description": "comfortable | sporty | economical | luxury | spacious"},
                "budget_total": {"type": "number", "description": "Max EUR for the whole rental, if stated"},
                "ev": {"type": "boolean"}}},
            "add_extras": {"type": "array", "items": {"type": "string"}, "description": "Extras they explicitly asked for (additional_driver, child_seat, cross_border, ski_rack...)"},
            "remove_extras": {"type": "array", "items": {"type": "string"}},
            "remove_pets": {"type": "array", "items": {"type": "string"}, "description": "Pets the customer said are not coming after all"},
            "confirm_fields": {"type": "array", "items": {"type": "string"},
                               "description": "Slots the customer just explicitly confirmed (e.g. ['pickup_at'] after "
                                              "'yes, Friday the 4th at 10'). Only after a clear yes from the customer."},
            "accept_recommendations": {"type": "array", "items": {"type": "string"}, "description": "Recommendation ids the customer said yes to"},
            "reject_recommendations": {"type": "array", "items": {"type": "string"}, "description": "Recommendation ids the customer declined. Never bring them up again."},
            "trip": {"type": "object", "description": "Soft context inferred from how they talk", "properties": {
                "purpose": {"type": "string"}, "vibe": {"type": "string"}, "party": {"type": "string"},
                "luggage": {"type": "string"}, "notes": {"type": "array", "items": {"type": "string"}}}},
        }}}},
    {"type": "function", "function": {
        "name": "search_vehicles",
        "description": ("Real SIXT availability and prices for the trip, filtered and ranked for this customer "
                        "(brand, party size, luggage, pets, comfort, budget) with reasons. No parameters: it reads "
                        "the trip. Needs pickup place, pickup time and return time."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_trip_context",
        "description": ("Weather (pickup, destination, along the route), the driving route (distance, duration, "
                        "countries, elevation), road rules (vignettes, winter equipment, ZTL), traffic, flight and "
                        "calendar fit. No parameters: it reads the trip. Each fact has a source."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "get_recommendations",
        "description": ("Evidence-based suggestions for this trip (winter equipment, unlimited km, cross-border, "
                        "additional driver, convertible upgrade if sunny, cheaper return time, protection). Each has "
                        "the reason, the evidence and the exact cost difference. Only ever suggest items from here."),
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "select_vehicle",
        "description": ("Reserve the offer the customer chose as a SIXT booking draft (nothing is booked yet) and get "
                        "its real mileage plans, protection packages and extras with prices. Optionally pass the "
                        "configuration they already agreed to, to go straight to the final summary."),
        "parameters": {"type": "object", "properties": {
            "offer_id": {"type": "string", "description": "offer_id from search_vehicles or a recommendation"},
            "mileage": {"type": "string", "description": "'unlimited', 'included', or a plan code"},
            "protection": {"type": "string", "description": "'none', 'basic', 'smart', 'all inclusive', or a package code"},
            "addons": {"type": "array", "items": {"type": "string"}, "description": "Agreed extras by name or code, e.g. ['additional_driver','cross_border']"},
        }, "required": ["offer_id"]}}},
    {"type": "function", "function": {
        "name": "configure_booking",
        "description": ("Apply the customer's choices to the booking draft and fetch the FINAL SIXT summary: exact "
                        "total, price lines and terms. Call with no arguments to just get the summary. Only add paid "
                        "items the customer agreed to. After this, the customer confirms in the app; you cannot."),
        "parameters": {"type": "object", "properties": {
            "mileage": {"type": "string"}, "protection": {"type": "string"},
            "addons": {"type": "array", "items": {"type": "string"}},
            "remove_addons": {"type": "array", "items": {"type": "string"}},
            "user_requested": {"type": "boolean", "description": "true if the customer explicitly asked for an item they had declined before"},
        }}}},
    {"type": "function", "function": {
        "name": "get_journey_info",
        "description": ("After booking: pre-pickup checklist (online check-in, documents), pickup guidance (station, "
                        "parking spot and keys when known), return plan and emergency contacts."),
        "parameters": {"type": "object", "properties": {}}}},
]

LLM_TOOL_NAMES = {t["function"]["name"] for t in TOOL_SCHEMAS}
PARALLEL_SAFE = {"search_vehicles", "get_trip_context", "get_recommendations", "get_journey_info"}
SLOW_TOOLS = {"search_vehicles", "get_trip_context", "get_recommendations", "select_vehicle", "configure_booking"}
# Order of execution inside one LLM step: writes first, then parallel reads, then booking steps.
TOOL_PHASE = {"update_trip": 0, "search_vehicles": 1, "get_trip_context": 1, "get_recommendations": 1,
              "get_journey_info": 1, "select_vehicle": 2, "configure_booking": 3}

ADDON_ALIASES = {
    "additional_driver": ["additional driver"], "extra_driver": ["additional driver"],
    "second_driver": ["additional driver"], "cross_border": ["cross-border", "cross border"],
    "child_seat": ["child seat", "baby seat", "booster"], "baby_seat": ["baby seat", "child seat"],
    "ski_rack": ["ski rack"], "roadside": ["roadside"], "tire_glass": ["tire", "windshield"],
    "refuel": ["refuel"], "refueling": ["refuel"], "snow_chains": ["snow chain", "chains"],
    "winter_tires": ["winter"], "navigation": ["navigation", "gps"],
}


AFFIRM = re.compile(r"\b(yes|yeah|yep|sure|ok|okay|please|do it|go ahead|add (it|that|them|those)|sounds good|"
                    r"perfect|let's do it|that works|ja|gerne|oui|d'accord)\b", re.I)
PICK = re.compile(r"\b(take|book|go with|choose|pick|select|reserve|i'll have|that one|this one|yes|yeah|yep|sure|ok|"
                  r"okay|sounds good|perfect|let's do it|do it|nehm|prends|je prends)\b", re.I)
GENERIC_WORDS = {"with", "from", "extra", "package", "rental", "plan", "protection", "option", "driver", "service"}


class ToolRuntime:
    def __init__(self, trip: TripState, backend, context: ContextService, profile: dict, cfg=None,
                 client_context: Callable[[], dict] | None = None,
                 audit: Callable[[str, dict, dict], Awaitable[None] | None] | None = None):
        self.trip, self.backend, self.context, self.profile, self.cfg = trip, backend, context, profile, cfg
        self.client_context = client_context or (lambda: {})
        self._audit = audit
        self.journey = JourneyService(cfg.pickup_assignment if cfg else "simulated")
        self.ui_events: list[dict] = []
        self._offers: dict[str, Offer] = {}
        self._offer_ids: set[str] = set()  # legacy name used by reset()
        self._locations: dict[str, Location] = {}
        self._bg: dict[str, asyncio.Task] = {}
        self._implied_off: set = set()
        self.turn_no = 0
        self.user_text = ""
        self.raw_user_text = ""
        self.earlier_user_texts: list[str] = []
        self.prev_assistant = ""
        self.state_epoch = 0  # bumps whenever search/route-relevant facts change (older tool results go stale)
        self.ui_call = False  # True while applying an explicit selection from the app's UI
        # A later pickup the concierge proposed after a (simulated) flight delay. It is applied only if the customer
        # says yes to that exact time; the SIXT MCP has no amend endpoint, so the change is labelled simulated.
        self.pending_shift: Optional[dict] = None
        self.strict = bool(cfg and getattr(cfg, "llm_mode", "mock") == "openai")  # code-level guards for a real LLM
        self._search_turn: dict[str, int] = {}
        self._shown_search: Optional[str] = None
        self.station: Optional[Location] = None
        self.return_station: Optional[Location] = None
        self.ranked: Optional[dict] = None
        self.last_context: Optional[dict] = None
        self.last_recs: list[dict] = []
        self.rec_actions: dict[str, dict] = {}  # every recommendation ever shown -> its action (consent gate)
        self.options: Optional[BookingOptions] = None
        self.summary: Optional[Summary] = None
        self._raw_tools: Optional[dict] = None

    # ------------------------------------------------------------------ plumbing
    @property
    def uses_remote_mcp(self) -> bool:
        return bool(self.cfg and self.cfg.agent_toolset == "raw_mcp")

    @property
    def language(self) -> str:
        ctx = self.client_context() or {}
        return str(ctx.get("conversation_language") or
                   (ctx.get("language") if ctx.get("language") in ("en", "de", "fr") else "en"))

    async def llm_schemas(self) -> list[dict]:
        if not self.uses_remote_mcp:
            return TOOL_SCHEMAS
        mcp = getattr(self.backend, "mcp", None)
        if self._raw_tools is None:
            self._raw_tools = {t["name"]: t for t in await mcp.list_tools()}
        return [{"type": "function", "function": {"name": n, "description": t.get("description") or "",
                                                  "parameters": t.get("schema") or {"type": "object", "properties": {}}}}
                for n, t in self._raw_tools.items()]

    async def call(self, name: str, args: dict) -> dict:
        if self.uses_remote_mcp:
            if self._raw_tools is None:
                await self.llm_schemas()
            if name not in self._raw_tools:
                return {"error": f"unknown MCP tool '{name}'"}
            return await self.backend.mcp.call_tool(name, args or {})
        if name not in LLM_TOOL_NAMES:
            return {"error": f"unknown tool '{name}'"}
        handler = getattr(self, f"_t_{name}")
        try:
            return await handler(**(args or {}))
        except TypeError as e:
            return {"error": f"bad arguments: {e}"}
        except SixtError as e:
            return {"error": str(e)}
        except Exception as e:  # noqa: BLE001
            log.exception("tool %s failed", name)
            return {"error": f"{type(e).__name__}: {e}"}

    async def audit(self, action: str, args: dict, result: dict) -> None:
        if self._audit:
            r = self._audit(action, args, result)
            if asyncio.iscoroutine(r):
                await r

    def _remember(self, recs: list[dict]) -> list[dict]:
        self.last_recs = recs
        for r in recs:
            self.rec_actions[r["id"]] = r.get("action") or {}
        return recs

    def _ui(self, ev: dict) -> None:
        self.ui_events.append(ev)

    def drain_ui(self) -> list[dict]:
        out, self.ui_events = self.ui_events, []
        return out

    def _memo(self, key: str, factory) -> asyncio.Future:
        t = self._bg.get(key)
        if t is None or (t.done() and (t.cancelled() or t.exception() is not None)):
            t = asyncio.ensure_future(factory())
            self._bg[key] = t
        return asyncio.shield(t)

    def reset(self) -> None:
        self.pending_shift = None
        self._implied_off = set()
        for t in self._bg.values():
            if not t.done():
                t.cancel()
        self._bg.clear()
        self._offers.clear()
        self._offer_ids.clear()
        self._shown_search = None
        self._search_turn.clear()
        self.ranked = self.last_context = self.options = self.summary = None
        self.last_recs = []
        self.rec_actions = {}
        self.station = self.return_station = None

    # ------------------------------------------------------------------ background work
    def _invalidate_search_cache(self) -> None:
        for key, task in list(self._bg.items()):
            try:
                is_search = json.loads(key)[0] == "search"
            except (ValueError, TypeError, IndexError):
                is_search = False
            if is_search:
                if not task.done():
                    task.cancel()
                self._bg.pop(key, None)
        self._offers.clear()
        self._offer_ids.clear()
        self._shown_search = None
        self._search_turn.clear()
        self.ranked = None

    def _search_key(self) -> str:
        t = self.trip
        return json.dumps(["search", t.pickup_location, t.dropoff_location, t.pickup_at, t.dropoff_at,
                           t.vehicle_class, t.transmission, sorted(b.lower() for b in t.preferences.brands),
                           t.party_size(), t.travellers.adults, t.travellers.children,
                           sorted(t.travellers.child_ages), sorted(p.lower() for p in t.travellers.pets),
                           t.preferences.ev, t.preferences.comfort, t.preferences.budget_total, t.trip.vibe,
                           t.trip.luggage])

    def _context_key(self) -> str:
        t = self.trip
        cc = self.client_context() or {}
        return json.dumps(["ctx", t.pickup_location or cc.get("city"), t.destination, t.pickup_at, t.dropoff_at,
                           t.flight_number, bool(t.travellers.pets), len(cc.get("calendar_events") or []),
                           self.context.flights.delays.get((t.flight_number or "").replace(" ", "").upper())])

    async def _resolve(self, query: str, purpose: int) -> Location:
        key = f"{query.lower()}|{purpose}"
        if key in self._locations:
            return self._locations[key]
        sugg = await self.backend.suggest_locations(query, self.language)
        if not sugg:
            raise SixtError(f"I couldn't find a SIXT branch for '{query}'")
        want_airport = "airport" in query.lower() or "flughafen" in query.lower()
        sugg.sort(key=lambda l: (not l.is_branch, want_airport and l.type != "airport"))
        loc = await self.backend.select_location(sugg[0], purpose, self.language)
        self._locations[key] = loc
        return loc

    async def _do_search(self) -> dict:
        t = self.trip
        station = await self._resolve(t.pickup_location, 1)
        ret = station
        if t.dropoff_location and t.dropoff_location.lower() != t.pickup_location.lower():
            ret = await self._resolve(t.dropoff_location, 2)
        offers = await self.backend.search_offers(
            station, ret, t.pickup_at, t.dropoff_at, buckets=vehicles.search_buckets(t),
            brands=None, transmission=t.transmission,
            min_seats=t.party_size(), language=self.language)
        snow = False
        ctx_task = self._bg.get(self._context_key())
        if ctx_task and ctx_task.done() and not ctx_task.cancelled() and ctx_task.exception() is None:
            snow = bool(((ctx_task.result() or {}).get("route") or {}).get("snow_on_route"))
        ranked = vehicles.rank(offers, t, snow=snow)
        return {"offers": offers, "ranked": ranked, "station": station, "return_station": ret,
                "days": pricing.rental_days(t.pickup_at, t.dropoff_at)}

    def ensure_search(self) -> Optional[asyncio.Future]:
        if self.trip.missing():
            return None
        return self._memo(self._search_key(), self._do_search)

    def ensure_context(self) -> Optional[asyncio.Future]:
        t = self.trip
        if not (t.pickup_location or t.destination or (self.client_context() or {}).get("city")):
            return None
        return self._memo(self._context_key(), lambda: self.context.trip_context(
            t, self.client_context(), pickup_hint=self.station))

    def prefetch(self) -> list[str]:
        started = []
        if self.ensure_search() is not None:
            started.append("vehicle search")
        if self.ensure_context() is not None:
            started.append("weather and route")
        return started

    async def _context_now(self) -> Optional[dict]:
        fut = self.ensure_context()
        if fut is None:
            return None
        ctx = await fut
        self.last_context = ctx
        return ctx

    # ------------------------------------------------------------------ tools
    def _consented_pickup_shift(self, fields: dict) -> Optional[dict]:
        """After a confirmed booking the only allowed change: the pickup time the concierge proposed because of a
        flight delay, and only when the customer's own words say yes to it. Never applied silently."""
        prop = self.pending_shift
        if not prop or self.trip.status != "confirmed" or self.turn_no == 0 or self.ui_call:
            return None
        given = {k: v for k, v in fields.items() if v not in (None, "", [], {}) and k != "confirm_fields"}
        if set(given) != {"pickup_at"}:
            return None
        try:
            same = datetime.fromisoformat(str(given["pickup_at"]).strip()) == datetime.fromisoformat(prop["pickup_at"])
        except ValueError:
            return None
        if not same or not self._evidence().affirmed:
            return None
        old = self.trip.pickup_at
        self.trip.pickup_at = datetime.fromisoformat(prop["pickup_at"]).strftime("%Y-%m-%dT%H:%M")
        self.trip.note_slot("pickup_at", self.trip.pickup_at, "confirmed", "customer_confirmed", 1.0, False, None, self.turn_no)
        amendment = {"from": old, "to": self.trip.pickup_at, "simulated": True,
                     "source": "journey plan only: the SIXT stage MCP has no amend-booking endpoint"}
        self.trip.reservation = {**(self.trip.reservation or {}), "pickup_amendment": amendment}
        self.pending_shift = None
        self._guard("consent", f"customer agreed to move pickup {old} -> {self.trip.pickup_at} (simulated amendment)")
        return {"changed": ["pickup_at"], "simulated_amendment": amendment,
                "say": "Tell the customer the pickup now reads the new time in their journey, that this change is simulated "
                       "for the demo, and that SIXT's reservation itself is unchanged until the counter confirms."}

    async def _t_update_trip(self, **fields):
        shifted = self._consented_pickup_shift(fields)
        if shifted is not None:
            return shifted
        confirm = [str(x) for x in (fields.pop("confirm_fields", None) or [])]
        grounded = self.turn_no > 0 and not self.ui_call
        rejected: list[dict] = []
        verdicts: dict = {}
        if grounded:
            ev = self._evidence()
            fields, rejected, verdicts = grounding.filter_update(fields, self.trip, ev)
            corrections = [r for r in rejected if r.get("corrected_to")]
            rejected = [r for r in rejected if not r.get("corrected_to")]
            for r in corrections:
                self._guard("grounding", f"corrected {r['field']} to {r['corrected_to']}")
            for r in rejected:
                self._guard("grounding", f"rejected {r['field']}: {r['reason']}")
        res = self.trip.apply(fields)
        if grounded:
            for slot, v in verdicts.items():
                value = self._slot_value(slot)
                if value in (None, "", []):
                    continue
                source = {"user_provided": "customer", "confirmed": "customer_confirmed"}.get(v.status, "inference")
                self.trip.note_slot(slot, value, v.status, source, v.confidence, v.ambiguous, v.note, self.turn_no)
            for slot in confirm:
                m = self.trip.slot_meta.get(slot)
                if self._slot_value(slot) in (None, "", []):
                    continue
                if ev.affirmed or (m and m.get("turn") == self.turn_no and m.get("status") != "inferred"):
                    self.trip.note_slot(slot, self._slot_value(slot), "confirmed", "customer_confirmed",
                                        1.0, False, None, self.turn_no)
                else:
                    rejected.append({"field": slot, "reason": "the customer has not confirmed this; ask them"})
            self.trip.refresh_stage()
        elif self.ui_call:
            for key in res["changed"]:
                self.trip.note_slot(key, self._slot_value(key), "confirmed", "app", 1.0, False, None, self.turn_no)
        changed = set(res["changed"])
        if res["invalidated"]:
            self.options, self.summary = None, None
        if changed & {"pickup_location", "dropoff_location"}:
            self.station = self.return_station = None  # never route or price from the old branch
        if changed & (SEARCH_AFFECTING | {"destination"}):
            self.last_context = None
            self.state_epoch += 1
        if changed & SEARCH_AFFECTING:
            self._invalidate_search_cache()
        started = self.prefetch()
        out = {**res, "missing": self.trip.missing(), "working_on": started, "trip": self.trip.draft_view()}
        if grounded and corrections:
            out["corrected"] = {r["field"]: r["corrected_to"] for r in corrections}
        if rejected:
            out["rejected"] = rejected
            out["rule"] = ("Rejected values were NOT stored. Do not state them to the customer. If one is needed, "
                           "ask for it in one short question.")
        if not self.trip.missing() and self.trip.status == "collecting" and self._shown_search != self._search_key():
            out["next"] = ("Pickup place and both dates are known: call search_vehicles now, in this same step, and "
                           "present the best match. Do not ask about optional details first.")
        notes = {k: m["note"] for k, m in self.trip.slot_meta.items() if m.get("note") and
                 (m.get("ambiguous") or m.get("status") == "inferred")}
        if notes:
            out["needs_confirmation"] = notes
        if (fields.get("reject_recommendations") or fields.get("accept_recommendations"))                 and self.trip.status == "quoted" and self.options:
            out["next"] = ("Now call configure_booking (with only what they accepted, nothing for declined items) so the "
                           "price summary appears. Do NOT ask 'ready to finalise?'. Say one short natural line, then the total.")
        if set(res["changed"]) & SEARCH_AFFECTING and self.ranked:
            out["note"] = "search criteria changed; results will refresh"
        return out

    async def _sync_search(self) -> Optional[dict]:
        """Await the (usually already running) search and adopt its results; UI event only when new."""
        while True:
            key = self._search_key()
            fut = self.ensure_search()
            if fut is None:
                return None
            try:
                res = await fut
            except asyncio.CancelledError:
                if key != self._search_key():
                    continue
                raise
            if key != self._search_key():
                continue
            self.station, self.return_station = res["station"], res["return_station"]
            self.ranked = res["ranked"]
            shown = self.ranked["primary"] + self.ranked["convertibles"]
            active_ids = {item["offer_id"] for item in shown}
            self._offers = {offer.offer_id: offer for offer in res["offers"] if offer.offer_id in active_ids}
            self._offer_ids = set(self._offers)
            break
        if key != getattr(self, "_shown_search", None):
            self._shown_search = key
            self._search_turn[key] = self.turn_no
            self._ui({"type": "offers", "station": self.station.model_dump(), "rental_days": res["days"],
                      "offers": [self._offers[o["offer_id"]].model_dump() | {"reasons": o.get("reasons", [])}
                                 for o in shown if o["offer_id"] in self._offers],
                      "notes": res["ranked"]["notes"], "recommendation": res["ranked"].get("recommendation"),
                      "requires_brand_permission": res["ranked"].get("requires_brand_permission", False),
                      "brand_alternatives_available": res["ranked"].get("brand_alternatives_available", 0),
                      "source": self.backend.source})
        return res

    async def _t_search_vehicles(self, **_):
        res = await self._sync_search()
        if res is None:
            return {"error": f"cannot search yet, missing: {self.trip.missing()}"}
        ranked = res["ranked"]
        return {"pickup_station": {"title": self.station.title, "address": self.station.address,
                                   "opening_hours": self.station.opening_hours},
                "rental_days": res["days"], "offers": ranked["primary"],
                "convertible_alternatives": ranked["convertibles"], "notes": ranked["notes"],
                "brand_matches": ranked["brand_matches"], "considered": ranked["considered"],
                "recommendation": ranked.get("recommendation"),
                "requires_brand_permission": ranked.get("requires_brand_permission", False),
                "brand_alternatives_available": ranked.get("brand_alternatives_available", 0),
                "source": self.backend.source,
                "rule": ("Spoken reply: recommend ONE car (the best match) with its total in one or two sentences "
                         "and say why it fits. Mention at most one alternative. Never read out a list of cars or "
                         "prices; the screen shows them.")}

    async def _t_get_trip_context(self, **_):
        ctx = await self._context_now()
        if ctx is None:
            return {"error": "need at least a pickup place or destination first"}
        try:
            munich = await self.context.current_weather("Munich")
        except Exception:  # noqa: BLE001  decorative only; never blocks the trip context
            munich = None
        self._ui({"type": "context", "context": {**ctx, **({"munich_weather": munich} if munich else {})}})
        return _compact_context(ctx)

    async def _t_get_recommendations(self, **_):
        jobs = [f for f in (self.ensure_search(), self.ensure_context()) if f is not None]
        if not jobs:
            return {"error": "not enough trip information yet"}
        try:
            await self._sync_search()
        except SixtError as e:  # still give context-based advice (winter rules, route) without offers
            log.info("recommendations without offers: %s", e)
        ctx = await self._context_now()
        recs = self._remember(recommender.recommend(self.trip, self.ranked, ctx, self.options,
                                                    self.trip.selected_offer))
        self._ui({"type": "recommendations", "recommendations": recs})
        return {"recommendations": recommender.compact(recs),
                "rule": "Mention at most ONE, the most relevant, with its cost, in plain friendly words. Never re-raise declined ones."}

    async def _t_select_vehicle(self, offer_id, mileage=None, protection=None, addons=None, **_):
        current_search = await self._sync_search()
        if current_search is None:
            return {"error": f"cannot select a vehicle yet, missing: {self.trip.missing()}"}
        if self.ranked and self.ranked.get("requires_brand_permission"):
            return {"error": "no vehicle from the requested make is available; ask whether the customer will consider another make first"}
        offer = self._offers.get(offer_id)
        if offer is None:
            return {"error": "offer_id is not in the current customer-visible results; call search_vehicles again"}
        if self.strict and not self.ui_call and self._search_turn.get(self._search_key()) == self.turn_no \
                and not PICK.search(self.user_text):
            self._guard("no_premature_selection", "blocked select_vehicle in the turn the car was first recommended")
            return {"error": "Do not pick a car yet. Recommend it in words now and wait for the customer's yes; "
                             "call select_vehicle in a later turn once they agree."}
        if self.trip.status == "confirmed":
            return {"error": "booking already confirmed"}
        t = self.trip
        if not (t.draft_booking_id and t.selected_offer_id == offer_id and self.options):
            self.options = await self.backend.create_booking(offer, self.language)
            t.selected_offer_id = offer_id
            t.selected_offer = offer.compact() | {"title_full": offer.title, "subtitle": offer.subtitle,
                                                  "body_style": offer.body_style, **offer.image_fields()}
            t.draft_booking_id = self.options.booking_id
            t.booking_options = self.options.model_dump()
            t.booking_config = {}
            t.summary, self.summary = None, None
            t.quote = {"total": self.options.total or offer.total, "currency": offer.currency,
                       "offer_summary": f"{offer.title} ({offer.transmission}), {self.options.days} days"}
            t.status = "quoted"
            t.refresh_stage()
            await self.audit("select_vehicle", {"offer_id": offer_id}, {"booking_id": self.options.booking_id,
                                                                       "total": t.quote["total"]})
        self._ui({"type": "booking_options", "options": self.options.model_dump()})
        if mileage or protection or addons or self._implied_addons():
            return await self._t_configure_booking(mileage=mileage, protection=protection, addons=addons)
        ctx = self.last_context or await self._context_now()
        recs = self._remember(recommender.recommend(t, self.ranked, ctx, self.options, t.selected_offer))
        self._ui({"type": "recommendations", "recommendations": recs})
        o = self.options
        return {"booking_id": o.booking_id, "vehicle": t.selected_offer, "total_so_far": o.total,
                "currency": o.currency, "rental_days": o.days,
                "mileage_plans": [m.compact() for m in o.mileage],
                "protection_packages": [p.compact() for p in o.protection],
                "extras": [a.compact() for a in o.addons],
                "recommendations": recommender.compact(recs),
                "next": ("Tell the customer the car is held, mention the single most relevant suggestion (one only), "
                         "then call configure_booking with what they agree to (or no arguments for none).")}

    # -- configuration helpers
    def _pick_mileage(self, v: str):
        v = v.lower().strip()
        if v in ("unlimited", "unlimited km", "unlimited kilometers"):
            return next((m for m in self.options.mileage if m.unlimited), None)
        if v in ("included", "limited", "standard", "default"):
            return next((m for m in self.options.mileage if not m.unlimited), None)
        return self.options.find("mileage", v)

    def _pick_protection(self, v: str):
        v = v.lower().strip()
        if v in ("none", "no", "no protection", "no extra protection"):
            return next((p for p in self.options.protection if (p.amount or 0) == 0), None)
        v = {"all inclusive": "all inclusive", "full": "all inclusive", "premium": "all inclusive"}.get(v, v)
        return self.options.find("protection", v)

    def _pick_addon(self, v: str):
        key = v.lower().strip().replace(" ", "_").replace("-", "_")
        hit = self.options.find("addon", v)
        if hit:
            return hit
        for alias in ADDON_ALIASES.get(key, [key.replace("_", " ")]):
            hit = self.options.find("addon", alias)
            if hit:
                return hit
        return None

    def begin_turn(self, text: str, earlier_user_texts: list[str] | None = None, prev_assistant: str = "") -> None:
        self.turn_no += 1
        self.raw_user_text = (text or "").split("\n[speech recognition also heard:")[0]
        self.user_text = (text or "").lower()
        self.earlier_user_texts = list(earlier_user_texts or [])
        self.prev_assistant = prev_assistant or ""

    def _evidence(self) -> grounding.Evidence:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(self.cfg.timezone) if self.cfg else None
        now = datetime.now(tz).replace(tzinfo=None) if tz else datetime.now()
        return grounding.Evidence(current=self.raw_user_text or self.user_text, earlier=self.earlier_user_texts,
                                  prev_assistant=self.prev_assistant, now=now,
                                  client_city=(self.client_context() or {}).get("city"))

    def _slot_value(self, slot: str):
        t = self.trip
        return {"adults": t.travellers.adults, "children": t.travellers.children, "pets": t.travellers.pets,
                "brands": t.preferences.brands, "budget_total": t.preferences.budget_total,
                "comfort": t.preferences.comfort, "ev": t.preferences.ev, "extras": t.extras,
                }.get(slot, getattr(t, slot, None))

    def _guard(self, name: str, detail: str) -> None:
        log.info("guard %s: %s", name, detail)
        self._ui({"type": "guard", "guard": name, "detail": detail})

    def _keywords(self, opt) -> set:
        name = opt.name.lower()
        words = {w for w in re.findall(r"[a-zäöüéèàç]{4,}", name) if w not in GENERIC_WORDS}
        for alias_list in ADDON_ALIASES.values():
            if any(a in name for a in alias_list):
                words.update(alias_list)
        if getattr(opt, "unlimited", False):
            words.update({"unlimited", "unbegrenzt", "illimité"})
        return words

    def _consented(self, opt) -> bool:
        """Consent ledger: a paid option is added only if the customer named it, said yes to a suggestion we
        showed, accepted that suggestion earlier, or chose it in the app's UI."""
        if not self.strict or self.ui_call:
            return True
        cost = opt.cost_for_rental if opt.cost_for_rental is not None else (opt.amount or 0)
        if not cost:
            return True  # free
        if any(a.get("code") == opt.code for rid, a in self.rec_actions.items()
               if rid in self.trip.accepted_recommendations):
            return True
        if any(w in self.user_text for w in self._keywords(opt)):
            return True
        if AFFIRM.search(self.user_text) and any(a.get("code") == opt.code for a in self.rec_actions.values() if a):
            return True
        return False

    def _implied_addons(self) -> list[dict]:
        """Extras the customer's own words imply (baby/child -> child seat, a named second driver, skis...).
        Everything else that costs money stays a suggestion that needs a yes."""
        t = self.trip
        if not self.options:
            return []
        wanted: dict[str, int] = {}
        kids = t.travellers.children or 0
        extras = [e.lower().strip().replace(" ", "_").replace("-", "_") for e in t.extras]
        if kids or any(e in ("child_seat", "baby_seat", "booster", "booster_seat") for e in extras):
            wanted["child_seat"] = max(kids, 1)
        for e in extras:
            if e not in wanted and e not in ("child_seat", "baby_seat", "booster", "booster_seat"):
                wanted[e] = 1
        rejected = {a.get("code") for rid, a in self.rec_actions.items()
                    if rid in t.rejected_recommendations and a.get("code")}
        out = []
        for name, qty in wanted.items():
            opt = self._pick_addon(name)
            if opt and opt.code not in self._implied_off and opt.code not in rejected:
                out.append({"name": opt.name, "quantity": min(qty, opt.max_quantity)})
        return out

    async def _t_configure_booking(self, mileage=None, protection=None, addons=None, remove_addons=None,
                                   user_requested=None, **_):
        t = self.trip
        if not t.draft_booking_id or not self.options:
            return {"error": "no vehicle selected yet; call select_vehicle first"}
        if t.status == "confirmed":
            return {"error": "booking already confirmed"}
        for a in remove_addons or []:  # the customer removed it: never auto-add it back
            opt = self._pick_addon(str(a))
            if opt:
                self._implied_off.add(opt.code)
        have = set()
        for a in addons or []:
            o = self._pick_addon(str(a.get("code") or a.get("name")) if isinstance(a, dict) else str(a))
            if o:
                have.add(o.code)
        auto = [a for a in self._implied_addons() if (self._pick_addon(a["name"]).code not in have)
                and a["name"] not in [str(x) for x in (remove_addons or [])]]
        auto_names = {a["name"] for a in auto}
        implied_codes = {o.code for o in (self._pick_addon(a["name"]) for a in self._implied_addons()) if o}
        if auto:
            addons = list(addons or []) + auto
        rejected_codes = {a.get("code"): rid for rid, a in self.rec_actions.items()
                          if rid in t.rejected_recommendations and a.get("code")}
        cfg = dict(t.booking_config)
        mp = pc = None
        errors = []
        if mileage:
            m = self._pick_mileage(mileage)
            if not m:
                errors.append(f"unknown mileage '{mileage}'; options: {[x.name for x in self.options.mileage]}")
            elif not self._consented(m):
                self._guard("consent_ledger", f"dropped mileage '{m.name}': customer did not ask for it")
                errors.append(f"'{m.name}' not added: the customer hasn't agreed yet; suggest it and wait for a yes")
            else:
                mp = m.code
                cfg["mileage"] = m.name
        if protection:
            p = self._pick_protection(protection)
            if not p:
                errors.append(f"unknown protection '{protection}'; options: {[x.name for x in self.options.protection]}")
            elif not self._consented(p):
                self._guard("consent_ledger", f"dropped protection '{p.name}': customer did not ask for it")
                errors.append(f"'{p.name}' not added: the customer hasn't agreed yet; suggest it and wait for a yes")
            else:
                pc = p.code
                cfg["protection"] = p.name
        add: dict[str, int] = {}
        chosen = dict(cfg.get("addons") or {})
        for a in addons or []:
            name, qty = (a.get("code") or a.get("name"), int(a.get("quantity", 1))) if isinstance(a, dict) else (a, 1)
            opt = self._pick_addon(str(name))
            if not opt:
                errors.append(f"'{name}' is not offered for this booking; extras: {[x.name for x in self.options.addons]}")
                continue
            if opt.code in rejected_codes and not user_requested:
                errors.append(f"the customer declined '{opt.name}' earlier; only add it if they ask again "
                              "(then pass user_requested=true)")
                continue
            if opt.name not in auto_names and opt.code not in implied_codes and not self._consented(opt):
                self._guard("consent_ledger", f"dropped add-on '{opt.name}': customer did not ask for it")
                errors.append(f"'{opt.name}' not added: the customer hasn't agreed yet; suggest it and wait for a yes")
                continue
            add[opt.code] = min(qty, opt.max_quantity)
            chosen[opt.name] = add[opt.code]
        for a in remove_addons or []:
            opt = self._pick_addon(str(a))
            if opt:
                add[opt.code] = 0
                chosen.pop(opt.name, None)
        if errors and not (mp or pc or add):
            return {"error": "; ".join(errors)}
        if mp or pc or add:
            await self.backend.configure(t.draft_booking_id, mileage_plan=mp, protection=pc, addons=add or None,
                                         language=self.language)
        cfg["addons"] = chosen
        t.booking_config = cfg

        driver = self._driver()
        if self.options.missing_driver_fields and driver:
            try:
                await self.backend.set_driver(t.draft_booking_id, driver, self.language)
            except SixtError as e:
                log.info("driver details rejected: %s", e)
        self.summary = await self.backend.get_summary(t.draft_booking_id, self.language)
        s = self.summary
        t.summary = s.model_dump()
        t.quote = {**(t.quote or {}), "total": s.total, "currency": s.currency}
        t.status = "awaiting_confirmation"
        t.refresh_stage()
        check = self._price_check(s)
        await self.audit("configure_booking", {"mileage": mp, "protection": pc, "addons": add},
                         {"total": s.total_display})
        self._ui({"type": "booking_options", "options": self.options.model_dump()})
        self._ui({"type": "booking_summary", "summary": s.model_dump(), "requires_approval": True,
                  "default_consent_ids": s.default_consents(), "price_check": check,
                  "simulated": s.source == "mock"})
        return {"total": s.total_display, "vehicle": s.vehicle_title, "mileage": s.mileage,
                "protection": s.protection or "none", "extras": s.add_ons,
                "price_lines": [f"{line['label']}: {line['amount']}" for line in s.lines][:8],
                "payment": s.payment_plan, "terms": [{"text": x.text[:160], "required": x.required,
                                                      "type": x.type} for x in s.terms],
                "missing_driver_fields": s.missing_driver_fields, "price_check": check,
                "warnings": errors or None,
                "auto_added_because_customer_mentioned_it": [a["name"] for a in auto] or None,
                "next": ("Say the total once, name what's included, and ask them to confirm in the app "
                         "(tap Confirm). You cannot confirm it yourself and must not say it is booked.")}

    def _price_check(self, s: Summary) -> dict:
        """Recompute the total from SIXT's own line prices and compare with SIXT's total."""
        if not self.options:
            return {}
        offer_total = self.options.total or 0
        items = []
        cfg = self.trip.booking_config
        if cfg.get("mileage"):
            m = self.options.find("mileage", cfg["mileage"])
            if m and m.cost_for_rental:
                items.append({"label": m.name, "cost": m.cost_for_rental})
        if cfg.get("protection"):
            p = self.options.find("protection", cfg["protection"])
            if p:
                items.append({"label": p.name, "cost": p.cost_for_rental})
        for name, qty in (cfg.get("addons") or {}).items():
            a = self.options.find("addon", name)
            if a:
                items.append({"label": name, "cost": pricing.option_cost(a.amount, a.unit, self.options.days or 1, qty)})
        b = pricing.breakdown(offer_total, items)
        return {**b, "sixt_total": s.total, "matches": abs(b["estimated_total"] - s.total) < 0.05,
                "note": "SIXT's summary total is authoritative"}

    def _driver(self) -> dict:
        d = dict(self.profile.get("driver") or {})
        if self.cfg and self.cfg.demo_driver:
            d = {**d, **self.cfg.demo_driver}
        return d

    async def _t_get_journey_info(self, **_):
        ctx = self.last_context or await self._context_now()
        info = self.journey.info(self.trip, ctx, self.station.model_dump() if self.station else None)
        self._ui({"type": "journey", "journey": info})
        return info

    # ------------------------------------------------------------------ confirmation (client action only)
    async def confirm(self, agreed_total: Optional[str] = None, consent_ids: Optional[list[str]] = None,
                      sms_opt_in: Optional[bool] = None) -> dict:
        t, s = self.trip, self.summary
        if t.status != "awaiting_confirmation" or not t.draft_booking_id or s is None:
            return {"error": "nothing to confirm yet"}
        agreed = agreed_total or s.total_display
        agreed_amount = pricing.parse_amount(agreed)[0]
        if agreed_amount is None or abs(agreed_amount - s.total) > 0.005:
            return {"error": f"the total changed to {s.total_display}; please review it again"}
        consents = consent_ids if consent_ids is not None else s.default_consents(sms_opt_in)
        required = {
            term.consent_id for term in s.terms
            if term.required or term.confirmation == "required"
        }
        missing_consents = sorted(required - set(consents))
        if missing_consents:
            return {"error": f"missing required consent: {', '.join(missing_consents)}"}
        mode = self.cfg.confirm_mode if self.cfg else "real_with_fallback"
        reservation: Optional[Reservation] = None
        failure = None
        if mode != "simulated":
            try:
                reservation = await self.backend.confirm(t.draft_booking_id, s.total_display, consents, self.language)
            except SixtError as e:
                failure = str(e)
                driver = self._driver()
                if driver and ("driver" in failure.lower() or s.missing_driver_fields):
                    try:
                        await self.backend.set_driver(t.draft_booking_id, driver, self.language)
                        reservation = await self.backend.confirm(t.draft_booking_id, s.total_display, consents,
                                                                 self.language)
                        failure = None
                    except SixtError as e2:
                        failure = str(e2)
            if failure and mode == "real":
                await self.audit("confirm_failed", {"booking_id": t.draft_booking_id}, {"error": failure})
                return {"error": failure}
        if reservation is None:
            reservation = Reservation(reservation_id=f"SIM-{random.randint(100000, 999999)}", simulated=True,
                                      source="simulated", message=failure or "simulated by configuration")
        t.status = "confirmed"
        t.confirmation_number = reservation.reservation_id
        t.reservation = reservation.model_dump() | {"total": s.total_display, "confirmed_at": datetime.now().isoformat(timespec="seconds"),
                                                    "consent_ids": consents}
        t.refresh_stage()
        await self.audit("confirm", {"booking_id": t.draft_booking_id, "agreed_total": s.total_display,
                                     "consent_ids": consents}, t.reservation)
        return {"confirmation_number": reservation.reservation_id, "simulated": reservation.simulated,
                "total": s.total_display, "note": reservation.message}


def _compact_context(ctx: dict) -> dict:
    """What the LLM needs to speak; the full payload goes to the UI."""
    out: dict = {"hints": ctx.get("hints", []), "sources": ctx.get("sources", {})}
    for k in ("pickup", "destination"):
        if ctx.get(k):
            w = ctx[k].get("weather") or {}
            out[k] = {"place": ctx[k]["place"],
                      "weather": [{"date": d["date"], "condition": d["condition"], "max_c": d.get("temp_max_c")}
                                  for d in w.get("days", [])] or w.get("reason")}
            if ctx[k].get("assumed"):
                out[k]["assumed"] = True
    if ctx.get("route"):
        r = ctx["route"]
        out["route"] = {k: r.get(k) for k in ("from", "to", "distance_km", "duration_h", "countries",
                                              "max_elevation_m", "snow_on_route", "source")}
    if ctx.get("rules"):
        out["road_rules"] = [f"{r['title']}: {r['detail']}" + (" (verify in SIXT terms)" if r.get("verify_in_terms") else "")
                             for r in ctx["rules"]]
    for k in ("traffic", "return_plan", "flight", "calendar"):
        if ctx.get(k):
            out[k] = ctx[k]
    return out
