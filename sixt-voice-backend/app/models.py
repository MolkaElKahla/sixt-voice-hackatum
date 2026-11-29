"""TripState: the single source of truth for the whole rental journey.

The LLM never has to "remember" facts from chat history. Every turn it gets the
current trip injected into the system prompt, and it writes to it only through
the `update_trip` tool, which validates and merges.

`draft_view()` keeps the legacy key names the iOS `TripDraft.parse` reads
(pickup_location, pickup_at, quote{total,currency,offer}, status, ...), so the
existing app keeps rendering while new fields are added alongside.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal, Optional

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
BOOKING_AFFECTING = {
    "pickup_location",
    "dropoff_location",
    "pickup_at",
    "dropoff_at",
    "vehicle_class",
    "transmission",
    "driver_age",
    "brands",
}
# Changing these only needs a re-search (destination changes route/weather, not the booking).
SEARCH_AFFECTING = BOOKING_AFFECTING | {"passengers", "travellers", "comfort", "budget_total", "ev"}

Status = Literal["collecting", "quoted", "awaiting_confirmation", "confirmed"]
Stage = Literal[
    "discovery",
    "planning",
    "research",
    "recommendation",
    "configuration",
    "booking",
    "preparation",
    "pickup",
    "on_trip",
    "return",
    "completed",
]


def _parse_strict_int(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        return int(s)
    return int(raw)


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
    # provenance per slot: {slot: {value, status, source, confidence, ambiguous, note, turn}}
    #   status: user_provided | confirmed | inferred   (absent = unknown)
    slot_meta: dict[str, dict] = Field(default_factory=dict)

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
        """Core slots that are unknown, or known only through an ambiguous phrase ("next Friday")."""
        return [s for s in CORE_SLOTS if not getattr(self, s) or (self.slot_meta.get(s) or {}).get("ambiguous")]

    def assumed(self) -> list[str]:
        """Slots holding an inferred (not customer-stated) value."""
        return [k for k, m in self.slot_meta.items() if m.get("status") == "inferred" and not m.get("ambiguous")]

    def note_slot(self, slot: str, value, status: str, source: str, confidence: float = 1.0,
                  ambiguous: bool = False, note: str | None = None, turn: int = 0) -> None:
        self.slot_meta[slot] = {"value": value, "status": status, "source": source,
                                "confidence": round(confidence, 2), "ambiguous": ambiguous, "note": note,
                                "turn": turn}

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
        if not isinstance(fields, dict):
            return {"changed": [], "errors": ["fields must be a dictionary"], "invalidated": False}

        if self.status == "confirmed":
            allowed = {"trip", "flight_number", "destination"}  # journey info can still evolve
            non_empty_keys = {k for k, v in fields.items() if v not in (None, "", [], {})}
            if non_empty_keys - allowed:
                return {
                    "changed": [],
                    "errors": ["booking already confirmed; changes need a new booking"],
                    "invalidated": False,
                }

        changed: list[str] = []
        errors: list[str] = []
        clean: dict[str, Any] = {}

        for key in SCALAR_FIELDS:
            val = fields.get(key)
            if val is None or val == "":
                continue
            if key in ("pickup_at", "dropoff_at"):
                try:
                    val = datetime.fromisoformat(str(val).strip()).strftime("%Y-%m-%dT%H:%M")
                except ValueError:
                    errors.append(f"{key} must be ISO 8601 local time like 2026-12-04T10:00")
                    continue
            elif key == "transmission":
                val = str(val).strip().lower()
                if val not in ("automatic", "manual"):
                    errors.append("transmission must be 'automatic' or 'manual'")
                    continue
            elif key in ("driver_age", "passengers"):
                try:
                    parsed_int = _parse_strict_int(val)
                    if parsed_int is None:
                        raise ValueError
                    val = parsed_int
                except (ValueError, TypeError):
                    errors.append(f"{key} must be an integer")
                    continue
                if key == "driver_age" and not (18 <= val <= 99):
                    errors.append("driver_age must be between 18 and 99")
                    continue
                if key == "passengers" and not (1 <= val <= 20):
                    errors.append("passengers must be between 1 and 20")
                    continue
            elif isinstance(val, str):
                val = val.strip()
                if not val:
                    continue
            clean[key] = val

        p_str = clean.get("pickup_at", self.pickup_at)
        d_str = clean.get("dropoff_at", self.dropoff_at)
        if p_str and d_str:
            try:
                p_dt = datetime.fromisoformat(str(p_str))
                d_dt = datetime.fromisoformat(str(d_str))
                if d_dt <= p_dt:
                    errors.append("dropoff_at must be after pickup_at; times not updated")
                    clean.pop("pickup_at", None)
                    clean.pop("dropoff_at", None)
            except ValueError:
                errors.append("pickup_at and dropoff_at must be valid ISO 8601 local times")
                clean.pop("pickup_at", None)
                clean.pop("dropoff_at", None)

        for key, val in clean.items():
            if getattr(self, key) != val:
                setattr(self, key, val)
                changed.append(key)

        for e in fields.get("add_extras") or []:
            extra = str(e).strip().lower()
            if extra and extra not in self.extras:
                self.extras.append(extra)
                changed.append("extras")
        for e in fields.get("remove_extras") or []:
            extra = str(e).strip().lower()
            if extra in self.extras:
                self.extras.remove(extra)
                changed.append("extras")

        tv = fields.get("travellers")
        if isinstance(tv, dict):
            for k in ("adults", "children"):
                if tv.get(k) is not None:
                    try:
                        v = _parse_strict_int(tv[k])
                        if v is None:
                            raise ValueError
                    except (TypeError, ValueError):
                        errors.append(f"travellers.{k} must be an integer")
                        continue
                    if k == "adults" and not (1 <= v <= 20):
                        errors.append("travellers.adults must be between 1 and 20")
                        continue
                    if k == "children" and not (0 <= v <= 20):
                        errors.append("travellers.children must be between 0 and 20")
                        continue
                    if getattr(self.travellers, k) != v:
                        setattr(self.travellers, k, v)
                        changed.append("travellers")
            for age in tv.get("child_ages") or []:
                parsed_age = _parse_strict_int(age)
                if parsed_age is not None and 0 <= parsed_age <= 17:
                    if parsed_age not in self.travellers.child_ages:
                        self.travellers.child_ages.append(parsed_age)
                        changed.append("travellers")
                elif parsed_age is not None:
                    errors.append("traveller child ages must be between 0 and 17")
            for pet in tv.get("pets") or []:
                pet_clean = str(pet).strip().lower()
                if pet_clean and pet_clean not in self.travellers.pets:
                    self.travellers.pets.append(pet_clean)
                    changed.append("travellers")
        for pet in fields.get("remove_pets") or []:
            pet_clean = str(pet).strip().lower()
            if pet_clean in self.travellers.pets:
                self.travellers.pets.remove(pet_clean)
                changed.append("travellers")

        # one party size, never two conflicting ones: passengers <-> travellers.adults + children
        if "passengers" in clean and "passengers" in changed:
            kids = self.travellers.children or 0
            if self.passengers - kids >= 1 and self.travellers.adults != self.passengers - kids:
                self.travellers.adults = self.passengers - kids
        elif isinstance(tv, dict) and (tv.get("adults") is not None or tv.get("children") is not None)                 and self.travellers.adults:
            total = self.travellers.adults + (self.travellers.children or 0)
            if self.passengers != total:
                self.passengers = total
                changed.append("passengers")

        pref = fields.get("preferences")
        if isinstance(pref, dict):
            if pref.get("brands") is not None:
                brands = [str(b).strip() for b in pref["brands"] if str(b).strip()]
                if [b.lower() for b in brands] != [b.lower() for b in self.preferences.brands]:
                    self.preferences.brands = brands
                    changed.append("brands")
            if pref.get("comfort") is not None:
                comfort_val = str(pref["comfort"]).strip().lower()
                if comfort_val and comfort_val != self.preferences.comfort:
                    self.preferences.comfort = comfort_val
                    changed.append("comfort")
            if pref.get("budget_total") is not None:
                try:
                    raw_budget = pref["budget_total"]
                    if isinstance(raw_budget, bool):
                        raise ValueError
                    b = float(raw_budget)
                    if not math.isfinite(b) or b < 0:
                        raise ValueError
                    if b != self.preferences.budget_total:
                        self.preferences.budget_total = b
                        changed.append("budget_total")
                except (TypeError, ValueError):
                    errors.append("preferences.budget_total must be a number")
            if pref.get("ev") is not None and bool(pref["ev"]) != self.preferences.ev:
                self.preferences.ev = bool(pref["ev"])
                changed.append("ev")

        trip_patch = fields.get("trip")
        if isinstance(trip_patch, dict):
            for k in ("purpose", "vibe", "party", "luggage"):
                val = trip_patch.get(k)
                if isinstance(val, str) and val.strip():
                    setattr(self.trip, k, val.strip())
            for n in trip_patch.get("notes") or []:
                note = str(n).strip()
                if note and note not in self.trip.notes:
                    self.trip.notes.append(note)

        for rid in fields.get("reject_recommendations") or []:
            rid_str = str(rid).strip()
            if not rid_str:
                continue
            if rid_str not in self.rejected_recommendations:
                self.rejected_recommendations.append(rid_str)
            if rid_str in self.accepted_recommendations:
                self.accepted_recommendations.remove(rid_str)
        for rid in fields.get("accept_recommendations") or []:
            rid_str = str(rid).strip()
            if not rid_str:
                continue
            if rid_str not in self.accepted_recommendations:
                self.accepted_recommendations.append(rid_str)
            if rid_str in self.rejected_recommendations:
                self.rejected_recommendations.remove(rid_str)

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
        d = self.model_dump(
            exclude_none=True,
            exclude={"selected_offer", "booking_options", "summary", "reservation", "booking_config", "slot_meta"},
        )
        if isinstance(d.get("trip"), dict):
            d["trip"] = {k: v for k, v in d["trip"].items() if v}
            if not d["trip"]:
                d.pop("trip")
        if isinstance(d.get("travellers"), dict):
            tv = {k: v for k, v in d.pop("travellers").items() if v}
            if tv:
                d["travellers"] = tv
        if isinstance(d.get("preferences"), dict):
            pref = {k: v for k, v in d.pop("preferences").items() if v not in (None, [], "")}
            if pref:
                d["preferences"] = pref
        for k in ("extras", "accepted_recommendations", "rejected_recommendations"):
            if not d.get(k):
                d.pop(k, None)
        if isinstance(d.get("quote"), dict):
            q = d["quote"]
            d["quote"] = {"total": q.get("total"), "currency": q.get("currency"), "offer": q.get("offer_summary")}
        assumed = [k for k in self.assumed() if k in d or k in ("passengers", "adults")]
        if assumed:
            d["assumed"] = assumed
        unclear = [k for k, m in self.slot_meta.items() if m.get("ambiguous")]
        if unclear:
            d["unclear"] = unclear
        if self.booking_config:
            d["booking_config"] = self.booking_config
        if isinstance(self.summary, dict):
            d["summary"] = {
                "total": self.summary.get("total_display"),
                "add_ons": self.summary.get("add_ons"),
                "mileage": self.summary.get("mileage"),
                "protection": self.summary.get("protection"),
            }
        return d

    # kept for older callers
    prompt_view = draft_view


BookingDraft = TripState  # backward-compatible name