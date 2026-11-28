"""Normalized SIXT domain model + the backend protocol.

Both the real stage MCP adapter and the offline mock produce exactly these
shapes, so everything above this layer (ranking, pricing, recommendations,
LLM tools, iOS events) is identical in both modes.
"""
from __future__ import annotations

from typing import Literal, Optional, Protocol

from pydantic import BaseModel, Field

# SIXT car_group_types bucketed by what matters to a customer.
GROUP_BUCKETS: dict[str, list[str]] = {
    "wagon": ["STATION_WAGON", "SMALL_ESTATE", "MIDSIZE_ESTATE", "FULL_SIZE_ESTATE", "PREMIUM_ESTATE",
              "LUXURY_ESTATE"],
    "suv": ["SUV", "SMALL_SUV", "MIDSIZE_SUV", "PREMIUM_SUV", "FULL_SIZE_SUV", "LUXURY_SUV", "SPECIAL_SUV",
            "LARGE_LUXURY_SUV", "LARGE_FULL_SIZE_SUV", "FULL_SIZE_LUXURY_SUV", "ULTRA_LUXURY_SUV"],
    "sedan": ["SEDAN", "SMALL_SEDAN", "MIDSIZE_SEDAN", "FULL_SIZE_SEDAN", "PREMIUM_SEDAN", "SMALL_PREMIUM_SEDAN",
              "LUXURY_SEDAN", "SPECIAL_SEDAN", "HATCHBACK", "ECONOMY_SEDAN", "MINI_SEDAN", "SMALL_SEDAN_AUTOMATIC",
              "LARGE_LUXURY_SEDAN", "FULL_SIZE_LUXURY_SEDAN", "SPECIAL_LUXURY_SEDAN", "ULTRA_LUXURY_SEDAN",
              "SPECIAL_HYBRID_SEDAN"],
    "convertible": ["CONVERTIBLE", "SMALL_CONVERTIBLE", "MIDSIZE_CONVERTIBLE", "SPECIAL_CONVERTIBLE",
                    "LUXURY_CONVERTIBLE", "ULTRA_LUXURY_CONVERTIBLE", "SMALL_SPORTS_CONVERTIBLE"],
    "coupe": ["PREMIUM_COUPE", "SPECIAL_COUPE", "LUXURY_COUPE"],
    "van": ["MINI_VAN", "VAN"],
    "electric": ["ELECTRIC_SEDAN", "MIDSIZE_ELECTRIC_CAR", "PREMIUM_ELECTRIC_CAR", "LUXURY_ELECTRIC_CAR",
                 "EXTRAORDINARY_ELECTRIC_CAR"],
}
_BUCKET_OF = {g: b for b, gs in GROUP_BUCKETS.items() for g in gs}

# legacy/LLM vehicle_class -> buckets
CLASS_TO_BUCKETS = {
    "suv": ["suv"], "convertible": ["convertible"], "van": ["van"], "electric": ["electric"],
    "compact": ["sedan"], "sedan": ["sedan"], "premium": ["sedan", "suv", "wagon", "coupe"],
    "wagon": ["wagon"], "estate": ["wagon"], "coupe": ["coupe"], "luxury": ["sedan", "suv", "coupe"],
}

MULTIWORD_BRANDS = ("mercedes-benz", "land rover", "range rover", "alfa romeo", "aston martin", "rolls-royce")


def bucket_of(group_type: Optional[str], body_style: Optional[str] = None) -> str:
    if group_type and group_type.upper() in _BUCKET_OF:
        return _BUCKET_OF[group_type.upper()]
    bs = (body_style or "").lower()
    for key, b in (("wagon", "wagon"), ("estate", "wagon"), ("suv", "suv"), ("convertible", "convertible"),
                   ("cabrio", "convertible"), ("coupe", "coupe"), ("coupé", "coupe"), ("van", "van")):
        if key in bs:
            return b
    return "sedan"


