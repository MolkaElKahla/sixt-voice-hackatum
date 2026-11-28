"""After the booking: preparation, pickup, during the trip, return.

Real data: station title/address/coordinates/opening hours (SIXT
SuggestLocations/SelectLocation), route duration (OSRM), weather (Open-Meteo).
Simulated (always flagged): online check-in action, the parking spot / key
locker assignment, flight status, live traffic. With PICKUP_ASSIGNMENT=none we
never invent a spot: we say what is known and give the next best instruction.
"""
from __future__ import annotations

import zlib
from datetime import datetime, timedelta
from typing import Optional

from .models import TripState

EMERGENCY = {"sixt_roadside_assistance": "24/7 SIXT roadside assistance: number on your rental agreement and in the SIXT app",
             "eu_emergency": "112"}
TRIGGERS = ("day_before", "flight_delayed", "arrived", "on_trip", "return_eve", "returned")


class PickupAssignmentProvider:
    """Stand-in for SIXT's vehicle-assignment system (not exposed by the hackathon MCP)."""

    def __init__(self, mode: str = "simulated"):
        self.mode = mode

    def assignment(self, trip: TripState) -> Optional[dict]:
        if self.mode != "simulated" or not trip.confirmation_number:
            return None
        h = zlib.crc32(trip.confirmation_number.encode())
        station = (trip.pickup_location or "").lower()
        if "airport" in station and "munich" in station:
            where = {"parking": "the rental car park, level 3", "spot": str(40 + h % 30),
                     "walk": "From arrivals, follow the 'Car Rental / Mietwagen' signs to the SIXT desk."}
        else:
            where = {"parking": "SIXT return/pickup area, level " + str(1 + h % 3), "spot": str(10 + h % 50),
                     "walk": "Follow the 'Car Rental' signs to the SIXT desk."}
        return {**where, "plate": f"M-SX {1000 + h % 9000}",
                "keys": "Collect the key at the SIXT desk, or use the SIXT app's digital key if it's offered",
                "simulated": True, "source": "simulated assignment (SIXT assignment API not available)"}


