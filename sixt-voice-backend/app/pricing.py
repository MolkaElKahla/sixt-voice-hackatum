"""Deterministic pricing. The LLM never does arithmetic on money.

SIXT's own totals (offer totals, GetBookingSummary.total_price) are always the
authority. This module parses SIXT price labels, computes add-on and upgrade
deltas for the rental length, mileage break-even, budget fit and day-boundary
savings, so every number the agent says is computed and traceable.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

CENT = Decimal("0.01")

_LABEL = re.compile(r"(?P<amount>-?\d+(?:[.,]\d+)?)\s*(?P<cur>[A-Z]{3})?\s*(?:/\s*(?P<unit>.+))?", re.I)


def D(x) -> Decimal:
    if x is None:
        return Decimal("0")
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x).replace(",", "."))


def money(x) -> float:
    return float(D(x).quantize(CENT, rounding=ROUND_HALF_UP))


def parse_price_label(label: Optional[str]) -> tuple[Optional[float], Optional[str], str]:
    """'8.34 EUR / day' -> (8.34, 'EUR', 'per_day'); '2.55 EUR one-time' -> (2.55, 'EUR', 'one_time');
    '13.84 EUR / day & driver' -> (13.84, 'EUR', 'per_day')."""
    if not label:
        return None, None, "unknown"
    m = _LABEL.search(label)
    if not m:
        return None, None, "unknown"
    amount = float(D(m.group("amount")))
    cur = (m.group("cur") or "").upper() or None
    rest = label.lower()
    if "day" in rest:
        unit = "per_day"
    elif "one-time" in rest or "one time" in rest or "once" in rest:
        unit = "one_time"
    else:
        unit = "one_time" if m.group("unit") is None and "total" not in rest else "unknown"
        if "total" in rest:
            unit = "total"
    return amount, cur, unit


def parse_amount(s) -> tuple[Optional[float], Optional[str]]:
    """'75.98 EUR' -> (75.98, 'EUR')."""
    if s is None:
        return None, None
    if isinstance(s, (int, float, Decimal)):
        return float(s), None
    amount, cur, _ = parse_price_label(str(s))
    return amount, cur


def rental_hours(pickup_at: str, return_at: str) -> float:
    a, b = datetime.fromisoformat(pickup_at), datetime.fromisoformat(return_at)
    return (b - a).total_seconds() / 3600


def rental_days(pickup_at: str, return_at: str) -> int:
    """SIXT bills started 24h periods (verified on stage: Fri 17:00 -> Sun 18:00 = 49h = 3 days)."""
    return max(1, math.ceil(rental_hours(pickup_at, return_at) / 24 - 1e-9))


def option_cost(amount: Optional[float], unit: str, days: int, quantity: int = 1) -> Optional[float]:
    if amount is None:
        return None
    if unit == "per_day":
        return money(D(amount) * days * quantity)
    if unit in ("one_time", "total"):
        return money(D(amount) * quantity)
    return None


def delta(a: float, b: float) -> float:
    """Price of b minus price of a."""
    return money(D(b) - D(a))


def mileage_assessment(expected_km: Optional[float], included_km: Optional[int], extra_km_cost: Optional[float],
                       unlimited_price: Optional[float]) -> Optional[dict]:
    """Compare paying overage vs buying unlimited. All inputs from SIXT plans + route distance."""
    if expected_km is None or included_km is None or extra_km_cost is None:
        return None
    over = max(0.0, expected_km - included_km)
    overage_cost = money(D(over) * D(extra_km_cost))
    out = {"expected_km": round(expected_km), "included_km": included_km, "over_km": round(over),
           "overage_cost": overage_cost, "unlimited_price": unlimited_price}
    if unlimited_price is not None:
        out["saving_with_unlimited"] = money(D(overage_cost) - D(unlimited_price))
        out["unlimited_recommended"] = overage_cost > unlimited_price
    return out


def budget_fit(total: float, budget: Optional[float]) -> Optional[dict]:
    if budget is None:
        return None
    return {"budget": budget, "total": total, "within": total <= budget, "headroom": delta(total, budget)}


def day_boundary_saving(pickup_at: str, return_at: str, per_day: Optional[float], grace_hours: float = 3) -> Optional[dict]:
    """If the return spills just over a 24h boundary, returning a little earlier saves a full rental day."""
    if not (pickup_at and return_at and per_day):
        return None
    hours = rental_hours(pickup_at, return_at)
    over = hours - math.floor(hours / 24) * 24
    if hours <= 24 or over <= 0 or over > grace_hours:
        return None
    earlier = datetime.fromisoformat(return_at) - timedelta(hours=over)
    return {"over_hours": round(over, 2), "suggested_return_at": earlier.strftime("%Y-%m-%dT%H:%M"),
            "days_now": rental_days(pickup_at, return_at), "days_if_earlier": rental_days(pickup_at, earlier.isoformat()),
            "estimated_saving": money(per_day), "estimate": True}


def breakdown(base_total: float, items: list[dict]) -> dict:
    """items: [{label, cost}] (cost None = unknown). Returns lines + estimated total."""
    lines = [{"label": "vehicle (SIXT offer total)", "amount": money(base_total)}]
    total = D(base_total)
    unknown = []
    for it in items:
        if it.get("cost") is None:
            unknown.append(it["label"])
            continue
        lines.append({"label": it["label"], "amount": money(it["cost"])})
        total += D(it["cost"])
    return {"lines": lines, "estimated_total": money(total), "unpriced": unknown}