def brand_of(title: str) -> str:
    t = (title or "").strip()
    low = t.lower()
    for mb in MULTIWORD_BRANDS:
        if low.startswith(mb):
            return t[: len(mb)]
    if low.startswith("mercedes"):
        return "Mercedes-Benz"
    return t.split()[0] if t else ""


def brand_matches(brand: str, wanted: list[str]) -> bool:
    if not wanted:
        return True
    b = brand.lower().replace("-", " ")
    for w in wanted:
        w = w.lower().replace("-", " ").strip()
        if w in ("mercedes", "mercedes benz", "benz"):
            w = "mercedes benz"
        if w in ("vw", "volkswagen"):
            if b in ("vw", "volkswagen"):
                return True
            continue
        if b == w or b.startswith(w):
            return True
    return False


class Location(BaseModel):
    location_id: str
    title: str
    type: Optional[str] = None  # airport | city | train_station | branch...
    address: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    opening_hours: list[str] = Field(default_factory=list)
    is_branch: bool = True
    selection_id: Optional[str] = None
    source: str = "mock"


class Offer(BaseModel):
    offer_id: str
    matrix_id: Optional[str] = None
    title: str
    brand: str
    subtitle: Optional[str] = None
    group_type: Optional[str] = None
    bucket: str = "sedan"
    body_style: Optional[str] = None
    transmission: Optional[str] = None
    seats: int = 5
    bags: int = 2
    is_electric: bool = False
    is_hybrid: bool = False
    drivetrain: Optional[str] = None  # only known in mock data
    total: float
    per_day: Optional[float] = None
    currency: str = "EUR"
    days: Optional[int] = None
    image_url: Optional[str] = None  # medium (752x500) side view; default for cards
    images: dict[str, str] = Field(default_factory=dict)  # small 350x200 | medium 752x500 | large 1050x600
    source: str = "mock"

    def image_fields(self) -> dict:
        """Image data for UI payloads (kept out of compact() so LLM tool results stay small)."""
        return {"image_url": self.image_url, "images": self.images}

    def compact(self) -> dict:
        d = {"offer_id": self.offer_id, "title": f"{self.title} or similar", "type": self.bucket,
             "seats": self.seats, "bags": self.bags, "transmission": self.transmission,
             "total": self.total, "per_day": self.per_day, "currency": self.currency}
        if self.is_electric:
            d["electric"] = True
        if self.is_hybrid:
            d["hybrid"] = True
        if self.image_url:
            d["photo_on_screen"] = True  # the customer sees this car's photo in the carousel
        if self.drivetrain:
            d["drivetrain"] = self.drivetrain
        return d


class Option(BaseModel):
    kind: Literal["mileage", "protection", "addon"]
    code: str  # plan_number | package id | charge_code
    name: str
    description: Optional[str] = None
    amount: Optional[float] = None  # parsed price
    unit: str = "unknown"  # per_day | one_time | total | unknown
    currency: str = "EUR"
    price_label: Optional[str] = None
    cost_for_rental: Optional[float] = None  # deterministic: amount x days (pricing.option_cost)
    selected: bool = False
    is_protection: bool = False
    included_km: Optional[int] = None  # mileage plans: None + unlimited=True means unlimited
    unlimited: bool = False
    extra_km_cost: Optional[float] = None
    deductible: Optional[str] = None
    features: list[str] = Field(default_factory=list)
    max_quantity: int = 1

    def compact(self) -> dict:
        d = {"code": self.code, "name": self.name}
        if self.cost_for_rental is not None:
            d["cost_for_rental"] = self.cost_for_rental
        if self.price_label:
            d["price_label"] = self.price_label
        if self.deductible:
            d["deductible"] = self.deductible
        if self.kind == "mileage":
            d["included_km"] = "unlimited" if self.unlimited else self.included_km
            if self.extra_km_cost:
                d["extra_km_cost"] = self.extra_km_cost
        if self.selected:
            d["selected"] = True
        return d


