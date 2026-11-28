"""Deterministic modules: trip state, pricing, ranking, recommendations, context, journey."""
import asyncio
from datetime import date, datetime

from app import pricing, recommender, vehicles
from app.context import ContextService, calendar_conflicts, rules
from app.context.flight import SimulatedFlightProvider
from app.journey import JourneyService
from app.models import TripState
from app.sixt.base import BookingOptions, Offer, Option, Summary, Term, brand_matches, brand_of, bucket_of


# ---------------------------------------------------------------- trip state
def test_trip_validation_and_order():
    t = TripState()
    assert t.apply({"pickup_at": "not-a-date"})["errors"] and t.pickup_at is None
    t.apply({"pickup_at": "2026-12-04T10:00", "dropoff_at": "2026-12-06T10:00"})
    r = t.apply({"dropoff_at": "2026-12-01T10:00"})
    assert r["errors"] and t.dropoff_at == "2026-12-06T10:00"
    assert t.missing() == ["pickup_location"]


def test_trip_merges_travellers_and_preferences_without_duplicates():
    t = TripState()
    t.apply({"travellers": {"adults": 2, "pets": ["Dog"]}, "preferences": {"brands": ["BMW"], "comfort": "comfortable"}})
    r = t.apply({"travellers": {"pets": ["dog"]}, "preferences": {"brands": ["bmw"]}})
    assert t.travellers.pets == ["dog"] and t.party_size() == 2
    assert r["changed"] == []  # same facts again = no change (never "re-learns" what it knows)


def test_change_after_selection_invalidates_but_vibe_does_not():
    t = TripState(pickup_location="Munich", pickup_at="2026-12-04T10:00", dropoff_at="2026-12-06T10:00")
    t.status, t.quote, t.draft_booking_id = "awaiting_confirmation", {"total": 1}, "BKG-1"
    assert not t.apply({"trip": {"vibe": "relaxed"}, "destination": "Florence"})["invalidated"]
    assert t.status == "awaiting_confirmation"
    r = t.apply({"dropoff_at": "2026-12-07T10:00"})
    assert r["invalidated"] and t.status == "collecting" and t.draft_booking_id is None


def test_confirmed_trip_is_locked_but_journey_info_can_change():
    t = TripState(status="confirmed")
    assert t.apply({"pickup_at": "2026-12-05T10:00"})["errors"]
    assert not t.apply({"flight_number": "LH 1839"})["errors"] and t.flight_number == "LH 1839"


def test_draft_view_keeps_legacy_ios_keys():
    t = TripState(pickup_location="Munich Airport", pickup_at="2026-12-04T17:00", dropoff_at="2026-12-06T18:00")
    t.quote = {"total": 75.98, "currency": "EUR", "offer_summary": "BMW 520 Touring"}
    d = t.draft_view()
    assert d["quote"] == {"total": 75.98, "currency": "EUR", "offer": "BMW 520 Touring"}
    assert d["status"] == "collecting" and d["pickup_location"] == "Munich Airport"


# ---------------------------------------------------------------- pricing
def test_price_labels_and_costs():
    assert pricing.parse_price_label("8.34 EUR / day") == (8.34, "EUR", "per_day")
    assert pricing.parse_price_label("2.55 EUR one-time") == (2.55, "EUR", "one_time")
    assert pricing.parse_price_label("13.84 EUR / day & driver")[2] == "per_day"
    assert pricing.parse_amount("75.98 EUR") == (75.98, "EUR")
    assert pricing.option_cost(13.84, "per_day", 3) == 41.52
    assert pricing.option_cost(28.27, "one_time", 3) == 28.27


def test_rental_days_match_sixt_stage():
    assert pricing.rental_days("2026-12-04T17:00", "2026-12-06T18:00") == 3  # observed on stage
    assert pricing.rental_days("2026-12-04T17:00", "2026-12-06T17:00") == 2
    s = pricing.day_boundary_saving("2026-12-04T17:00", "2026-12-06T18:00", 25.0)
    assert s["suggested_return_at"] == "2026-12-06T17:00" and s["days_if_earlier"] == 2


def test_mileage_break_even():
    a = pricing.mileage_assessment(1500, 900, 0.45, 2.55)
    assert a["overage_cost"] == 270.0 and a["unlimited_recommended"] and a["saving_with_unlimited"] == 267.45
    assert not pricing.mileage_assessment(300, 900, 0.45, 2.55)["unlimited_recommended"]