class JourneyService:
    def __init__(self, assignment_mode: str = "simulated"):
        self.assignments = PickupAssignmentProvider(assignment_mode)

    # ------------------------------------------------------------------ views
    def checklist(self, trip: TripState, station: Optional[dict] = None) -> list[dict]:
        items = [
            {"id": "online_checkin", "title": "Online check-in",
             "detail": "Check in ahead in the SIXT app to skip most of the paperwork at the counter.",
             "action_url": "sixt://checkin" + (f"?reservation={trip.confirmation_number}" if trip.confirmation_number else ""),
             "done": False, "simulated": True, "source": "check-in action is simulated (no check-in API in the MCP)"},
            {"id": "licence", "title": "Driving licence",
             "detail": "Bring a valid driving licence for every driver; held for at least one year.",
             "done": False, "source": "SIXT rental requirements (verify for your rate)"},
            {"id": "id", "title": "ID card or passport", "detail": "Required for the main driver.",
             "done": False, "source": "SIXT rental requirements"},
            {"id": "card", "title": "Credit card in the driver's name",
             "detail": "Payment is at pickup; a deposit is blocked on the card.",
             "done": False, "source": "SIXT booking summary: pay on pickup"},
        ]
        if trip.travellers.pets:
            items.append({"id": "pet", "title": "Pet travel kit", "detail": "Crate or harness for the dog, and a blanket "
                          "for the boot to avoid a cleaning fee.", "done": False,
                          "source": "SIXT rental information (verify)"})
        if station and station.get("opening_hours"):
            items.append({"id": "hours", "title": "Branch opening hours",
                          "detail": f"{station['title']}: {'; '.join(station['opening_hours'])}", "done": True,
                          "source": station.get("source", "sixt")})
        return items

    def pickup_guidance(self, trip: TripState, station: Optional[dict] = None) -> dict:
        g: dict = {"station": station or {"title": trip.pickup_location}, "pickup_at": trip.pickup_at,
                   "vehicle": (trip.selected_offer or {}).get("title"),
                   "reservation": trip.confirmation_number,
                   "documents": ["driving licence", "ID or passport", "credit card in the driver's name"]}
        a = self.assignments.assignment(trip)
        if a:
            g["assignment"] = a
            g["instruction"] = (f"Your car is in {a['parking']}, spot {a['spot']} (plate {a['plate']}). "
                                f"{a['keys']}. {a['walk']}")
        else:
            g["instruction"] = ("The exact parking spot is assigned at the counter. Head to the SIXT desk at "
                                f"{(station or {}).get('title') or trip.pickup_location} with your reservation number.")
            g["assignment"] = None
        g["contacts"] = EMERGENCY
        return g

    def return_plan(self, trip: TripState, ctx: Optional[dict]) -> dict:
        rp = (ctx or {}).get("return_plan") or {}
        out = {"return_station": trip.dropoff_location or trip.pickup_location, "return_at": trip.dropoff_at,
               "fuel": "Return with the same fuel level as at pickup (or book the refuelling service).",
               "checklist": ["remove personal items", "photos of the car at return", "keys to the SIXT desk or key box"]}
        if rp:
            out.update(leave_destination_by=rp["leave_destination_by"], drive_min=rp["drive_min"],
                       source=rp["source"])
        return out

    def info(self, trip: TripState, ctx: Optional[dict], station: Optional[dict]) -> dict:
        return {"stage": trip.stage, "reservation": trip.confirmation_number,
                "checklist": self.checklist(trip, station), "pickup": self.pickup_guidance(trip, station),
                "return": self.return_plan(trip, ctx), "contacts": EMERGENCY}

    # ------------------------------------------------------------------ proactive
    def notification(self, trigger: str, trip: TripState, ctx: Optional[dict], station: Optional[dict],
                     flight: Optional[dict] = None) -> Optional[dict]:
        """One proactive message for a journey moment. `speak` is what the voice says."""
        ctx = ctx or {}
        route = ctx.get("route") or {}
        if trigger == "day_before":
            trip.stage = "preparation"
            when = datetime.fromisoformat(trip.pickup_at) if trip.pickup_at else None
            wx = ((ctx.get("pickup") or {}).get("weather") or {}).get("days") or [{}]
            weather_bit = f" It'll be {wx[0].get('condition')} at pickup." if wx[0].get("condition") else ""
            speak = (f"Your trip starts tomorrow{f' at {when:%H:%M}' if when else ''}. You can already do online "
                     f"check-in now, which saves time at the counter.{weather_bit}")
            if route.get("snow_on_route"):
                speak += " There's snow forecast on the Brenner, so double-check the winter tyres at pickup."
            return {"kind": "checkin_reminder", "title": "Check in for tomorrow", "body": speak, "speak": speak,
                    "actions": [{"id": "online_checkin", "label": "Check in now", "url": "sixt://checkin"}]}
        if trigger == "flight_delayed" and flight:
            if flight.get("pickup_conflict"):
                speak = (f"Your flight is now expected to land at {flight['expected_arrival'][11:]}, "
                         f"{flight['delay_min']} minutes late. Your pickup is at {trip.pickup_at[11:]}. Want me to "
                         f"move it to {flight['suggested_pickup_at'][11:]}?")
            else:
                speak = f"Your flight is running {flight['delay_min']} minutes late, but your pickup time still works."
            return {"kind": "flight_delay", "title": "Flight delayed", "body": speak, "speak": speak,
                    "data": flight, "simulated": True,
                    "actions": [{"id": "shift_pickup", "label": "Move pickup",
                                 "pickup_at": flight.get("suggested_pickup_at")}] if flight.get("pickup_conflict") else []}
        if trigger == "arrived":
            trip.stage = "pickup"
            g = self.pickup_guidance(trip, station)
            st = (station or {}).get("title") or trip.pickup_location
            speak = f"Welcome to {st}. " + g["instruction"]
            return {"kind": "pickup_guidance", "title": "Your car is ready", "body": speak, "speak": speak, "data": g,
                    "simulated": bool(g.get("assignment"))}
        if trigger == "on_trip":
            trip.stage = "on_trip"
            bits = []
            tr = ctx.get("traffic") or {}
            if route.get("snow_on_route"):
                bits.append("Snow is forecast on the pass ahead, so take it easy and keep chains handy.")
            if any(r["id"] == "at_vignette" for r in ctx.get("rules") or []):
                bits.append("Reminder: you'll need the Austrian vignette before the border; buy the digital one now.")
            if any(r["id"] == "it_ztl" for r in ctx.get("rules") or []):
                bits.append("In Florence, park outside the ZTL zone to avoid camera fines.")
            if tr.get("advice"):
                bits.append(f"Traffic is building ({tr['reason']}).")
            speak = " ".join(bits) or "All clear on your route. Enjoy the drive."
            return {"kind": "on_trip", "title": "On the road", "body": speak, "speak": speak}
        if trigger == "return_eve":
            trip.stage = "return"
            rp = self.return_plan(trip, ctx)
            ret = datetime.fromisoformat(trip.dropoff_at) if trip.dropoff_at else None
            speak = f"Your rental ends tomorrow{f' at {ret:%H:%M}' if ret else ''} at {rp['return_station']}."
            if rp.get("leave_destination_by"):
                leave = datetime.fromisoformat(rp["leave_destination_by"])
                speak += f" The drive is about {round(rp['drive_min'] / 60, 1)} hours, so I'd leave around {leave:%H:%M}."
            speak += " Remember to bring it back with the same fuel level."
            return {"kind": "return_reminder", "title": "Return tomorrow", "body": speak, "speak": speak, "data": rp}
        if trigger == "returned":
            trip.stage = "completed"
            speak = "Thanks for bringing the car back. Your final invoice will arrive by email. Safe travels!"
            return {"kind": "completed", "title": "Trip complete", "body": speak, "speak": speak}
        return None

    def due(self, trip: TripState, now: datetime, sent: set[str]) -> list[str]:
        """Time-based triggers for the background ticker (only after confirmation)."""
        if trip.status != "confirmed" or not trip.pickup_at:
            return []
        p = datetime.fromisoformat(trip.pickup_at)
        r = datetime.fromisoformat(trip.dropoff_at) if trip.dropoff_at else None
        out = []
        if "day_before" not in sent and p - timedelta(hours=30) <= now < p:
            out.append("day_before")
        if r and "return_eve" not in sent and r - timedelta(hours=20) <= now < r:
            out.append("return_eve")
        return out
