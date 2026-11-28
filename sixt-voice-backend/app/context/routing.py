"""Route intelligence: real OSRM driving route, sampled along its geometry.
Elevation/countries/weather for the samples come from one Open-Meteo call
(see ContextService). Offline mode estimates distance from great-circle x1.25."""
from __future__ import annotations

from .geo import Place, haversine_km

OSRM_URL = "https://router.project-osrm.org/route/v1/driving/{a};{b}"
SAMPLES = 10


def _sample(coords: list[list[float]], n: int = SAMPLES) -> list[tuple[float, float]]:
    """GeoJSON [lon, lat] -> n evenly spaced (lat, lon) points incl. both ends."""
    if not coords:
        return []
    if len(coords) <= n:
        return [(c[1], c[0]) for c in coords]
    step = (len(coords) - 1) / (n - 1)
    return [(coords[round(i * step)][1], coords[round(i * step)][0]) for i in range(n)]


async def live_route(client, a: Place, b: Place) -> dict:
    url = OSRM_URL.format(a=f"{a.lon},{a.lat}", b=f"{b.lon},{b.lat}")
    r = await client.get(url, params={"overview": "simplified", "geometries": "geojson"})
    r.raise_for_status()
    data = r.json()
    if data.get("code") != "Ok" or not data.get("routes"):
        raise ValueError(f"no route: {data.get('code')}")
    route = data["routes"][0]
    return {"distance_km": round(route["distance"] / 1000), "duration_min": round(route["duration"] / 60),
            "samples": _sample(route["geometry"]["coordinates"]), "source": "osrm"}


def offline_route(a: Place, b: Place) -> dict:
    km = haversine_km((a.lat, a.lon), (b.lat, b.lon)) * 1.25
    samples = [(a.lat + (b.lat - a.lat) * i / (SAMPLES - 1), a.lon + (b.lon - a.lon) * i / (SAMPLES - 1))
               for i in range(SAMPLES)]
    return {"distance_km": round(km), "duration_min": round(km / 88 * 60), "samples": samples,
            "source": "offline estimate"}


def offline_elevation(lat: float, lon: float) -> float:
    """Very coarse: the Alpine main ridge between ~46.6 and 47.4 N is high ground."""
    if 46.3 <= lat <= 47.45 and 9.5 <= lon <= 13.5:
        return 1370.0
    if 45.8 <= lat <= 47.8 and 6.0 <= lon <= 16.0:
        return 700.0
    return 400.0