# ---------------------------------------------------------------- vehicles
def _offer(title, group, seats=5, bags=3, total=100.0, **kw):
    return Offer(offer_id=title.replace(" ", "")[:8], title=title, brand=brand_of(title), group_type=group,
                 bucket=bucket_of(group), seats=seats, bags=bags, total=total, transmission="automatic", **kw)


FLEET = [_offer("VW Golf", "HATCHBACK", bags=2, total=60), _offer("BMW 520 Touring", "STATION_WAGON", bags=5, total=76),
         _offer("BMW X1", "SUV", bags=3, total=80), _offer("BMW 2er Cabrio", "CONVERTIBLE", seats=4, bags=3, total=89),
         _offer("BMW M5", "SEDAN", bags=4, total=975), _offer("Fiat 500", "SEDAN", seats=2, bags=2, total=55)]


def test_brand_helpers():
    assert brand_of("Mercedes-Benz E-Class") == "Mercedes-Benz" and brand_matches("VW", ["Volkswagen"])
    assert brand_matches("BMW", ["bmw"]) and not brand_matches("MINI", ["BMW"])


def test_ranking_respects_brand_party_and_dog():
    t = TripState()
    t.apply({"travellers": {"adults": 2, "pets": ["dog"]}, "preferences": {"brands": ["BMW"], "comfort": "comfortable"}})
    r = vehicles.rank(FLEET, t)
    assert all(o["title"].startswith("BMW") for o in r["primary"])
    assert r["primary"][0]["title"].startswith("BMW 520 Touring")  # wagon, 5 bags, sane price
    assert any("dog" in w for w in r["primary"][0]["reasons"])
    assert [o["title"] for o in r["primary"]][-1] == "BMW M5 or similar"  # 975 EUR outlier ranks last
    assert r["convertibles"][0]["title"].startswith("BMW 2er Cabrio")  # kept aside for the weather upsell


def test_ranking_says_so_when_brand_unavailable():
    t = TripState()
    t.apply({"preferences": {"brands": ["Porsche"]}})
    r = vehicles.rank(FLEET, t)
    assert r["notes"] and "Porsche" in r["notes"][0]
    assert not r["primary"] and r["requires_brand_permission"]
    assert r["brand_alternatives_available"] > 0


def test_vehicle_reasons_do_not_claim_unverified_pet_fit():
    t = TripState()
    t.apply({"travellers": {"adults": 2, "pets": ["dog"]}, "preferences": {"brands": ["BMW"]}})
    ranked = vehicles.rank(FLEET, t)
    reason_text = " ".join(ranked["primary"][0]["reasons"]).lower()
    assert "dog" in reason_text and "physical fit is unverified" in reason_text
    assert any("Pet acceptance and physical fit are unverified" in caveat
               for caveat in ranked["recommendation"]["caveats"])


def test_missing_vehicle_price_is_not_treated_as_cheap():
    offer = _offer("BMW Touring", "STATION_WAGON", total=0)
    trip = TripState()
    base_score, _ = vehicles.score(offer, trip, min_total=60, median_total=100)
    trip.trip.vibe = "economical"
    economy_score, reasons = vehicles.score(offer, trip, min_total=60, median_total=100)
    assert economy_score == base_score
    assert "over your budget" not in reasons


def test_seats_are_a_hard_filter():
    t = TripState(passengers=5)
    assert not any(o["seats"] < 5 for o in vehicles.rank(FLEET, t)["primary"])


# ---------------------------------------------------------------- recommender
def _options(days=3):
    return BookingOptions(booking_id="B1", days=days, total=75.98, mileage=[
        Option(kind="mileage", code="3", name="900 km", included_km=900, extra_km_cost=0.45, amount=0, cost_for_rental=0, selected=True),
        Option(kind="mileage", code="4", name="Unlimited kilometers", unlimited=True, amount=2.55, cost_for_rental=2.55)],
        protection=[Option(kind="protection", code="0", name="No extra protection", amount=0, cost_for_rental=0,
                           deductible="Deductible: up to full vehicle value"),
                    Option(kind="protection", code="2", name="Smart Protection", amount=17.63, unit="per_day",
                           cost_for_rental=52.89, deductible="No deductible")],
        addons=[Option(kind="addon", code="AD", name="Additional driver", amount=13.84, unit="per_day", cost_for_rental=41.52),
                Option(kind="addon", code="UF", name="Cross-border driving", amount=28.27, unit="one_time",
                       cost_for_rental=28.27, price_label="28.27 EUR / one-time"),
                Option(kind="addon", code="BS", name="Baby seat", amount=7.5, unit="per_day", cost_for_rental=22.5)])


