"""Offline SIXT backend. Deterministic, no network.

Fleet, option catalog and price structure mirror what the stage MCP returned
for Munich Airport (BMW 520 Touring, BMW 2er Cabrio, 900 km vs unlimited
mileage, protection tiers, cross-border/additional-driver add-ons), so offline
demos and tests behave like the real thing.
"""
from __future__ import annotations

import asyncio
import itertools
import random
from typing import Optional

from .. import pricing
from .base import (BookingOptions, Location, Offer, Option, Reservation, SixtError, Summary, Term, brand_matches,
                   brand_of, bucket_of)

SOURCE = "mock"

BRANCHES = [
    dict(location_id="BRANCH:11", title="Munich Airport", type="airport", lat=48.3539, lon=11.7873,
         address="Terminalstr. Mitte, 85356 München, DE", hours=["Mon-Sun 05:00-00:00"], aliases=["munich airport", "muc", "flughafen münchen"]),
    dict(location_id="BRANCH:12", title="Munich Central Station", type="train_station", lat=48.1402, lon=11.5600,
         address="Bayerstr. 10a, 80335 München, DE", hours=["Mon-Fri 07:00-21:00", "Sat-Sun 08:00-18:00"], aliases=["munich", "münchen", "munich hbf"]),
    dict(location_id="BRANCH:21", title="Frankfurt Airport", type="airport", lat=50.0507, lon=8.5713,
         address="Terminal 1, 60549 Frankfurt, DE", hours=["Mon-Sun 06:00-23:30"], aliases=["frankfurt airport", "fra", "frankfurt"]),
    dict(location_id="BRANCH:31", title="Berlin Brandenburg Airport", type="airport", lat=52.3667, lon=13.5033,
         address="Melli-Beese-Ring 1, 12529 Schönefeld, DE", hours=["Mon-Sun 06:00-23:00"], aliases=["berlin", "ber"]),
    dict(location_id="BRANCH:41", title="Hamburg Airport", type="airport", lat=53.6304, lon=9.9882,
         address="Flughafenstr. 1-3, 22335 Hamburg, DE", hours=["Mon-Sun 06:00-23:00"], aliases=["hamburg"]),
    dict(location_id="BRANCH:51", title="Salzburg Airport", type="airport", lat=47.7933, lon=13.0043,
         address="Innsbrucker Bundesstr. 95, 5020 Salzburg, AT", hours=["Mon-Sun 07:00-23:00"], aliases=["salzburg"]),
    dict(location_id="BRANCH:52", title="Innsbruck Airport", type="airport", lat=47.2602, lon=11.3439,
         address="Fürstenweg 180, 6020 Innsbruck, AT", hours=["Mon-Sun 07:00-22:00"], aliases=["innsbruck"]),
    dict(location_id="BRANCH:61", title="Florence Airport", type="airport", lat=43.8086, lon=11.2012,
         address="Via del Termine 11, 50127 Firenze, IT", hours=["Mon-Sun 08:00-23:00"], aliases=["florence", "firenze"]),
    dict(location_id="BRANCH:62", title="Milan Malpensa Airport", type="airport", lat=45.6301, lon=8.7255,
         address="Terminal 1, 21010 Ferno, IT", hours=["Mon-Sun 07:00-24:00"], aliases=["milan", "milano", "malpensa"]),
    dict(location_id="BRANCH:71", title="Stuttgart Airport", type="airport", lat=48.6900, lon=9.1920,
         address="Flughafenstr. 32, 70629 Stuttgart, DE", hours=["Mon-Sun 06:00-23:30"], aliases=["stuttgart"]),
    dict(location_id="BRANCH:81", title="Cologne Bonn Airport", type="airport", lat=50.8659, lon=7.1427,
         address="Kennedystr., 51147 Köln, DE", hours=["Mon-Sun 06:00-23:30"], aliases=["cologne", "köln"]),
]

