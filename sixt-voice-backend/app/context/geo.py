"""Places: a small gazetteer (instant, offline, used for partial-transcript prefetch)
backed by live Open-Meteo geocoding for everything else."""
from __future__ import annotations

import math
import re
from typing import Optional

from pydantic import BaseModel

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"


class Place(BaseModel):
    name: str
    lat: float
    lon: float
    country: Optional[str] = None  # ISO-3166 alpha-2
    kind: str = "city"  # city | airport | country
    assumed: bool = False  # country-level destination -> representative city
    source: str = "gazetteer"


# name/aliases -> (display, lat, lon, country, kind)
GAZETTEER: list[tuple[tuple[str, ...], str, float, float, str, str]] = [
    (("munich airport", "muc", "flughafen münchen", "munich international airport"), "Munich Airport", 48.3539, 11.7873, "DE", "airport"),
    (("munich", "münchen", "muenchen"), "Munich", 48.1371, 11.5754, "DE", "city"),
    (("frankfurt airport", "fra"), "Frankfurt Airport", 50.0507, 8.5713, "DE", "airport"),
    (("frankfurt",), "Frankfurt", 50.1109, 8.6821, "DE", "city"),
    (("berlin",), "Berlin", 52.5200, 13.4050, "DE", "city"),
    (("hamburg",), "Hamburg", 53.5511, 9.9937, "DE", "city"),
    (("stuttgart",), "Stuttgart", 48.7758, 9.1829, "DE", "city"),
    (("cologne", "köln", "koeln"), "Cologne", 50.9375, 6.9603, "DE", "city"),
    (("garching",), "Garching", 48.2489, 11.6510, "DE", "city"),
    (("salzburg",), "Salzburg", 47.8095, 13.0550, "AT", "city"),
    (("innsbruck",), "Innsbruck", 47.2692, 11.4041, "AT", "city"),
    (("vienna", "wien"), "Vienna", 48.2082, 16.3738, "AT", "city"),
    (("zurich", "zürich"), "Zurich", 47.3769, 8.5417, "CH", "city"),
    (("florence", "firenze"), "Florence", 43.7696, 11.2558, "IT", "city"),
    (("milan", "milano"), "Milan", 45.4642, 9.1900, "IT", "city"),
    (("rome", "roma"), "Rome", 41.9028, 12.4964, "IT", "city"),
    (("venice", "venezia"), "Venice", 45.4408, 12.3155, "IT", "city"),
    (("verona",), "Verona", 45.4384, 10.9916, "IT", "city"),
    (("bologna",), "Bologna", 44.4949, 11.3426, "IT", "city"),
    (("lake garda", "gardasee", "garda"), "Lake Garda", 45.6389, 10.7181, "IT", "city"),
    (("bolzano", "bozen"), "Bolzano", 46.4983, 11.3548, "IT", "city"),
    (("tuscany", "toscana"), "Florence", 43.7696, 11.2558, "IT", "city"),
    (("paris",), "Paris", 48.8566, 2.3522, "FR", "city"),
    (("prague", "praha"), "Prague", 50.0755, 14.4378, "CZ", "city"),
]

# country-only destinations -> representative city (marked assumed=True; the agent asks where exactly)
COUNTRIES = {
    "italy": ("IT", "Verona"), "italien": ("IT", "Verona"), "austria": ("AT", "Innsbruck"),
    "österreich": ("AT", "Innsbruck"), "switzerland": ("CH", "Zurich"), "schweiz": ("CH", "Zurich"),
    "france": ("FR", "Paris"), "czechia": ("CZ", "Prague"), "czech republic": ("CZ", "Prague"),
    "germany": ("DE", "Munich"),
}

TZ_COUNTRY = {
    "Europe/Berlin": "DE", "Europe/Vienna": "AT", "Europe/Rome": "IT", "Europe/Zurich": "CH",
    "Europe/Paris": "FR", "Europe/Prague": "CZ", "Europe/Ljubljana": "SI", "Europe/Zagreb": "HR",
    "Europe/Amsterdam": "NL", "Europe/Brussels": "BE", "Europe/Copenhagen": "DK", "Europe/Vaduz": "LI",
    "Europe/Luxembourg": "LU", "Europe/Madrid": "ES", "Europe/Budapest": "HU", "Europe/Warsaw": "PL",
    "Europe/San_Marino": "SM", "Europe/Vatican": "VA", "Europe/Monaco": "MC",
}
COUNTRY_NAMES = {"DE": "Germany", "AT": "Austria", "IT": "Italy", "CH": "Switzerland", "FR": "France",
                 "CZ": "Czechia", "SI": "Slovenia", "HR": "Croatia", "NL": "Netherlands", "BE": "Belgium",
                 "LI": "Liechtenstein", "HU": "Hungary", "PL": "Poland", "DK": "Denmark", "ES": "Spain"}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower().strip())


def lookup(name: str) -> Optional[Place]:
    n = _norm(name)
    if not n:
        return None
    if n in COUNTRIES:
        cc, city = COUNTRIES[n]
        p = lookup(city)
        if p:
            return p.model_copy(update={"assumed": True, "kind": "country", "country": cc})
    best = None
    for aliases, display, lat, lon, cc, kind in GAZETTEER:
        for a in aliases:
            if n == a or re.search(rf"\b{re.escape(a)}\b", n):
                if best is None or len(a) > best[0]:
                    best = (len(a), Place(name=display, lat=lat, lon=lon, country=cc, kind=kind))
    return best[1] if best else None


def detect_places(text: str) -> list[str]:
    """Places mentioned in a (partial) transcript, longest alias first, no overlaps."""
    t = _norm(text)
    found: list[tuple[int, str]] = []
    taken: list[tuple[int, int]] = []
    cands = [(a, d) for aliases, d, *_ in GAZETTEER for a in aliases] + [(c, c.title()) for c in COUNTRIES]
    for alias, display in sorted(cands, key=lambda x: -len(x[0])):
        for m in re.finditer(rf"\b{re.escape(alias)}\b", t):
            if any(not (m.end() <= s or m.start() >= e) for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            if display not in [f[1] for f in found]:
                found.append((m.start(), display))
    return [d for _, d in sorted(found)]


async def geocode(client, name: str, live: bool) -> Optional[Place]:
    hit = lookup(name)
    if hit or not live or client is None:
        return hit
    query = re.split(r",| in ", name)[0].strip()
    try:
        r = await client.get(GEOCODE_URL, params={"name": query, "count": 5, "language": "en", "format": "json"})
        results = (r.json() or {}).get("results") or []
    except Exception:  # noqa: BLE001
        return None
    if not results:
        return None
    results.sort(key=lambda x: -(x.get("population") or 0))
    x = results[0]
    return Place(name=x.get("name", name), lat=x["latitude"], lon=x["longitude"], country=x.get("country_code"),
                 kind="city", source="open-meteo geocoding")


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def offline_country(lat: float, lon: float) -> Optional[str]:
    """Coarse offline estimate for the Alpine corridor only (live mode uses Open-Meteo timezones)."""
    if 10.4 <= lon <= 13.1:
        if lat >= 47.58:
            return "DE"
        if lat >= 47.0:
            return "AT"
        if lat >= 36.5:
            return "IT"
    if 5.9 <= lon < 10.4 and 45.8 <= lat <= 47.8:
        return "CH"
    if lat >= 47.3 and 6.0 <= lon <= 15.0:
        return "DE"
    return None
