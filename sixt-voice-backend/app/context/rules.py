"""Curated road rules for the countries a route crosses.

Each rule cites a public source. Anything about SIXT's own contract
(cross-border, pets) is flagged `verify_in_terms` unless SIXT data confirms it:
the agent must not present it as a SIXT policy it has verified.
"""
from __future__ import annotations

from datetime import date


def _in_window(d: date, start: tuple[int, int], end: tuple[int, int]) -> bool:
    """Seasonal window that may wrap the year end, e.g. (11, 15) -> (4, 15)."""
    md = (d.month, d.day)
    return (start <= md <= end) if start <= end else (md >= start or md <= end)


COUNTRY_RULES = {
    "AT": [
        dict(id="at_vignette", kind="toll", title="Austrian motorway vignette",
             detail="Austrian motorways and expressways require a vignette (digital vignette available online). "
                    "The Brenner motorway A13 additionally charges a separate section toll.",
             source="asfinag.at"),
        dict(id="at_winter", kind="winter", window=((11, 1), (4, 15)),
             title="Austria: situational winter-tyre obligation",
             detail="From 1 November to 15 April, cars must have winter tyres (or chains on snow-covered roads) "
                    "whenever there are wintry road conditions.",
             source="oeamtc.at"),
    ],
    "IT": [
        dict(id="it_winter", kind="winter", window=((11, 15), (4, 15)),
             title="Italy: winter equipment on many roads",
             detail="From 15 November to 15 April many Italian roads, including the A22 Brenner motorway, require "
                    "winter tyres or snow chains on board.",
             source="autobrennero.it"),
        dict(id="it_toll", kind="toll", title="Italian motorway tolls",
             detail="Italian autostrade charge distance-based tolls, paid at toll booths by card or cash.",
             source="autostrade.it"),
        dict(id="it_ztl", kind="environment", title="ZTL limited-traffic zones",
             detail="Historic centres such as Florence are ZTL zones; driving in without a permit triggers "
                    "camera fines. Park outside and walk in, or ask the hotel to register the plate.",
             source="comune.fi.it", cities=["Florence", "Rome", "Milan", "Bologna", "Verona"]),
    ],
    "CH": [
        dict(id="ch_vignette", kind="toll", title="Swiss motorway vignette",
             detail="Swiss motorways require the annual motorway vignette (e-vignette available online).",
             source="via.admin.ch"),
    ],
    "FR": [
        dict(id="fr_toll", kind="toll", title="French motorway tolls (péage)",
             detail="Most French autoroutes are tolled.", source="autoroutes.fr"),
        dict(id="fr_critair", kind="environment", title="Crit'Air low-emission zones",
             detail="Paris, Lyon and other cities require a Crit'Air sticker in low-emission zones.",
             source="certificat-air.gouv.fr"),
    ],
    "DE": [],
}

SIXT_NOTES = {
    "cross_border": dict(id="sixt_cross_border", kind="contract", title="Driving abroad with a SIXT car",
                         detail="Taking the car into another country must be allowed by the rental terms for this "
                                "vehicle; SIXT offers a 'Cross-border driving' option for this.",
                         source="SIXT add-on list (stage) + rental information", verify_in_terms=True),
    "pets": dict(id="sixt_pets", kind="contract", title="Travelling with a pet",
                 detail="Pets should travel secured (crate or harness). If the car needs special cleaning "
                        "afterwards, a cleaning fee can apply.",
                 source="SIXT rental information (to verify in the terms)", verify_in_terms=True),
}


def for_trip(countries: list[str], start: date, end: date, *, destination_city: str | None = None,
             crosses_border: bool = False, pets: bool = False) -> list[dict]:
    out, seen = [], set()
    for cc in countries:
        for r in COUNTRY_RULES.get(cc, []):
            if r["id"] in seen:
                continue
            if "window" in r:
                d, active = start, False
                while d <= end:
                    if _in_window(d, *r["window"]):
                        active = True
                        break
                    d = date.fromordinal(d.toordinal() + 1)
                if not active:
                    continue
            if "cities" in r and destination_city not in r["cities"]:
                continue
            seen.add(r["id"])
            out.append({k: v for k, v in r.items() if k not in ("window", "cities")} | {"country": cc})
    if crosses_border:
        out.append(dict(SIXT_NOTES["cross_border"]))
    if pets:
        out.append(dict(SIXT_NOTES["pets"]))
    return out
