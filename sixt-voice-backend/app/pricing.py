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
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Optional

CENT = Decimal("0.01")

_LABEL = re.compile(
    r"(?P<amount>-?\d+(?:[.,]\d+)?)\s*(?P<cur>[A-Z]{3})?\s*(?:/\s*(?P<unit>.+))?",
    re.I,
)


def D(x) -> Decimal:
    if x is None:
        return Decimal("0")
    if isinstance(x, Decimal):
        return x if x.is_finite() else Decimal("0")
    if isinstance(x, bool):
        return Decimal(int(x))
    if isinstance(x, (int, float)):
        if not math.isfinite(float(x)):
            return Decimal("0")
        return Decimal(str(x))
    s = str(x).strip().replace(",", ".")
    if not s:
        return Decimal("0")
    try:
        val = Decimal(s)
    except InvalidOperation:
        return Decimal("0")
    return val if val.is_finite() else Decimal("0")


def money(x) -> float:
    return float(D(x).quantize(CENT, rounding=ROUND_HALF_UP))


def parse_price_label(label: Optional[str]) -> tuple[Optional[float], Optional[str], str]:
    """'8.34 EUR / day' -> (8.34, 'EUR', 'per_day'); '2.55 EUR one-time' -> (2.55, 'EUR', 'one_time');
    '13.84 EUR / day & driver' -> (13.84, 'EUR', 'per_day')."""
    if not label:
        return None, None, "unknown"
    m = _LABEL.search(str(label))
    if not m:
        return None, None, "unknown"
    raw_amt = (m.group("amount") or "").strip().replace(",", ".")
    try:
        dec_amt = Decimal(raw_amt)
    except InvalidOperation:
        return None, None, "unknown"
    if not dec_amt.is_finite():
        return None, None, "unknown"
    amount = money(dec_amt)
    cur = (m.group("cur") or "").upper() or None
    rest = str(label).lower()
    if "day" in rest:
        unit = "per_day"
    elif "one-time" in rest or "one time" in rest or "once" in rest:
        unit = "one_time"
    elif "total" in rest:
        unit = "total"
    elif m.group("unit") is None:
        unit = "one_time"
    else:
        unit = "unknown"
    return amount, cur, unit


def parse_amount(s) -> tuple[Optional[float], Optional[str]]:
    """'75.98 EUR' -> (75.98, 'EUR')."""
    if s is None or isinstance(s, bool):
        return None, None
    if isinstance(s, (int, float, Decimal)):
        val = float(s)
        if not math.isfinite(val):
            return None, None
        return money(s), None
    amount, cur, _ = parse_price_label(str(s))
    return amount, cur


def rental_hours(pickup_at: str, return_at: str) -> float:
    a, b = datetime.fromisoformat(pickup_at), datetime.fromisoformat(return_at)
    return (b - a).total_seconds() / 3600.0


def rental_days(pickup_at: str, return_at: str) -> int:
    """SIXT bills started 24h periods (verified on stage: Fri 17:00 -> Sun 18:00 = 49h = 3 days)."""
    return max(1, math.ceil(rental_hours(pickup_at, return_at) / 24.0 - 1e-9))


def option_cost(amount: Optional[float], unit: str, days: int, quantity: int = 1) -> Optional[float]:
    if amount is None:
        return None
    amt = D(amount)
    if not amt.is_finite():
        return None
    qty = max(0, int(quantity))
    if unit == "per_day":
        return money(amt * max(0, int(days)) * qty)
    if unit in ("one_time", "total"):
        return money(amt * qty)
    return None


def delta(a: float, b: float) -> float:
    """Price of b minus price of a."""
    return money(D(b) - D(a))


def mileage_assessment(
    expected_km: Optional[float],
    included_km: Optional[int],
    extra_km_cost: Optional[float],
    unlimited_price: Optional[float],
) -> Optional[dict]:
    """Compare paying overage vs buying unlimited. All inputs from SIXT plans + route distance."""
    if expected_km is None or included_km is None or extra_km_cost is None:
        return None
    exp_d = D(expected_km)
    inc_d = D(included_km)
    rate_d = D(extra_km_cost)
    if exp_d < 0 or inc_d < 0 or rate_d < 0:
        return None
    over_d = max(Decimal("0"), exp_d - inc_d)
    overage_cost = money(over_d * rate_d)
    out: dict = {
        "expected_km": round(float(exp_d)),
        "included_km": int(inc_d),
        "over_km": round(float(over_d)),
        "overage_cost": overage_cost,
        "unlimited_price": money(unlimited_price) if unlimited_price is not None else None,
    }
    if unlimited_price is not None:
        unlim_d = D(unlimited_price)
        if unlim_d >= 0:
            out["saving_with_unlimited"] = money(D(overage_cost) - unlim_d)
            out["unlimited_recommended"] = D(overage_cost) > unlim_d
    return out


def budget_fit(total: float, budget: Optional[float]) -> Optional[dict]:
    if budget is None:
        return None
    return {
        "budget": money(budget),
        "total": money(total),
        "within": D(total) <= D(budget),
        "headroom": delta(total, budget),
    }


def day_boundary_saving(
    pickup_at: str,
    return_at: str,
    per_day: Optional[float],
    grace_hours: float = 3,
) -> Optional[dict]:
    """If the return spills just over a 24h boundary, returning a little earlier saves a full rental day."""
    if not (pickup_at and return_at and per_day is not None):
        return None
    rate_d = D(per_day)
    if rate_d <= 0:
        return None
    hours = rental_hours(pickup_at, return_at)
    if hours <= 24:
        return None
    full_days = math.floor(hours / 24.0)
    over = hours - full_days * 24.0
    if over <= 1e-6 or over > grace_hours:
        return None
    return_dt = datetime.fromisoformat(return_at)
    earlier = return_dt - timedelta(hours=over)
    return {
        "over_hours": round(over, 2),
        "suggested_return_at": earlier.strftime("%Y-%m-%dT%H:%M"),
        "days_now": rental_days(pickup_at, return_at),
        "days_if_earlier": rental_days(pickup_at, earlier.isoformat()),
        "estimated_saving": money(rate_d),
        "estimate": True,
    }


def breakdown(base_total: float, items: list[dict]) -> dict:
    """items: [{label, cost}] (cost None = unknown). Returns lines + estimated total."""
    lines = [{"label": "vehicle (SIXT offer total)", "amount": money(base_total)}]
    total = D(base_total)
    unknown: list[str] = []
    for it in items:
        label = str(it.get("label") or "item")
        cost = it.get("cost")
        if cost is None:
            unknown.append(label)
            continue
        item_dec = D(cost)
        lines.append({"label": label, "amount": money(item_dec)})
        total += item_dec
    return {"lines": lines, "estimated_total": money(total), "unpriced": unknown}