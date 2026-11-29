"""Weather: live Open-Meteo forecasts (multi-point, so one call covers a whole
route), a deterministic offline generator, and a labelled demo override."""
from __future__ import annotations

import zlib
from datetime import date, timedelta
from typing import Optional

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
DAILY = "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,snowfall_sum,wind_speed_10m_max"
MAX_FORECAST_DAYS = 15


def condition(code: Optional[int]) -> str:
    if code is None:
        return "unknown"
    if code in (0, 1):
        return "sunny"
    if code == 2:
        return "partly cloudy"
    if code == 3:
        return "overcast"
    if code in (45, 48):
        return "fog"
    if code in (56, 57, 66, 67):
        return "freezing rain"
    if 51 <= code <= 65 or 80 <= code <= 82:
        return "rain"
    if 71 <= code <= 77 or code in (85, 86):
        return "snow"
    if code >= 95:
        return "thunderstorm"
    return "unknown"


async def live_current(client, lat: float, lon: float) -> dict:
    """Current conditions at one point (same Open-Meteo forecast API, `current=` block)."""
    r = await client.get(FORECAST_URL, params={"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}",
                                               "current": "temperature_2m,weather_code,is_day",
                                               "timezone": "auto"})
    r.raise_for_status()
    cur = (r.json() or {}).get("current") or {}
    if cur.get("weather_code") is None:
        raise ValueError("no current weather in the response")
    return {"weather_code": int(cur["weather_code"]), "temperature_c": cur.get("temperature_2m"),
            "is_day": bool(cur.get("is_day")), "observed_at": cur.get("time"), "source": "open-meteo"}


def _day(d: str, code, tmax, tmin, precip, snow, wind) -> dict:
    return {"date": d, "condition": condition(code), "code": code, "temp_max_c": tmax, "temp_min_c": tmin,
            "precip_mm": precip, "snow_cm": snow, "wind_kmh": wind}


def in_forecast_range(start: date, end: date, today: Optional[date] = None) -> bool:
    today = today or date.today()
    return end >= today and start <= today + timedelta(days=MAX_FORECAST_DAYS)


async def live_points(client, points: list[tuple[float, float]], start: date, end: date) -> list[dict]:
    """One Open-Meteo call for N points. Returns per point {elevation_m, timezone, days[]}."""
    today = date.today()
    start = max(start, today)
    end = min(end, today + timedelta(days=MAX_FORECAST_DAYS))
    params = {"latitude": ",".join(f"{p[0]:.4f}" for p in points),
              "longitude": ",".join(f"{p[1]:.4f}" for p in points),
              "daily": DAILY, "timezone": "auto", "start_date": start.isoformat(), "end_date": end.isoformat()}
    r = await client.get(FORECAST_URL, params=params)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict):
        data = [data]
    out = []
    for loc in data:
        dl = loc.get("daily") or {}
        days = [_day(t, *(dl.get(k, [None] * len(dl.get("time", [])))[i] for k in
                         ("weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_sum",
                          "snowfall_sum", "wind_speed_10m_max")))
                for i, t in enumerate(dl.get("time") or [])]
        out.append({"elevation_m": loc.get("elevation"), "timezone": loc.get("timezone"), "days": days,
                    "source": "open-meteo"})
    return out


COLD = {"DE", "AT", "CH", "CZ"}


def offline_point(key: str, country: Optional[str], elevation: Optional[float], start: date, end: date,
                  mode: str = "auto") -> dict:
    """Deterministic stand-in when live data is off or unreachable (clearly labelled)."""
    days = []
    d = start
    while d <= end:
        if mode in ("snow", "sunny", "rain"):
            cond = mode
        else:
            r = zlib.crc32(f"{key}{d.isoformat()}".encode()) % 10
            winter = d.month in (11, 12, 1, 2, 3)
            high = (elevation or 0) > 900
            if winter and (country in COLD or high):
                cond = "snow" if (high and r < 5) or r < 2 else ("overcast" if r < 7 else "rain")
            elif d.month in (6, 7, 8):
                cond = "sunny" if r < 8 else "rain"
            else:
                cond = ["sunny", "partly cloudy", "overcast", "rain"][r % 4]
        warm = d.month in (5, 6, 7, 8, 9)
        tmax = {"snow": -1, "sunny": 25 if warm else 10, "rain": 9, "overcast": 6, "partly cloudy": 12 if warm else 7}[cond]
        days.append({"date": d.isoformat(), "condition": cond, "code": None, "temp_max_c": tmax,
                     "temp_min_c": tmax - 7, "precip_mm": {"snow": 10, "rain": 8}.get(cond, 0),
                     "snow_cm": 8 if cond == "snow" else 0, "wind_kmh": 15})
        d += timedelta(days=1)
    return {"elevation_m": elevation, "timezone": None, "days": days, "source": "offline estimate"}


def apply_override(point: dict, override: str) -> dict:
    """Demo knob: force a condition but keep everything else; labelled so nobody mistakes it for a forecast."""
    if override not in ("sunny", "snow", "rain"):
        return point
    days = []
    for d in point["days"]:
        nd = dict(d, condition=override)
        if override == "sunny":
            nd.update(temp_max_c=max(d.get("temp_max_c") or 0, 22), precip_mm=0, snow_cm=0)
        elif override == "snow":
            nd.update(temp_max_c=min(d.get("temp_max_c") or 0, -1), snow_cm=max(d.get("snow_cm") or 0, 10))
        else:
            nd.update(precip_mm=max(d.get("precip_mm") or 0, 8), snow_cm=0)
        days.append(nd)
    return {**point, "days": days, "source": f"{point['source']} + demo override ({override})"}


def summarize(days: list[dict]) -> dict:
    if not days:
        return {"available": False}
    conds = [d["condition"] for d in days]
    tmax = [d["temp_max_c"] for d in days if d.get("temp_max_c") is not None]
    return {"available": True, "conditions": conds, "sunny_days": conds.count("sunny"),
            "snow_days": sum(1 for d in days if d["condition"] == "snow" or (d.get("snow_cm") or 0) > 0),
            "max_temp_c": max(tmax) if tmax else None, "min_temp_c": min(tmax) if tmax else None}
