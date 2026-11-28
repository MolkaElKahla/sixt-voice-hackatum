"""Evidence-based recommendations ("upselling" only when it helps the customer).

Every recommendation is deterministic and carries:
  context (why now), evidence (facts + sources), action (what we'd do),
  cost_delta (computed by pricing.py from SIXT prices), impact, confidence.
Rules:
  * nothing is recommended just because it exists;
  * declined recommendations are never surfaced again;
  * paid items are only ever *proposed* (requires_consent) - never auto-added;
  * no invented urgency, availability or prices.
"""
from __future__ import annotations

from typing import Optional

from . import pricing
from .models import TripState
from .sixt.base import BookingOptions, brand_matches

CATEGORY_ORDER = {"safety": 0, "legal": 1, "savings": 2, "comfort": 3, "info": 4}


def _rec(id, type, category, title, context, evidence, action, cost_delta=None, currency="EUR", impact="",
         confidence="medium", source="", requires_consent=False) -> dict:
    return {"id": id, "type": type, "category": category, "title": title, "context": context,
            "evidence": evidence, "action": action, "cost_delta": cost_delta, "currency": currency,
            "impact": impact, "confidence": confidence, "source": source, "requires_consent": requires_consent}


def _addon(options: Optional[BookingOptions], *keywords: str):
    if not options:
        return None
    for a in options.addons:
        name = a.name.lower()
        if any(k in name for k in keywords):
            return a
    return None


