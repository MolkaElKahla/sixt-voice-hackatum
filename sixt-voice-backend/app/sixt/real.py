"""Real SIXT adapter over the HackaTUM stage MCP server.

Translates the domain API into the server's tool chain:
  SuggestLocations -> SelectLocation -> GetOffers (paged, per car-group bucket)
  CreateBooking (+GetAddOns) -> ConfigureMileagePlan / ConfigureAddOns -> ConfigureDriver
  -> GetBookingSummary -> ConfirmBooking
Response shapes were verified against the stage server (see tests/test_real_adapter_contract.py).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Optional

from .. import pricing
from .base import (GROUP_BUCKETS, BookingOptions, Location, Offer, Option, Reservation, SixtError, Summary, Term,
                   brand_matches, brand_of, bucket_of)

log = logging.getLogger("sixt.real")
SOURCE = "sixt_stage_mcp"


def _hours(oh: dict | None) -> list[str]:
    days = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat", 7: "Sun", 8: "Holidays"}
    out = []
    for s in (oh or {}).get("summaries", []) or []:
        a, b = days.get(s.get("start_day"), "?"), days.get(s.get("end_day"), "?")
        segs = ", ".join(f"{g.get('start', '')[:5]}-{g.get('end', '')[:5]}" for g in s.get("opening_hours_segments", []))
        out.append(f"{a}" + (f"-{b}" if b != a else "") + f" {segs}")
    return out


class RealSixtBackend:
    source = SOURCE

    def __init__(self, mcp, currency: str = "EUR"):
        self.mcp = mcp
        self.currency = currency
        self._addon_catalog: dict[str, dict] = {}

    async def _call(self, name: str, args: dict) -> dict:
        res = await self.mcp.call_tool(name, {k: v for k, v in args.items() if v is not None})
        if not isinstance(res, dict):
            raise SixtError(f"{name}: unexpected response")
        if "error" in res:
            raise SixtError(f"{name}: {res['error']}")
        return res

    async def close(self) -> None:
        await self.mcp.close()

    # ------------------------------------------------------------------ locations
    async def suggest_locations(self, query: str, language: str = "en") -> list[Location]:
        res = await self._call("SuggestLocations", {"query": query, "language": language, "vehicle_type": 1})
        out = []
        for s in res.get("suggestions", []) or []:
            loc = s.get("location") or s
            if not loc.get("location_id"):
                continue
            out.append(Location(location_id=loc["location_id"], title=loc.get("title") or query,
                                type=loc.get("type"), is_branch=bool(loc.get("is_sixt_branch", True)),
                                opening_hours=_hours(loc.get("opening_hours")), source=SOURCE))
        return out

    async def select_location(self, location: Location, purpose: int = 1, language: str = "en") -> Location:
        if location.selection_id:
            return location
        res = await self._call("SelectLocation", {"location_id": location.location_id, "location_purpose": purpose,
                                                  "vehicle_type": 1, "language": language})
        if not res.get("location_selection_id"):
            # a city/address: the server lists nearby branches; pick the first branch deterministically
            branches = res.get("branches") or res.get("suggestions") or []
            if branches:
                b = branches[0].get("location") or branches[0]
                return await self.select_location(
                    Location(location_id=b["location_id"], title=b.get("title", location.title), source=SOURCE),
                    purpose, language)
            raise SixtError(f"SelectLocation: no branch for {location.title}")
        pos = res.get("position") or {}
        return location.model_copy(update={
            "selection_id": res["location_selection_id"], "title": res.get("title") or location.title,
            "address": res.get("formatted_address"), "lat": pos.get("latitude"), "lon": pos.get("longitude"),
            "is_branch": bool(res.get("is_branch", True)),
        })

    # ------------------------------------------------------------------ offers
    def _offer(self, o: dict, matrix_id: str, days: int) -> Offer:
        total = ((o.get("price_total") or {}).get("display_amount") or {})
        per_day = ((o.get("price_per_day") or {}).get("display_amount") or {})
        sizes: dict[str, str] = {}
        groups = o.get("vehicle_images_v2") or []
        # prefer the side view; fall back to whatever view the server sends first
        for v in sorted(groups, key=lambda g: g.get("key") != "sideview"):
            for i in v.get("images") or []:
                sizes = {k: i[f"{k}_url"] for k in ("small", "medium", "large") if i.get(f"{k}_url")}
                if sizes:
                    break
            if sizes:
                break
        img = sizes.get("medium") or sizes.get("large") or sizes.get("small")
        return Offer(
            offer_id=o["offer_id"], matrix_id=o.get("offer_matrix_id") or matrix_id, title=o.get("title", "?"),
            brand=brand_of(o.get("title", "")), subtitle=o.get("subtitle"), group_type=o.get("group_type"),
            bucket=bucket_of(o.get("group_type"), o.get("body_style")), body_style=o.get("body_style"),
            transmission=o.get("transmission_type"), seats=int(o.get("passengers_count") or 5),
            bags=int(o.get("bags_count") or 0), is_electric=bool(o.get("is_electric")),
            is_hybrid=bool(o.get("is_hybrid")), total=float(total.get("value") or 0),
            per_day=per_day.get("value"), currency=total.get("currency_code") or self.currency, days=days,
            image_url=img, images=sizes, source=SOURCE)

    async def _offers_page(self, base: dict, extra: dict) -> tuple[list[dict], dict]:
        try:
            res = await self._call("GetOffers", {**base, **extra})
        except SixtError as e:
            log.info("GetOffers %s failed: %s", extra, e)
            return [], {}
        return res.get("offers") or [], res

    async def search_offers(self, pickup: Location, ret: Location, pickup_at: str, return_at: str, *,
                            buckets: list[str], brands: Optional[list[str]] = None,
                            transmission: Optional[str] = None, min_seats: Optional[int] = None,
                            language: str = "en") -> list[Offer]:
        p, r = datetime.fromisoformat(pickup_at), datetime.fromisoformat(return_at)
        days = pricing.rental_days(pickup_at, return_at)
        base = {"pickup_location_selection_id": pickup.selection_id, "return_location_selection_id": ret.selection_id,
                "pickup_date": p.strftime("%Y-%m-%d"), "return_date": r.strftime("%Y-%m-%d"),
                "pickup_time": p.strftime("%H:%M"), "return_time": r.strftime("%H:%M"),
                "transmission_type": transmission, "min_passengers_count": min_seats, "language": language}
        wave = []
        for b in buckets:
            groups = GROUP_BUCKETS.get(b)
            if not groups:
                continue
            wave.append({"car_group_types": groups})
            if brands:  # premium brands sit at the expensive end of cheapest-first pages
                wave.append({"car_group_types": groups, "show_most_expensive": True})
        results = await asyncio.gather(*(self._offers_page(base, w) for w in wave))

        raw: dict[str, tuple[dict, str]] = {}
        more = []
        for offers, meta in results:
            mid = meta.get("offer_matrix_id", "")
            for o in offers:
                raw.setdefault(o["offer_id"], (o, mid))
            if meta.get("has_more") and mid:
                more.append((mid, int(meta.get("total_pages") or 1)))

        def brand_hits() -> int:
            return sum(1 for o, _ in raw.values() if brand_matches(brand_of(o.get("title", "")), brands or []))

        if brands and brand_hits() < 3 and more:
            # page further through each matrix (bounded) until we have enough brand matches
            for page in (2, 3):
                todo = [(mid, page) for mid, pages in more if pages >= page]
                if not todo:
                    break
                pages = await asyncio.gather(*(self._offers_page(base, {"offer_matrix_id": mid, "page": pg})
                                               for mid, pg in todo))
                for (mid, _), (offers, _meta) in zip(todo, pages):
                    for o in offers:
                        raw.setdefault(o["offer_id"], (o, mid))
                if brand_hits() >= 3:
                    break
        return [self._offer(o, mid, days) for o, mid in raw.values()]

    # ------------------------------------------------------------------ booking
    @staticmethod
    def _mileage(m: dict, days: int) -> Option:
        title = m.get("title") or ""
        unlimited = "unlimited" in title.lower()
        included = None
        if not unlimited:
            digits = "".join(ch for ch in title.split("km")[0] if ch.isdigit())
            included = int(digits) if digits else None
        amount, cur, unit = pricing.parse_price_label(m.get("price_label"))
        if amount is None:
            amount, unit = 0.0, "one_time"
        extra, _ = pricing.parse_amount(m.get("extra_mileage_cost"))
        return Option(kind="mileage", code=str(m.get("plan_number")), name=title, description=m.get("description"),
                      amount=amount, unit=unit, currency=cur or "EUR", price_label=m.get("price_label"),
                      cost_for_rental=pricing.option_cost(amount, unit, days), selected=bool(m.get("is_selected")),
                      included_km=included, unlimited=unlimited, extra_km_cost=extra)

    @staticmethod
    def _package(p: dict, days: int) -> Option:
        amount, cur, unit = pricing.parse_price_label(p.get("price_label"))
        if amount is None and p.get("price") is not None:
            amount, unit = float(p["price"]), "per_day"
        return Option(kind="protection", code=str(p.get("id")), name=p.get("name", "?"), amount=amount, unit=unit,
                      currency=cur or "EUR", price_label=p.get("price_label"),
                      cost_for_rental=pricing.option_cost(amount, unit, days), selected=bool(p.get("is_selected")),
                      deductible=p.get("deductible_text"), features=p.get("features") or [])

    @staticmethod
    def _addon(a: dict, days: int) -> Option:
        amount, cur, unit = pricing.parse_price_label(a.get("price_label"))
        return Option(kind="addon", code=str(a.get("charge_code")), name=a.get("title") or a.get("name") or "?",
                      description=a.get("description"), amount=amount, unit=unit, currency=cur or "EUR",
                      price_label=a.get("price_label"), cost_for_rental=pricing.option_cost(amount, unit, days),
                      selected=bool(a.get("is_selected")), is_protection=bool(a.get("is_protection")),
                      max_quantity=int(a.get("max_quantity") or 1))

    async def create_booking(self, offer: Offer, language: str = "en") -> BookingOptions:
        res = await self._call("CreateBooking", {"offer_matrix_id": offer.matrix_id, "offer_id": offer.offer_id,
                                                 "currency": offer.currency, "language": language})
        bid = res.get("booking_id")
        if not bid:
            raise SixtError("CreateBooking returned no booking_id")
        days = offer.days or 1
        try:
            addons_res = await self._call("GetAddOns", {"booking_id": bid, "currency": offer.currency,
                                                        "language": language})
        except SixtError as e:
            log.info("GetAddOns failed: %s", e)
            addons_res = {}
        addons: dict[str, dict] = {}
        for a in (res.get("addons") or []) + (addons_res.get("addons") or []):  # union: lists differ on stage
            if a.get("charge_code"):
                addons[a["charge_code"]] = {**addons.get(a["charge_code"], {}), **a}
        total, _ = pricing.parse_amount(res.get("total_price"))
        return BookingOptions(
            booking_id=bid, vehicle_title=(res.get("vehicle") or {}).get("title") or offer.title,
            total=total if total is not None else offer.total, total_display=res.get("total_price"),
            currency=res.get("currency") or offer.currency, days=days,
            mileage=[self._mileage(m, days) for m in res.get("mileage_plans") or []],
            protection=[self._package(p, days) for p in res.get("packages") or []],
            addons=[self._addon(a, days) for a in addons.values()],
            missing_driver_fields=res.get("missing_driver_fields") or [], source=SOURCE)

    async def configure(self, booking_id: str, *, mileage_plan: Optional[str] = None,
                        protection: Optional[str] = None, addons: Optional[dict[str, int]] = None,
                        language: str = "en") -> dict:
        out: dict = {}
        if mileage_plan:
            out["mileage"] = await self._call("ConfigureMileagePlan", {
                "booking_id": booking_id, "plan_number": mileage_plan, "currency": self.currency, "language": language})
        if protection or addons:
            out["addons"] = await self._call("ConfigureAddOns", {
                "booking_id": booking_id, "packages": [protection] if protection else None,
                "product_options": [{"charge_code": c, "quantity": int(q)} for c, q in (addons or {}).items()] or None,
                "currency": self.currency, "language": language})
        last = out.get("addons") or out.get("mileage") or {}
        total, _ = pricing.parse_amount(last.get("total_price"))
        return {"total": total, "total_display": last.get("total_price")}

    async def set_driver(self, booking_id: str, driver: dict, language: str = "en") -> dict:
        return await self._call("ConfigureDriver", {"booking_id": booking_id, **driver, "currency": self.currency,
                                                    "language": language})

    async def get_summary(self, booking_id: str, language: str = "en") -> Summary:
        res = await self._call("GetBookingSummary", {"booking_id": booking_id, "currency": self.currency,
                                                     "language": language})
        total, cur = pricing.parse_amount(res.get("total_price"))
        lines = []
        for group in res.get("price_breakdown") or []:
            if group.get("type") == "TOTAL":
                continue
            for line in group.get("lines") or []:
                lines.append({"label": line.get("description"), "amount": line.get("amount"),
                              "group": group.get("title")})

        def label(x) -> str:
            if isinstance(x, dict):
                return x.get("label") or x.get("name") or x.get("title") or str(x)
            return str(x)

        prot = res.get("protection") or res.get("protection_package") or res.get("packages")
        if isinstance(prot, list):
            prot = ", ".join(label(p) for p in prot) or None
        elif isinstance(prot, dict):
            prot = label(prot)
        mp = res.get("mileage_plan")
        return Summary(
            booking_id=booking_id, vehicle_title=(res.get("vehicle") or {}).get("title"),
            pickup_location=res.get("pickup_location"), return_location=res.get("return_location"),
            pickup_at=res.get("pickup_at"), return_at=res.get("return_at"),
            mileage=label(mp) if mp else None, protection=prot,
            add_ons=[label(a) for a in res.get("add_ons") or []],
            total=total or 0.0, total_display=res.get("total_price") or f"{total} {cur or self.currency}",
            currency=res.get("currency") or cur or self.currency, lines=lines,
            terms=[Term(consent_id=t.get("consent_id"), text=t.get("text", ""), type=t.get("type"),
                        required=bool(t.get("required")), confirmation=t.get("confirmation"))
                   for t in res.get("terms") or [] if t.get("consent_id")],
            missing_driver_fields=res.get("missing_driver_fields") or [], payment_plan=res.get("payment_plan"),
            payment_required_at_booking=bool(res.get("payment_required_at_booking")),
            payment_method_on_profile=res.get("payment_method_on_profile"), expires_at=res.get("expires_at"),
            source=SOURCE)

    async def confirm(self, booking_id: str, agreed_total: str, consent_ids: list[str],
                      language: str = "en") -> Reservation:
        res = await self._call("ConfirmBooking", {"booking_id": booking_id, "confirmed": True,
                                                  "agreed_total_price": agreed_total, "consent_ids": consent_ids,
                                                  "currency": self.currency, "language": language})
        rid = (res.get("reservation_number") or res.get("reservation_id") or res.get("confirmation_number")
               or (res.get("reservation") or {}).get("reservation_id"))
        if not rid:
            raise SixtError(res.get("message") or res.get("next_step") or f"ConfirmBooking did not confirm: {res}")
        return Reservation(reservation_id=str(rid), status=res.get("status", "confirmed"), source=SOURCE,
                           message=res.get("message"))