def _italy_trip(**kw):
    t = TripState(pickup_location="Munich Airport", destination="Florence", pickup_at="2026-12-04T17:00",
                  dropoff_at="2026-12-06T18:00", **kw)
    t.apply({"travellers": {"adults": 2, "pets": ["dog"]}, "preferences": {"brands": ["BMW"]}})
    return t


def _italy_ctx(sunny=False):
    days = [{"date": "2026-12-05", "condition": "sunny" if sunny else "fog", "temp_max_c": 22 if sunny else 9}]
    return {"route": {"from": "Munich Airport", "to": "Florence", "distance_km": 689, "duration_h": 7.5,
                      "round_trip_km": 1378, "countries": ["DE", "AT", "IT"], "max_elevation_m": 1370,
                      "mountain_pass": True, "snow_on_route": False, "source": "osrm"},
            "destination": {"place": "Florence", "weather": {"available": True, "sunny_days": int(sunny),
                                                             "max_temp_c": days[0]["temp_max_c"], "days": days,
                                                             "conditions": [days[0]["condition"]], "source": "open-meteo"}},
            "rules": rules.for_trip(["DE", "AT", "IT"], date(2026, 12, 4), date(2026, 12, 6),
                                    destination_city="Florence", crosses_border=True, pets=True)}


def test_italy_winter_trip_recommendations_are_evidence_based():
    t = _italy_trip()
    ranked = vehicles.rank(FLEET, t)
    recs = {r["id"]: r for r in recommender.recommend(t, ranked, _italy_ctx(), _options())}
    assert {"winter_equipment", "unlimited_mileage", "cross_border", "additional_driver", "ztl_notice"} <= set(recs)
    assert "convertible_upgrade" not in recs  # foggy and 9 C: not sensible
    assert recs["unlimited_mileage"]["cost_delta"] == 2.55 and "saves about" in recs["unlimited_mileage"]["impact"]
    assert recs["cross_border"]["action"] == {"kind": "add_addon", "code": "UF", "name": "Cross-border driving"}
    assert recs["winter_equipment"]["category"] == "safety"
    assert all(r["evidence"] and r["source"] for r in recs.values())
    first = recommender.recommend(t, ranked, _italy_ctx(), _options())[0]
    assert first["category"] == "safety"


def test_convertible_only_when_sunny_and_with_honest_caveat():
    t = _italy_trip()
    recs = {r["id"]: r for r in recommender.recommend(t, vehicles.rank(FLEET, t), _italy_ctx(sunny=True))}
    c = recs["convertible_upgrade"]
    assert c["cost_delta"] == 13.0 and c["action"]["kind"] == "switch_vehicle"
    assert "dog" in c["impact"] and c["requires_consent"]


def test_declined_recommendations_never_resurface():
    t = _italy_trip()
    t.apply({"reject_recommendations": ["additional_driver", "cross_border"]})
    ids = {r["id"] for r in recommender.recommend(t, vehicles.rank(FLEET, t), _italy_ctx(), _options())}
    assert not {"additional_driver", "cross_border"} & ids


def test_no_noise_for_a_short_local_summer_trip():
    t = TripState(pickup_location="Munich Airport", destination="Munich", pickup_at="2026-07-04T10:00",
                  dropoff_at="2026-07-05T10:00")
    ctx = {"rules": rules.for_trip(["DE"], date(2026, 7, 4), date(2026, 7, 5))}
    assert recommender.recommend(t, vehicles.rank(FLEET, t), ctx, _options(1)) == []


# ---------------------------------------------------------------- context
def test_offline_route_crosses_the_alps():
    async def go():
        c = ContextService(live=False)
        t = _italy_trip()
        ctx = await c.trip_context(t)
        r = ctx["route"]
        assert r["countries"] == ["DE", "AT", "IT"] and r["mountain_pass"] and 550 < r["distance_km"] < 800
        assert ctx["return_plan"]["leave_destination_by"].endswith(("00", "15", "30", "45"))
        assert ctx["sources"]["traffic"] == "simulated"
        await c.close()
    asyncio.run(go())