#              title                       group_type        trans   seats bags  day   drivetrain fuel
FLEET = [
    ("Fiat 500",                 "SEDAN",            "manual",    2, 2, 20.3, "FWD", "petrol"),
    ("VW Golf",                  "HATCHBACK",        "automatic", 5, 2, 24.0, "FWD", "petrol"),
    ("Skoda Octavia Combi",      "STATION_WAGON",    "automatic", 5, 4, 23.0, "FWD", "petrol"),
    ("BMW 520 Touring",          "STATION_WAGON",    "automatic", 5, 5, 25.3, "RWD", "diesel"),
    ("BMW X1",                   "SUV",              "automatic", 5, 3, 29.0, "FWD", "petrol"),
    ("Audi Q3 quattro",          "SUV",              "automatic", 5, 3, 33.0, "AWD", "petrol"),
    ("VW Tiguan 4MOTION",        "SUV",              "automatic", 5, 4, 34.0, "AWD", "diesel"),
    ("BMW X3 xDrive",            "PREMIUM_SUV",      "automatic", 5, 4, 46.0, "AWD", "diesel"),
    ("BMW 5er Limousine",        "PREMIUM_SEDAN",    "automatic", 5, 3, 41.0, "RWD", "diesel"),
    ("Mercedes-Benz E-Class Estate", "PREMIUM_ESTATE", "automatic", 5, 5, 44.0, "RWD", "diesel"),
    ("Mazda MX-5 Roadster",      "CONVERTIBLE",      "automatic", 2, 1, 27.6, "RWD", "petrol"),
    ("BMW 2er Cabrio",           "CONVERTIBLE",      "automatic", 4, 3, 29.7, "RWD", "petrol"),
    ("BMW 8er Cabrio",           "LUXURY_CONVERTIBLE", "automatic", 4, 3, 47.0, "AWD", "petrol"),
    ("BMW M440 Gran Coupé",      "PREMIUM_COUPE",    "automatic", 4, 4, 98.0, "AWD", "petrol"),
    ("VW ID.4",                  "MIDSIZE_ELECTRIC_CAR", "automatic", 5, 3, 25.0, "RWD", "electric"),
    ("Mercedes-Benz V-Class",    "VAN",              "automatic", 7, 5, 59.0, "RWD", "diesel"),
]
LOCATION_FEE = 22.61  # "Premium Location Fee" as seen on stage for an airport branch
REG_FEE = 2.36

MILEAGE = [dict(code="3", name="900 km", included=900, extra=0.45, label=None, amount=0.0, unlimited=False),
           dict(code="4", name="Unlimited kilometers", included=None, extra=None, label="2.55 EUR one-time",
                amount=2.55, unlimited=True)]
PROTECTION = [
    dict(code="999999", name="No extra protection", label="0.00 EUR / day", deductible="Deductible: up to full vehicle value", features=[]),
    dict(code="1001616", name="Basic Protection", label="8.34 EUR / day", deductible="Deductible: up to €1,600.00",
         features=["Collision damages, scratches, bumps & theft"]),
    dict(code="1005200", name="Smart Protection", label="17.63 EUR / day", deductible="No deductible",
         features=["Collision damages, scratches, bumps & theft", "Tire, windshield & windows"]),
    dict(code="1004532", name="All Inclusive Protection", label="27.03 EUR / day", deductible="No deductible",
         features=["Collision damages, scratches, bumps & theft", "Tire, windshield & windows",
                   "Interior damage (e.g. spills)", "Roadside help"]),
]
ADDONS = [
    dict(code="AD", name="Additional driver", label="13.84 EUR / day & driver", max=5),
    dict(code="UF", name="Cross-border driving", label="28.27 EUR / one-time", max=1),
    dict(code="BS", name="Baby seat", label="7.50 EUR / day", max=3),
    dict(code="CS", name="Child seat", label="7.50 EUR / day", max=3),
    dict(code="SR", name="Ski rack", label="22.66 EUR / day", max=3),
    dict(code="TG", name="Tire, windshield & windows", label="9.66 EUR / day", max=1, prot=True),
    dict(code="BC", name="Roadside help for common mobility issues (e.g. loss of keys)", label="10.06 EUR / day", max=1, prot=True),
    dict(code="FF", name="Refueling service", label="35.24 EUR / one-time", max=1),
]
TERMS = [
    Term(consent_id="TEXT_MESSAGE_V2", text="Yes, I want to receive automated WhatsApp messages about my rental.",
         type="text_message_v2", required=False, confirmation="optional"),
    Term(consent_id="NO_SMS", text="No, I don't want to receive WhatsApp messages.", type="no_text_message",
         required=False, confirmation="optional"),
    Term(consent_id="DISCLOSURE_CONSENT", text="I have read and accept the Rental Information, the Terms and "
         "Conditions, and the Privacy Policy.", type="disclosure", required=False, confirmation="none"),
]