def recommend(trip: TripState, ranked: Optional[dict], ctx: Optional[dict],
              options: Optional[BookingOptions] = None, selected: Optional[dict] = None) -> list[dict]:
    ctx = ctx or {}
    ranked = ranked or {}
    current = selected or (ranked.get("primary") or [None])[0]
    route = ctx.get("route") or {}
    dest_wx = (ctx.get("destination") or {}).get("weather") or {}
    rules = ctx.get("rules") or []
    days = (options.days if options else None) or (pricing.rental_days(trip.pickup_at, trip.dropoff_at)
                                                   if trip.pickup_at and trip.dropoff_at else None)
    adults = trip.travellers.adults or (trip.passengers if trip.passengers else None) or 1
    out: list[dict] = []

    # 1. Winter equipment (safety/legal) ------------------------------------------
    winter_rules = [r for r in rules if r.get("kind") == "winter"]
    if winter_rules or route.get("snow_on_route"):
        ev = [{"fact": r["detail"], "source": r["source"]} for r in winter_rules]
        if route.get("snow_on_route"):
            ev.append({"fact": f"snow forecast along the route (up to {route.get('max_elevation_m')} m)",
                       "source": route.get("weather_source")})
        elif route.get("mountain_pass"):
            ev.append({"fact": f"the route climbs to about {route.get('max_elevation_m')} m",
                       "source": "open-meteo elevation along the OSRM route"})
        addon = _addon(options, "winter", "snow chain", "chains")
        if addon:
            action = {"kind": "add_addon", "code": addon.code, "name": addon.name}
            cost, consent = addon.cost_for_rental, True
            impact = "legal compliance and grip on snowy mountain roads"
        else:
            action = {"kind": "confirm_at_pickup",
                      "text": "No winter add-on is offered for this booking; ask the counter to confirm the car has "
                              "winter tyres for Austria and Italy, or request snow chains."}
            cost, consent = 0.0, False
            impact = "avoids a fine or being turned back on the Brenner, and keeps you safe"
        out.append(_rec("winter_equipment", "winter_equipment", "safety", "Winter equipment for the route",
                        "Your drive crosses the Alps during the winter-equipment season.", ev, action, cost,
                        impact=impact, confidence="high" if winter_rules else "medium",
                        source="road rules + route + weather", requires_consent=consent))

    # 2. Mileage (savings) - needs real plans from the SIXT booking ---------------
    if options and route.get("round_trip_km"):
        incl = next((m for m in options.mileage if not m.unlimited and m.included_km), None)
        unl = next((m for m in options.mileage if m.unlimited), None)
        expected = route["round_trip_km"] * 1.1  # +10% for local driving at the destination
        a = pricing.mileage_assessment(expected, incl.included_km if incl else None,
                                       incl.extra_km_cost if incl else None,
                                       unl.cost_for_rental if unl else None)
        if a and a.get("unlimited_recommended") and unl:
            out.append(_rec(
                "unlimited_mileage", "mileage", "savings", "Unlimited kilometres",
                f"Your round trip is about {a['expected_km']} km; this rate includes {a['included_km']} km.",
                [{"fact": f"{a['over_km']} km over at {incl.extra_km_cost} EUR/km = {a['overage_cost']} EUR",
                  "source": "SIXT mileage plans + OSRM distance"},
                 {"fact": f"unlimited costs {unl.cost_for_rental} EUR", "source": "SIXT mileage plans"}],
                {"kind": "select_mileage", "code": unl.code, "name": unl.name}, unl.cost_for_rental,
                impact=f"saves about {a['saving_with_unlimited']} EUR versus paying per kilometre",
                confidence="high", source="SIXT + OSRM", requires_consent=True))

    # 3. Cross-border (legal/contract) --------------------------------------------
    countries = route.get("countries") or []
    if len(set(countries)) > 1:
        addon = _addon(options, "cross-border", "cross border", "foreign")
        ev = [{"fact": f"route crosses {', '.join(countries)}", "source": route.get("source")}]
        if addon:
            ev.append({"fact": f"SIXT offers '{addon.name}' for {addon.price_label}", "source": "SIXT add-ons"})
            out.append(_rec("cross_border", "cross_border", "legal", "Cross-border driving",
                            "You're taking the car out of Germany.", ev,
                            {"kind": "add_addon", "code": addon.code, "name": addon.name}, addon.cost_for_rental,
                            impact="keeps the rental valid abroad; check the terms for country restrictions",
                            confidence="medium", source="SIXT add-on list; terms to verify", requires_consent=True))
        elif not options:
            out.append(_rec("cross_border", "cross_border", "legal", "Cross-border driving",
                            "You're taking the car out of Germany.", ev,
                            {"kind": "info", "text": "I'll check the cross-border option once the car is chosen."},
                            None, confidence="medium", source="route"))

    # 4. Additional driver (comfort/safety on long drives) -------------------------
    drive_h = route.get("duration_h") or 0
    if adults >= 2 and drive_h >= 4:
        addon = _addon(options, "additional driver")
        ev = [{"fact": f"about {drive_h} h of driving each way", "source": route.get("source")},
              {"fact": f"{adults} adults travelling", "source": "conversation"}]
        out.append(_rec("additional_driver", "additional_driver", "comfort", "Share the driving",
                        "It's a long drive and you're two adults.", ev,
                        {"kind": "add_addon", "code": addon.code, "name": addon.name} if addon
                        else {"kind": "info", "text": "an additional driver can be added once the car is chosen"},
                        addon.cost_for_rental if addon else None,
                        impact="you can take turns, which is safer on a 7-hour drive", confidence="high",
                        source="SIXT add-ons" if addon else "route", requires_consent=bool(addon)))

    # 5. Child seat ----------------------------------------------------------------
    if trip.travellers.children:
        addon = _addon(options, "child seat", "baby seat", "booster")
        out.append(_rec("child_seat", "child_seat", "safety", "Child seat",
                        f"You're travelling with {trip.travellers.children} child(ren).",
                        [{"fact": "children need an approved child restraint", "source": "EU road rules"}],
                        {"kind": "add_addon", "code": addon.code, "name": addon.name, "quantity": trip.travellers.children}
                        if addon else {"kind": "info", "text": "child seats can be added once the car is chosen"},
                        pricing.option_cost(addon.amount, addon.unit, days or 1, trip.travellers.children)
                        if addon else None, impact="legally required and safer", confidence="high",
                        source="SIXT add-ons" if addon else "conversation", requires_consent=bool(addon)))

    # 6. Convertible for sunny weather (comfort upgrade) ----------------------------
    convs = [c for c in ranked.get("convertibles") or []
             if brand_matches(c["title"].split()[0], trip.preferences.brands)]
    party = trip.party_size() or 1
    if (convs and current and current.get("type") != "convertible" and dest_wx.get("available")
            and dest_wx.get("sunny_days") and (dest_wx.get("max_temp_c") or 0) >= 18):
        conv = next((c for c in convs if c["seats"] >= party), None)
        if conv:
            d = pricing.delta(current["total"], conv["total"])
            budget = trip.preferences.budget_total
            fits = budget is None or conv["total"] <= budget
            if fits and d <= max(60.0, current["total"] * 0.5):
                caveat = ""
                if conv["bags"] < current["bags"] or trip.travellers.pets:
                    caveat = f" Less boot space ({conv['bags']} bags vs {current['bags']})" + \
                             (" and a tighter fit for the dog." if trip.travellers.pets else ".")
                out.append(_rec(
                    "convertible_upgrade", "upgrade", "comfort", f"{conv['title']} for the sunshine",
                    f"{dest_wx['sunny_days']} sunny day(s) up to {dest_wx['max_temp_c']} C at your destination.",
                    [{"fact": f"forecast: {', '.join(dest_wx.get('conditions', []))}", "source": dest_wx.get("source")},
                     {"fact": f"{conv['title']} available at {conv['total']} EUR vs {current['total']} EUR",
                      "source": "SIXT offers"}],
                    {"kind": "switch_vehicle", "offer_id": conv["offer_id"], "title": conv["title"]}, d,
                    impact="top-down driving in the sun." + caveat, confidence="medium",
                    source="weather + SIXT offers", requires_consent=True))

    # 7. Return a little earlier = one rental day less (savings) --------------------
    if trip.pickup_at and trip.dropoff_at and current:
        per_day = pricing.money(pricing.D(current["total"]) / max(days or 1, 1))
        s = pricing.day_boundary_saving(trip.pickup_at, trip.dropoff_at, per_day)
        if s:
            out.append(_rec(
                "return_earlier", "timing", "savings", "Return a little earlier",
                f"Your return is {s['over_hours']} h past a full 24-hour rental day.",
                [{"fact": f"{s['days_now']} rental days now, {s['days_if_earlier']} if returned by "
                          f"{s['suggested_return_at'][11:]}", "source": "SIXT bills started 24h periods"}],
                {"kind": "adjust_time", "dropoff_at": s["suggested_return_at"]}, -s["estimated_saving"],
                impact=f"likely saves about {s['estimated_saving']} EUR (I'd re-check the exact price)",
                confidence="medium", source="pricing rule (estimate)", requires_consent=True))

    # 8. Protection - transparent, never fear-based ---------------------------------
    if options and options.protection and (drive_h >= 4 or len(set(countries)) > 1):
        none = next((p for p in options.protection if (p.amount or 0) == 0), None)
        mid = next((p for p in options.protection if p.deductible and "no deductible" in p.deductible.lower()), None)
        if mid:
            out.append(_rec(
                "protection_review", "protection", "info", "Protection options",
                "Long, cross-border trip: worth a conscious choice on cover.",
                [{"fact": f"without a package: {none.deductible if none else 'deductible applies'}", "source": "SIXT"},
                 {"fact": f"{mid.name}: {mid.deductible}, {mid.cost_for_rental} EUR for the rental", "source": "SIXT"}],
                {"kind": "select_protection", "code": mid.code, "name": mid.name}, mid.cost_for_rental,
                impact="removes the deductible; your own credit card may already cover some of this",
                confidence="high", source="SIXT protection packages", requires_consent=True))

    # 9. Traffic / flight / calendar timing ------------------------------------------
    tr = ctx.get("traffic") or {}
    if tr.get("advice"):
        out.append(_rec("leave_earlier", "timing", "info", "Beat the traffic", tr["reason"],
                        [{"fact": tr["advice"], "source": "simulated traffic pattern"}],
                        {"kind": "adjust_time", "pickup_at": tr.get("suggested_departure")}, 0.0,
                        impact=f"about {tr['expected_delay_min']} minutes saved", confidence="low",
                        source="simulated", requires_consent=True))
    fl = ctx.get("flight") or {}
    if fl.get("pickup_conflict"):
        out.append(_rec("flight_pickup_shift", "timing", "info", "Move pickup to match your flight",
                        f"Flight {fl['flight']} now lands {fl['expected_arrival'][11:]}.",
                        [{"fact": f"{fl['status']}, {fl['delay_min']} min", "source": fl["source"]}],
                        {"kind": "adjust_time", "pickup_at": fl["suggested_pickup_at"]}, 0.0,
                        impact="the car is ready when you are", confidence="medium", source=fl["source"],
                        requires_consent=True))

    # 10. Destination notices (ZTL) ----------------------------------------------------
    for r in rules:
        if r["id"] == "it_ztl":
            out.append(_rec("ztl_notice", "notice", "info", r["title"], r["detail"],
                            [{"fact": r["detail"], "source": r["source"]}], {"kind": "info"}, 0.0,
                            impact="avoids camera fines", confidence="high", source=r["source"]))

    out = [r for r in out if r["id"] not in trip.rejected_recommendations]
    for r in out:
        r["accepted"] = r["id"] in trip.accepted_recommendations
    out.sort(key=lambda r: CATEGORY_ORDER.get(r["category"], 9))
    return out


def compact(recs: list[dict]) -> list[dict]:
    """What the LLM sees: enough to speak naturally, no noise."""
    return [{"id": r["id"], "title": r["title"], "why": r["context"], "impact": r["impact"],
             "cost_delta": r["cost_delta"], "action": r["action"], "confidence": r["confidence"],
             "evidence": [e["fact"] for e in r["evidence"]][:3], "needs_yes": r["requires_consent"],
             **({"accepted": True} if r.get("accepted") else {})} for r in recs]
