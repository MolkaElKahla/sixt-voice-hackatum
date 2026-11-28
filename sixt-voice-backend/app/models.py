"""TripState: the single source of truth for the whole rental journey.

The LLM never has to "remember" facts from chat history. Every turn it gets the
current trip injected into the system prompt, and it writes to it only through
the `update_trip` tool, which validates and merges.

`draft_view()` keeps the legacy key names the iOS `TripDraft.parse` reads
(pickup_location, pickup_at, quote{total,currency,offer}, status, ...), so the
existing app keeps rendering while new fields are added alongside.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

CORE_SLOTS = ("pickup_location", "pickup_at", "dropoff_at")
SCALAR_FIELDS = (
    "destination",
    "pickup_location",
    "dropoff_location",
    "pickup_at",
    "dropoff_at",
    "vehicle_class",
    "transmission",
    "driver_age",
    "passengers",
    "flight_number",
)
# Changing any of these after a vehicle was selected discards the SIXT booking draft.
BOOKING_AFFECTING = {"pickup_location", "dropoff_location", "pickup_at", "dropoff_at", "vehicle_class",
                     "transmission", "driver_age", "brands"}
# Changing these only needs a re-search (destination changes route/weather, not the booking).
SEARCH_AFFECTING = BOOKING_AFFECTING | {"passengers", "travellers", "comfort", "budget_total", "ev"}

Status = Literal["collecting", "quoted", "awaiting_confirmation", "confirmed"]
Stage = Literal["discovery", "planning", "research", "recommendation", "configuration", "booking",
                "preparation", "pickup", "on_trip", "return", "completed"]


class TripProfile(BaseModel):
    """Soft context ("vibe") inferred from how the user talks."""

    purpose: Optional[str] = None  # ski, roadtrip, business, airport_transfer...
    vibe: Optional[str] = None  # relaxed, spontaneous, luxury, budget...
    party: Optional[str] = None  # "couple with a dog", "family with 2 kids"
    luggage: Optional[str] = None  # "skis", "2 suitcases"
    notes: list[str] = Field(default_factory=list)


class Travellers(BaseModel):
    adults: Optional[int] = None
    children: int = 0
    child_ages: list[int] = Field(default_factory=list)
    pets: list[str] = Field(default_factory=list)  # ["dog"]


class Preferences(BaseModel):
    brands: list[str] = Field(default_factory=list)  # hard filter when set ("I only drive BMW")
    comfort: Optional[str] = None  # comfortable | sporty | economical | luxury | spacious
    budget_total: Optional[float] = None  # EUR for the whole rental
    ev: Optional[bool] = None


class TripState(BaseModel):
    # what the customer wants
    destination: Optional[str] = None  # where they drive to (route/weather); NOT the return branch
    pickup_location: Optional[str] = None
    dropoff_location: Optional[str] = None  # None = same as pickup
    pickup_at: Optional[str] = None  # ISO 8601 local, e.g. 2026-12-04T17:00
    dropoff_at: Optional[str] = None
    vehicle_class: Optional[str] = None
    transmission: Optional[Literal["automatic", "manual"]] = None
    extras: list[str] = Field(default_factory=list)  # semantic extras the customer asked for
    driver_age: Optional[int] = None
    passengers: Optional[int] = None
    flight_number: Optional[str] = None
    travellers: Travellers = Field(default_factory=Travellers)
    preferences: Preferences = Field(default_factory=Preferences)
    trip: TripProfile = Field(default_factory=TripProfile)
    accepted_recommendations: list[str] = Field(default_factory=list)
    rejected_recommendations: list[str] = Field(default_factory=list)

    # what the agent has done
    selected_offer_id: Optional[str] = None
    selected_offer: Optional[dict] = None
    booking_options: Optional[dict] = None  # normalized BookingOptions dump
    booking_config: dict = Field(default_factory=dict)  # {mileage, protection, addons{code:qty}}
    summary: Optional[dict] = None  # normalized Summary dump
    quote: Optional[dict] = None  # legacy card: {total, currency, offer_summary}
    draft_booking_id: Optional[str] = None  # SIXT booking_id (draft until confirmed)
    confirmation_number: Optional[str] = None
    reservation: Optional[dict] = None
    status: Status = "collecting"
    stage: Stage = "discovery"

    # ------------------------------------------------------------------
    def missing(self) -> list[str]:
        return [s for s in CORE_SLOTS if not getattr(self, s)]

    def party_size(self) -> Optional[int]:
        if self.passengers:
            return self.passengers
        if self.travellers.adults:
            return self.travellers.adults + (self.travellers.children or 0)
        return None

    def _reset_booking(self) -> None:
        self.selected_offer_id = None
        self.selected_offer = None
        self.booking_options = None
        self.booking_config = {}
        self.summary = None
        self.quote = None
        self.draft_booking_id = None
        self.status = "collecting"

    def apply(self, fields: dict) -> dict:
        """Merge fields from the LLM. Returns {changed, errors, invalidated}."""
        if self.status == "confirmed":
            allowed = {"trip", "flight_number", "destination"}  # journey info can still evolve
            if set(k for k, v in fields.items() if v not in (None, "", [], {})) - allowed:
                return {"changed": [], "errors": ["booking already confirmed; changes need a new booking"],
                        "invalidated": False}

        changed: list[str] = []
        errors: list[str] = []
        clean: dict = {}

        for key in SCALAR_FIELDS:
            val = fields.get(key)
            if val is None or val == "":
                continue
            if key in ("pickup_at", "dropoff_at"):
                try:
                    val = datetime.fromisoformat(str(val)).strftime("%Y-%m-%dT%H:%M")
                except ValueError:
                    errors.append(f"{key} must be ISO 8601 local time like 2026-12-04T10:00")
                    continue
            elif key == "transmission":
                val = str(val).lower()
                if val not in ("automatic", "manual"):
                    errors.append("transmission must be 'automatic' or 'manual'")
                    continue
            elif key in ("driver_age", "passengers"):
                try:
                    val = int(val)
                except (ValueError, TypeError):
                    errors.append(f"{key} must be an integer")
                    continue
            elif isinstance(val, str):
                val = val.strip()
            clean[key] = val

        p = clean.get("pickup_at", self.pickup_at)
        d = clean.get("dropoff_at", self.dropoff_at)
        if p and d and datetime.fromisoformat(d) <= datetime.fromisoformat(p):
            errors.append("dropoff_at must be after pickup_at; times not updated")
            clean.pop("pickup_at", None)
            clean.pop("dropoff_at", None)

        for key, val in clean.items():
            if getattr(self, key) != val:
                setattr(self, key, val)
                changed.append(key)

        for e in fields.get("add_extras") or []:
            if e not in self.extras:
                self.extras.append(e)
                changed.append("extras")
        for e in fields.get("remove_extras") or []:
            if e in self.extras:
                self.extras.remove(e)
                changed.append("extras")

        tv = fields.get("travellers") or {}
        if isinstance(tv, dict):
            for k in ("adults", "children"):
                if tv.get(k) is not None:
                    try:
                        v = int(tv[k])
                    except (TypeError, ValueError):
                        errors.append(f"travellers.{k} must be an integer")
                        continue
                    if getattr(self.travellers, k) != v:
                        setattr(self.travellers, k, v)
                        changed.append("travellers")
            for age in tv.get("child_ages") or []:
                if isinstance(age, int) and age not in self.travellers.child_ages:
                    self.travellers.child_ages.append(age)
                    changed.append("travellers")
            for pet in tv.get("pets") or []:
                pet = str(pet).lower().strip()
                if pet and pet not in self.travellers.pets:
                    self.travellers.pets.append(pet)
                    changed.append("travellers")

        pref = fields.get("preferences") or {}
        if isinstance(pref, dict):
            if pref.get("brands") is not None:
                brands = [str(b).strip() for b in pref["brands"] if str(b).strip()]
                if [b.lower() for b in brands] != [b.lower() for b in self.preferences.brands]:
                    self.preferences.brands = brands
                    changed.append("brands")
            if pref.get("comfort") and pref["comfort"] != self.preferences.comfort:
                self.preferences.comfort = str(pref["comfort"])
                changed.append("comfort")
            if pref.get("budget_total") is not None:
                try:
                    b = float(pref["budget_total"])
                    if b != self.preferences.budget_total:
                        self.preferences.budget_total = b
                        changed.append("budget_total")
                except (TypeError, ValueError):
                    errors.append("preferences.budget_total must be a number")
            if pref.get("ev") is not None and bool(pref["ev"]) != self.preferences.ev:
                self.preferences.ev = bool(pref["ev"])
                changed.append("ev")

        trip = fields.get("trip") or {}
        for k in ("purpose", "vibe", "party", "luggage"):
            if trip.get(k):
                setattr(self.trip, k, trip[k])
        for n in trip.get("notes") or []:
            if n not in self.trip.notes:
                self.trip.notes.append(n)

        for rid in fields.get("reject_recommendations") or []:
            if rid not in self.rejected_recommendations:
                self.rejected_recommendations.append(rid)
            if rid in self.accepted_recommendations:
                self.accepted_recommendations.remove(rid)
        for rid in fields.get("accept_recommendations") or []:
            if rid not in self.accepted_recommendations:
                self.accepted_recommendations.append(rid)
            if rid in self.rejected_recommendations:
                self.rejected_recommendations.remove(rid)

        invalidated = False
        if set(changed) & BOOKING_AFFECTING and self.status in ("quoted", "awaiting_confirmation"):
            self._reset_booking()
            invalidated = True
        self.refresh_stage()
        return {"changed": sorted(set(changed)), "errors": errors, "invalidated": invalidated}

    def refresh_stage(self) -> None:
        if self.stage in ("preparation", "pickup", "on_trip", "return", "completed"):
            return
        if self.status == "confirmed":
            self.stage = "preparation"
        elif self.status == "awaiting_confirmation":
            self.stage = "booking"
        elif self.status == "quoted":
            self.stage = "configuration"
        elif not self.missing():
            self.stage = "research" if self.stage in ("discovery", "planning") else self.stage
        elif any(getattr(self, s) for s in ("destination", "pickup_location", "pickup_at")) or self.preferences.brands:
            self.stage = "planning"

    # ------------------------------------------------------------------
    def draft_view(self) -> dict:
        """Compact, legacy-compatible card (also injected into the LLM prompt)."""
        d = self.model_dump(exclude_none=True, exclude={"selected_offer", "booking_options", "summary",
                                                        "reservation", "booking_config"})
        d["trip"] = {k: v for k, v in d["trip"].items() if v}
        if not d["trip"]:
            d.pop("trip")
        tv = {k: v for k, v in d.pop("travellers").items() if v}
        if tv:
            d["travellers"] = tv
        pref = {k: v for k, v in d.pop("preferences").items() if v not in (None, [], "")}
        if pref:
            d["preferences"] = pref
        for k in ("extras", "accepted_recommendations", "rejected_recommendations"):
            if not d.get(k):
                d.pop(k, None)
        if d.get("quote"):
            q = d["quote"]
            d["quote"] = {"total": q.get("total"), "currency": q.get("currency"), "offer": q.get("offer_summary")}
        if self.booking_config:
            d["booking_config"] = self.booking_config
        if self.summary:
            d["summary"] = {"total": self.summary.get("total_display"), "add_ons": self.summary.get("add_ons"),
                            "mileage": self.summary.get("mileage"), "protection": self.summary.get("protection")}
        return d

    # kept for older callers
    prompt_view = draft_view


BookingDraft = TripState  # backward-compatible name