class MockSixtBackend:
    source = SOURCE

    def __init__(self, latency: float = 0.0, seed: int = 7):
        self.latency = latency
        self._ids = itertools.count(1)
        self._rng = random.Random(seed)
        self._offers: dict[str, Offer] = {}
        self._bookings: dict[str, dict] = {}
        self.confirm_calls: list[dict] = []
        self.fail_confirm: Optional[str] = None  # tests: force a SIXT-side confirm error

    async def _lat(self, s: float) -> None:
        if self.latency > 0:
            await asyncio.sleep(s * self.latency)

    async def close(self) -> None:
        pass

    # ------------------------------------------------------------------ locations
    @staticmethod
    def _loc(b: dict) -> Location:
        return Location(location_id=b["location_id"], title=b["title"], type=b["type"], address=b["address"],
                        lat=b["lat"], lon=b["lon"], opening_hours=b["hours"], source=SOURCE)

    async def suggest_locations(self, query: str, language: str = "en") -> list[Location]:
        await self._lat(0.15)
        q = (query or "").lower().strip()
        exact = [b for b in BRANCHES if q in (b["title"].lower(), *b["aliases"])]
        fuzzy = [b for b in BRANCHES if b not in exact and (q in b["title"].lower() or any(a in q for a in b["aliases"]))]
        return [self._loc(b) for b in exact + fuzzy]

    async def select_location(self, location: Location, purpose: int = 1, language: str = "en") -> Location:
        await self._lat(0.1)
        if location.selection_id:
            return location
        return location.model_copy(update={"selection_id": f"SEL-{location.location_id}"})

    # ------------------------------------------------------------------ offers
    async def search_offers(self, pickup: Location, ret: Location, pickup_at: str, return_at: str, *,
                            buckets: list[str], brands: Optional[list[str]] = None,
                            transmission: Optional[str] = None, min_seats: Optional[int] = None,
                            language: str = "en") -> list[Offer]:
        await self._lat(0.5)
        days = pricing.rental_days(pickup_at, return_at)
        one_way = pickup.location_id != ret.location_id
        out = []
        for title, group, trans, seats, bags, daily, drive, fuel in FLEET:
            bucket = bucket_of(group)
            if fuel == "electric" and "electric" in buckets:
                bucket = "electric"
            if bucket not in buckets:
                continue
            if transmission and trans != transmission:
                continue
            if min_seats and seats < min_seats:
                continue
            total = pricing.money(pricing.D(daily) * days + pricing.D(LOCATION_FEE + REG_FEE)
                                  + (pricing.D(49) if one_way else 0))
            oid = f"{group[:2]}{title.split()[-1][:2].upper()}-{next(self._ids)}"
            offer = Offer(offer_id=oid, matrix_id="MOCK-MATRIX", title=title, brand=brand_of(title),
                          subtitle=f"or similar | {group.title()}", group_type=group, bucket=bucket,
                          transmission=trans, seats=seats, bags=bags, is_electric=fuel == "electric",
                          drivetrain=drive, total=total, per_day=pricing.money(pricing.D(total) / days),
                          days=days, source=SOURCE)
            self._offers[oid] = offer
            out.append(offer)
        return out

    # ------------------------------------------------------------------ booking
    def _options(self, days: int) -> tuple[list[Option], list[Option], list[Option]]:
        mileage = [Option(kind="mileage", code=m["code"], name=m["name"], amount=m["amount"], unit="one_time",
                          price_label=m["label"], cost_for_rental=m["amount"], selected=m["code"] == "3",
                          included_km=m["included"], unlimited=m["unlimited"], extra_km_cost=m["extra"])
                   for m in MILEAGE]
        prot = []
        for p in PROTECTION:
            amount, _, unit = pricing.parse_price_label(p["label"])
            prot.append(Option(kind="protection", code=p["code"], name=p["name"], amount=amount, unit=unit,
                               price_label=p["label"], cost_for_rental=pricing.option_cost(amount, unit, days),
                               deductible=p["deductible"], features=p["features"]))
        addons = []
        for a in ADDONS:
            amount, _, unit = pricing.parse_price_label(a["label"])
            addons.append(Option(kind="addon", code=a["code"], name=a["name"], amount=amount, unit=unit,
                                 price_label=a["label"], cost_for_rental=pricing.option_cost(amount, unit, days),
                                 is_protection=a.get("prot", False), max_quantity=a["max"]))
        return mileage, prot, addons

    async def create_booking(self, offer: Offer, language: str = "en") -> BookingOptions:
        await self._lat(0.4)
        if offer.offer_id not in self._offers:
            raise SixtError("CreateBooking: unknown or expired offer; search again")
        bid = f"BKG-{next(self._ids):04d}"
        days = offer.days or 1
        mileage, prot, addons = self._options(days)
        self._bookings[bid] = {"offer": offer, "days": days, "mileage": "3", "protection": None, "addons": {},
                               "driver": {}, "status": "draft"}
        return BookingOptions(booking_id=bid, vehicle_title=offer.title, total=offer.total,
                              total_display=f"{offer.total:.2f} {offer.currency}", currency=offer.currency, days=days,
                              mileage=mileage, protection=prot, addons=addons,
                              missing_driver_fields=["first_name", "last_name", "email", "phone", "birthdate"],
                              source=SOURCE)

    def _total(self, b: dict) -> tuple[float, list[dict]]:
        days = b["days"]
        mileage, prot, addons = self._options(days)
        offer: Offer = b["offer"]
        rental = pricing.D(offer.total) - pricing.D(LOCATION_FEE + REG_FEE)
        lines = [{"label": f"{days} Rental days", "amount": pricing.money(rental), "group": "Rental charges"},
                 {"label": "Registration Fee (WLTP)", "amount": REG_FEE, "group": "Taxes and fees"},
                 {"label": "Premium Location Fee", "amount": LOCATION_FEE, "group": "Taxes and fees"}]
        total = pricing.D(offer.total)
        m = next(o for o in mileage if o.code == b["mileage"])
        if m.cost_for_rental:
            lines.append({"label": m.name, "amount": m.cost_for_rental, "group": "Mileage"})
            total += pricing.D(m.cost_for_rental)
        if b["protection"]:
            p = next(o for o in prot if o.code == b["protection"])
            if p.cost_for_rental:
                lines.append({"label": p.name, "amount": p.cost_for_rental, "group": "Protection"})
                total += pricing.D(p.cost_for_rental)
        for code, qty in b["addons"].items():
            a = next(o for o in addons if o.code == code)
            cost = pricing.option_cost(a.amount, a.unit, days, qty) or 0
            lines.append({"label": a.name + (f" x{qty}" if qty > 1 else ""), "amount": cost, "group": "Extras"})
            total += pricing.D(cost)
        return pricing.money(total), lines

    async def configure(self, booking_id: str, *, mileage_plan: Optional[str] = None,
                        protection: Optional[str] = None, addons: Optional[dict[str, int]] = None,
                        language: str = "en") -> dict:
        await self._lat(0.3)
        b = self._bookings.get(booking_id)
        if not b:
            raise SixtError("unknown booking")
        valid_addons = {a["code"] for a in ADDONS}
        if mileage_plan:
            if mileage_plan not in {m["code"] for m in MILEAGE}:
                raise SixtError(f"unknown mileage plan {mileage_plan}")
            b["mileage"] = mileage_plan
        if protection:
            if protection not in {p["code"] for p in PROTECTION}:
                raise SixtError(f"unknown protection package {protection}")
            b["protection"] = protection
        for code, qty in (addons or {}).items():
            if code not in valid_addons:
                raise SixtError(f"unknown add-on {code}")
            if qty <= 0:
                b["addons"].pop(code, None)
            else:
                b["addons"][code] = qty
        total, _ = self._total(b)
        return {"total": total, "total_display": f"{total:.2f} EUR"}

    async def set_driver(self, booking_id: str, driver: dict, language: str = "en") -> dict:
        b = self._bookings.get(booking_id)
        if not b:
            raise SixtError("unknown booking")
        b["driver"].update(driver)
        return {"ok": True}

    async def get_summary(self, booking_id: str, language: str = "en") -> Summary:
        await self._lat(0.3)
        b = self._bookings.get(booking_id)
        if not b:
            raise SixtError("unknown booking")
        total, lines = self._total(b)
        mileage, prot, addons = self._options(b["days"])
        offer: Offer = b["offer"]
        need = {"first_name", "last_name", "email", "phone_number", "date_of_birth"}
        missing = sorted(need - set(b["driver"]))
        return Summary(
            booking_id=booking_id, vehicle_title=offer.title, total=total, total_display=f"{total:.2f} EUR",
            mileage=next(o.name for o in mileage if o.code == b["mileage"]),
            protection=next((o.name for o in prot if o.code == b["protection"]), None),
            add_ons=[next(o.name for o in addons if o.code == c) for c in b["addons"]],
            lines=lines, terms=list(TERMS), missing_driver_fields=missing, payment_plan="pay on pickup",
            source=SOURCE)

    async def confirm(self, booking_id: str, agreed_total: str, consent_ids: list[str],
                      language: str = "en") -> Reservation:
        await self._lat(0.5)
        self.confirm_calls.append({"booking_id": booking_id, "agreed_total": agreed_total, "consent_ids": consent_ids})
        if self.fail_confirm:
            raise SixtError(self.fail_confirm)
        b = self._bookings.get(booking_id)
        if not b:
            raise SixtError("unknown booking")
        total, _ = self._total(b)
        if agreed_total != f"{total:.2f} EUR":
            raise SixtError(f"price changed: summary total is {total:.2f} EUR")
        b["status"] = "confirmed"
        return Reservation(reservation_id=f"9{self._rng.randint(100000000, 999999999)}", source=SOURCE)
