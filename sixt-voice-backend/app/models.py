"""The booking draft: the single source of truth for the conversation.

The LLM never has to "remember" slots from chat history. Every turn it gets
the current draft injected into the system prompt, and it writes to it through
the `update_booking_draft` tool.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

CORE_SLOTS = ("pickup_location", "pickup_at", "dropoff_at")
SCALAR_FIELDS = (
    "pickup_location",
    "dropoff_location",
    "pickup_at",
    "dropoff_at",
    "vehicle_class",
    "transmission",
    "driver_age",
    "passengers",
)
# Changing any of these after a quote exists invalidates the quote/draft.
BOOKING_AFFECTING = set(SCALAR_FIELDS) | {"extras"}


class TripProfile(BaseModel):
    """Soft context ("vibe") inferred from how the user talks."""

    purpose: Optional[str] = None  # ski, roadtrip, business, airport_transfer, move...
    vibe: Optional[str] = None  # relaxed, spontaneous, luxury, budget...
    party: Optional[str] = None  # "4 friends", "family with 2 kids"
    luggage: Optional[str] = None  # "skis", "2 suitcases"
    notes: list[str] = Field(default_factory=list)


class BookingDraft(BaseModel):
    pickup_location: Optional[str] = None
    dropoff_location: Optional[str] = None  # None = same as pickup
    pickup_at: Optional[str] = None  # ISO 8601 local, e.g. 2026-12-04T10:00
    dropoff_at: Optional[str] = None
    vehicle_class: Optional[str] = None
    transmission: Optional[Literal["automatic", "manual"]] = None
    extras: list[str] = Field(default_factory=list)
    driver_age: Optional[int] = None
    passengers: Optional[int] = None
    trip: TripProfile = Field(default_factory=TripProfile)

    selected_offer_id: Optional[str] = None
    quote: Optional[dict] = None
    draft_booking_id: Optional[str] = None
    confirmation_number: Optional[str] = None
    status: Literal["collecting", "quoted", "awaiting_confirmation", "confirmed"] = "collecting"

    # ------------------------------------------------------------------
    def missing(self) -> list[str]:
        return [s for s in CORE_SLOTS if not getattr(self, s)]

    def _reset_quote(self) -> None:
        self.selected_offer_id = None
        self.quote = None
        self.draft_booking_id = None
        self.status = "collecting"

    def apply(self, fields: dict) -> dict:
        """Merge fields from the LLM. Returns {changed, errors, invalidated}."""
        if self.status == "confirmed":
            return {"changed": [], "errors": ["booking already confirmed; start a new booking"], "invalidated": False}

        changed: list[str] = []
        errors: list[str] = []
        clean: dict = {}

        for key in SCALAR_FIELDS:
            val = fields.get(key)
            if val is None or val == "":
                continue
            if key in ("pickup_at", "dropoff_at"):
                try:
                    datetime.fromisoformat(str(val))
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
            clean[key] = val

        # time order check on the merged result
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

        trip = fields.get("trip") or {}
        for k in ("purpose", "vibe", "party", "luggage"):
            if trip.get(k):
                setattr(self.trip, k, trip[k])
        for n in trip.get("notes") or []:
            if n not in self.trip.notes:
                self.trip.notes.append(n)

        invalidated = False
        if set(changed) & BOOKING_AFFECTING and self.status != "collecting":
            self._reset_quote()
            invalidated = True
        return {"changed": sorted(set(changed)), "errors": errors, "invalidated": invalidated}

    # ------------------------------------------------------------------
    def prompt_view(self) -> dict:
        """Compact view injected into the LLM prompt (no empty fields)."""
        d = self.model_dump(exclude_none=True)
        d["trip"] = {k: v for k, v in d["trip"].items() if v}
        if not d["trip"]:
            d.pop("trip")
        if not d.get("extras"):
            d.pop("extras", None)
        if d.get("quote"):
            q = d["quote"]
            d["quote"] = {"total": q.get("total"), "currency": q.get("currency"), "offer": q.get("offer_summary")}
        return d
