"""Flight status. No flight-data key is configured, so this is a SIMULATED
provider (always labelled). Plug a real one (AeroDataBox, FlightAware...) in
behind the same `status()` signature."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional


class SimulatedFlightProvider:
    source = "simulated"

    def __init__(self):
        self.delays: dict[str, int] = {}  # flight -> minutes, set by demo triggers

    def set_delay(self, flight: str, minutes: int) -> None:
        self.delays[flight.replace(" ", "").upper()] = minutes

    def status(self, flight: Optional[str], pickup_at: Optional[str],
               scheduled_arrival: Optional[str] = None) -> Optional[dict]:
        if not flight or not pickup_at:
            return None
        key = flight.replace(" ", "").upper()
        p = datetime.fromisoformat(pickup_at)
        sched = datetime.fromisoformat(scheduled_arrival) if scheduled_arrival else p - timedelta(minutes=45)
        delay = self.delays.get(key, 0)
        eta = sched + timedelta(minutes=delay)
        ready_at = eta + timedelta(minutes=30)  # deplaning + walk to the SIXT desk
        out = {"flight": flight, "scheduled_arrival": sched.strftime("%Y-%m-%dT%H:%M"),
               "expected_arrival": eta.strftime("%Y-%m-%dT%H:%M"), "delay_min": delay,
               "status": "delayed" if delay > 0 else "on time", "source": self.source}
        if ready_at > p:
            out["pickup_conflict"] = True
            out["suggested_pickup_at"] = (ready_at + timedelta(minutes=(15 - ready_at.minute % 15) % 15)
                                          ).strftime("%Y-%m-%dT%H:%M")
        return out
