"""Traffic. Typical duration is real (OSRM). LIVE congestion needs a commercial
key (TomTom/HERE/Google); none is configured, so congestion is a SIMULATED
heuristic based on well-known patterns, always labelled `source: simulated`.
Set TRAFFIC_API_KEY + implement `LiveTrafficProvider` to make it real."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional


def simulated(depart_at: Optional[str], typical_min: Optional[int], outbound_from_city: bool = True) -> Optional[dict]:
    if not depart_at or not typical_min:
        return None
    try:
        typical = int(typical_min)
    except (TypeError, ValueError):
        return None
    if typical <= 0:
        return None
    try:
        t = datetime.fromisoformat(depart_at)
    except (TypeError, ValueError):
        return None
    wd, h, winter = t.weekday(), t.hour, t.month in (12, 1, 2, 3)
    level, delay, window, why = "normal", 0, None, "no usual congestion at that time"
    if wd == 4 and 14 <= h <= 19:
        level, delay, window, why = "heavy", 35, (14, 19), "Friday-afternoon getaway traffic out of the city"
    elif wd == 6 and 15 <= h <= 20:
        level, delay, window, why = "heavy", 30, (15, 20), "Sunday return traffic"
    elif wd == 5 and winter and 7 <= h <= 11:
        level, delay, window, why = "moderate", 25, (7, 11), "Saturday-morning ski traffic towards the Alps"
    elif wd < 5 and (7 <= h <= 9 or 16 <= h <= 18):
        level, delay, window, why = "moderate", 15, (7, 9) if h < 12 else (16, 18), "weekday rush hour"
    out = {"typical_min": typical, "expected_delay_min": delay, "expected_min": typical + delay,
           "level": level, "reason": why, "source": "simulated"}
    if window and delay >= 25:
        earlier = t.replace(hour=window[0], minute=0) - timedelta(minutes=30)
        out["advice"] = (f"leaving around {earlier:%H:%M} instead of {t:%H:%M} would likely avoid about "
                         f"{delay} minutes of delay")
        out["suggested_departure"] = earlier.strftime("%Y-%m-%dT%H:%M")
    return out