class BookingOptions(BaseModel):
    booking_id: str
    vehicle_title: Optional[str] = None
    total: Optional[float] = None
    total_display: Optional[str] = None
    currency: str = "EUR"
    days: Optional[int] = None
    mileage: list[Option] = Field(default_factory=list)
    protection: list[Option] = Field(default_factory=list)
    addons: list[Option] = Field(default_factory=list)
    missing_driver_fields: list[str] = Field(default_factory=list)
    source: str = "mock"

    def find(self, kind: str, code_or_name: str) -> Optional[Option]:
        pool = {"mileage": self.mileage, "protection": self.protection, "addon": self.addons}[kind]
        key = (code_or_name or "").strip().lower()
        for o in pool:
            if o.code.lower() == key:
                return o
        for o in pool:
            if key and key in o.name.lower():
                return o
        return None


class Term(BaseModel):
    consent_id: str
    text: str = ""
    type: Optional[str] = None
    required: bool = False
    confirmation: Optional[str] = None  # required | optional | none


class Summary(BaseModel):
    booking_id: str
    vehicle_title: Optional[str] = None
    pickup_location: Optional[str] = None
    return_location: Optional[str] = None
    pickup_at: Optional[str] = None
    return_at: Optional[str] = None
    mileage: Optional[str] = None
    protection: Optional[str] = None
    add_ons: list[str] = Field(default_factory=list)
    total: float
    total_display: str  # exact string SIXT wants back as agreed_total_price
    currency: str = "EUR"
    lines: list[dict] = Field(default_factory=list)
    terms: list[Term] = Field(default_factory=list)
    missing_driver_fields: list[str] = Field(default_factory=list)
    payment_plan: Optional[str] = None
    payment_required_at_booking: bool = False
    payment_method_on_profile: Optional[bool] = None
    expires_at: Optional[str] = None
    source: str = "mock"

    def default_consents(self, sms_opt_in: Optional[bool] = None) -> list[str]:
        """Every required term, plus at most ONE of the text-message pair (only if the user chose)."""
        ids = [t.consent_id for t in self.terms
               if (t.required or t.confirmation == "required")
               and t.type not in ("text_message_v2", "no_text_message")]
        if sms_opt_in is True:
            ids += [t.consent_id for t in self.terms if t.type == "text_message_v2"][:1]
        elif sms_opt_in is False:
            ids += [t.consent_id for t in self.terms if t.type == "no_text_message"][:1]
        return ids


class Reservation(BaseModel):
    reservation_id: str
    status: str = "confirmed"
    simulated: bool = False
    source: str = "mock"
    message: Optional[str] = None


class SixtBackend(Protocol):
    source: str

    async def suggest_locations(self, query: str, language: str = "en") -> list[Location]: ...
    async def select_location(self, location: Location, purpose: int = 1, language: str = "en") -> Location: ...
    async def search_offers(self, pickup: Location, ret: Location, pickup_at: str, return_at: str, *,
                            buckets: list[str], brands: list[str] | None = None,
                            transmission: str | None = None, min_seats: int | None = None,
                            language: str = "en") -> list[Offer]: ...
    async def create_booking(self, offer: Offer, language: str = "en") -> BookingOptions: ...
    async def configure(self, booking_id: str, *, mileage_plan: str | None = None, protection: str | None = None,
                        addons: dict[str, int] | None = None, language: str = "en") -> dict: ...
    async def set_driver(self, booking_id: str, driver: dict, language: str = "en") -> dict: ...
    async def get_summary(self, booking_id: str, language: str = "en") -> Summary: ...
    async def confirm(self, booking_id: str, agreed_total: str, consent_ids: list[str],
                      language: str = "en") -> Reservation: ...
    async def close(self) -> None: ...


class SixtError(Exception):
    """A SIXT-side error with a message that is safe to show/speak."""
