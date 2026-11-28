"""Deterministic vehicle filtering + ranking with human-readable reasons.

Hard rules: seats >= party, requested transmission, "I only drive BMW"
(brand list is a hard filter; if nothing matches we say so instead of quietly
showing other brands). Everything else is a transparent score.
"""
from __future__ import annotations

import statistics
from typing import Optional

from .models import TripState
from .sixt.base import CLASS_TO_BUCKETS, Offer, brand_matches


def luggage_need(trip: TripState) -> int:
    party = trip.party_size() or 1
    need = max(2, party)
    if trip.travellers.pets:
        need += 2  # a dog crate / bed takes real boot space
    if trip.travellers.children:
        need += 1
    lug = (trip.trip.luggage or "").lower()
    if any(w in lug for w in ("ski", "snowboard", "bike", "golf")):
        need += 2
    if any(w in lug for w in ("lots", "a lot", "heavy", "big", "3 suitcases", "4 suitcases")):
        need += 1
    return need


def search_buckets(trip: TripState) -> list[str]:
    """Which SIXT car-group buckets to query. Convertibles are always included so the
    recommender can evaluate a weather-based upgrade with real availability and price."""
    cls = (trip.vehicle_class or "").lower()
    if cls in CLASS_TO_BUCKETS:
        buckets = list(CLASS_TO_BUCKETS[cls])
    elif trip.preferences.ev:
        buckets = ["electric", "suv", "wagon"]
    else:
        buckets = ["wagon", "suv", "sedan"]
        if (trip.party_size() or 0) > 5:
            buckets = ["van", "suv"]
    if "convertible" not in buckets:
        buckets.append("convertible")
    return buckets


def score(offer: Offer, trip: TripState, *, min_total: float, median_total: float,
          snow: bool = False) -> tuple[float, list[str]]:
    s, why = 100.0, []
    pets = bool(trip.travellers.pets)
    comfort = (trip.preferences.comfort or trip.trip.vibe or "").lower()
    need = luggage_need(trip)
    if offer.bags >= need:
        s += 20
        why.append(f"room for {offer.bags} bags" + (" plus the dog" if pets else ""))
    else:
        s -= 15 * (need - offer.bags)
    if pets:
        bonus = {"wagon": 25, "suv": 18, "van": 15, "sedan": 0, "coupe": -20, "convertible": -40}.get(offer.bucket, 0)
        s += bonus
        if offer.bucket == "wagon":
            why.append("estate boot is easy for a dog to get in and out of")
        elif offer.bucket == "suv":
            why.append("SUV boot works well for a dog")
    if "comfort" in comfort or "relax" in comfort or "spacious" in comfort:
        s += {"wagon": 15, "suv": 15, "sedan": 8, "van": 5, "coupe": -5, "convertible": -10}.get(offer.bucket, 0)
        if offer.transmission == "automatic":
            s += 5
        if offer.bags <= 2:
            s -= 15
    if ("sport" in comfort or "fun" in comfort) and not trip.travellers.children:
        s += {"convertible": 20, "coupe": 20}.get(offer.bucket, 0)
    if trip.travellers.children and offer.bucket in ("convertible", "coupe"):
        s -= 60  # a baby seat / kids need a proper back seat and boot
    if "econom" in comfort or "cheap" in comfort or "budget" in comfort:
        s -= (offer.total - min_total) / max(min_total, 1) * 40
    cls = (trip.vehicle_class or "").lower()
    if cls and offer.bucket in CLASS_TO_BUCKETS.get(cls, []):
        s += 40
    if trip.preferences.ev is True and offer.is_electric:
        s += 30
        why.append("fully electric")
    if snow and offer.drivetrain == "AWD":
        s += 15
        why.append("all-wheel drive for the snow")
    # price: cheaper is better, and absurd outliers (an M5 at 10x) are pushed down unless luxury was asked for
    s -= (offer.total - min_total) / max(min_total, 1) * 15
    if offer.total > 2.5 * median_total and "lux" not in comfort:
        s -= 60
    budget = trip.preferences.budget_total
    if budget is not None and offer.total > budget:
        s -= 60
        why.append("over your budget")
    if trip.preferences.brands and brand_matches(offer.brand, trip.preferences.brands):
        why.append(f"{offer.brand}, as you prefer")  # last: the trip-specific reason is the one worth saying
    return round(s, 1), why


def rank(offers: list[Offer], trip: TripState, *, snow: bool = False, top: int = 3) -> dict:
    notes: list[str] = []
    party = trip.party_size() or 1
    pool = [o for o in offers if o.seats >= party]
    if trip.transmission:
        pool = [o for o in pool if (o.transmission or "").lower() == trip.transmission] or pool
    brands = trip.preferences.brands
    brand_pool = [o for o in pool if brand_matches(o.brand, brands)] if brands else pool
    if brands and not brand_pool:
        notes.append(f"no {'/'.join(brands)} available for these dates; showing the closest alternatives")
        brand_pool = pool
    if not brand_pool:
        return {"primary": [], "convertibles": [], "notes": notes or ["nothing available for these dates"],
                "brand_matches": 0, "considered": len(offers)}

    totals = [o.total for o in brand_pool]
    min_total, median_total = min(totals), statistics.median(totals)
    scored = []
    for o in brand_pool:
        sc, why = score(o, trip, min_total=min_total, median_total=median_total, snow=snow)
        scored.append((sc, o, why))
    scored.sort(key=lambda x: (-x[0], x[1].total))
    wants_convertible = (trip.vehicle_class or "").lower() == "convertible" and not trip.travellers.children
    primary = [(sc, o, why) for sc, o, why in scored if wants_convertible or o.bucket != "convertible"]
    convertibles = sorted([o for o in brand_pool if o.bucket == "convertible"], key=lambda o: o.total)
    return {
        "primary": [{**o.compact(), "score": sc, "reasons": why} for sc, o, why in primary[:top]],
        "convertibles": [o.compact() for o in convertibles[:2]],
        "notes": notes,
        "brand_matches": len([o for o in pool if brand_matches(o.brand, brands)]) if brands else None,
        "considered": len(offers),
    }


def best(ranked: dict) -> Optional[dict]:
    return ranked["primary"][0] if ranked.get("primary") else None