def test_malformed_trip_inputs_are_rejected_without_crashing():
    trip = TripState()
    result = trip.apply({
        "pickup_at": "not-a-date",
        "dropoff_at": "also-not-a-date",
        "driver_age": -1,
        "passengers": -2,
        "travellers": {"adults": -1, "children": -1, "child_ages": [-2]},
        "preferences": {"budget_total": -50},
    })
    assert result["errors"]
    assert trip.driver_age is None
    assert trip.passengers is None
    assert trip.preferences.budget_total is None


def test_traffic_handles_malformed_inputs():
    from app.context.traffic import simulated
    assert simulated(None, 300) is None
    assert simulated("not-a-date", 300) is None
    assert simulated("2026-12-04T10:00", -1) is None


def test_winter_rules_are_seasonal():
    dec = {r["id"] for r in rules.for_trip(["AT", "IT"], date(2026, 12, 4), date(2026, 12, 6))}
    jul = {r["id"] for r in rules.for_trip(["AT", "IT"], date(2026, 7, 4), date(2026, 7, 6))}
    assert {"at_winter", "it_winter", "at_vignette"} <= dec
    assert "it_winter" not in jul and "at_vignette" in jul


def test_weather_override_is_labelled():
    async def go():
        c = ContextService(live=False, weather_override="sunny")
        t = _italy_trip()
        t.pickup_at, t.dropoff_at = datetime.now().strftime("%Y-%m-%dT10:00"), None
        ctx = await c.trip_context(t)
        w = ctx["destination"]["weather"]
        assert all(d["condition"] == "sunny" for d in w["days"]) and "demo override" in w["source"]
    asyncio.run(go())


def test_calendar_and_flight_conflicts():
    t = _italy_trip()
    t.pickup_at = "2026-12-04T15:00"
    route = {"to": "Florence", "duration_min": 450}
    c = calendar_conflicts([{"title": "Dinner", "start": "2026-12-04T21:00", "location": "Florence"},
                            {"title": "Dentist", "start": "2026-12-04T15:30", "end": "2026-12-04T16:00"}], t, route)
    kinds = {x["kind"] for x in c}
    assert {"pickup_overlap", "arrival_deadline"} <= kinds
    f = SimulatedFlightProvider()
    assert not f.status("LH 1839", "2026-12-04T15:00").get("pickup_conflict")
    f.set_delay("LH1839", 45)
    s = f.status("LH 1839", "2026-12-04T15:00")
    assert s["pickup_conflict"] and s["suggested_pickup_at"] == "2026-12-04T15:30" and s["source"] == "simulated"


# ---------------------------------------------------------------- journey
def test_pickup_guidance_never_invents_a_spot_without_data():
    t = _italy_trip(status="confirmed", confirmation_number="9123")
    g = JourneyService("none").pickup_guidance(t, {"title": "Munich Airport", "opening_hours": ["Mon-Sun 05:00-00:00"]})
    assert g["assignment"] is None and "assigned at the counter" in g["instruction"]
    g2 = JourneyService("simulated").pickup_guidance(t, {"title": "Munich Airport"})
    assert g2["assignment"]["simulated"] and "spot" in g2["instruction"]


def test_due_notifications_follow_the_clock():
    j = JourneyService()
    t = _italy_trip(status="confirmed", confirmation_number="1")
    assert j.due(t, datetime(2026, 12, 3, 18), set()) == ["day_before"]
    assert j.due(t, datetime(2026, 12, 3, 18), {"day_before"}) == []
    assert j.due(t, datetime(2026, 12, 6, 0), {"day_before"}) == ["return_eve"]
    assert j.due(TripState(), datetime.now(), set()) == []


def test_summary_consents_pick_at_most_one_sms_term():
    s = Summary(booking_id="b", total=1, total_display="1.00 EUR", terms=[
        Term(consent_id="TEXT_MESSAGE_V2", type="text_message_v2"), Term(consent_id="NO_SMS", type="no_text_message"),
        Term(consent_id="AGB", type="terms", required=True), Term(consent_id="INFO", type="disclosure", confirmation="none")])
    assert s.default_consents() == ["AGB"]
    assert s.default_consents(True) == ["AGB", "TEXT_MESSAGE_V2"]
    assert s.default_consents(False) == ["AGB", "NO_SMS"]
